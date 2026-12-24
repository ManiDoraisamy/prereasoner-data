// Runs the Excel add-in's task pane (web/public/office/excel) at its own address, with its page and scripts served from
// web/public, and Office.js, Firebase and the services stood in for: a workbook the caller edits (window.__excel), an
// account, a realtime database the caller drives (window.__rtdb), and the services' replies.
const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');

const publicDir = path.resolve(__dirname, '../../public');
const PANE_URL = 'https://chat.prereasoner.com/office/excel/taskpane.html';
const conversation = 'c_0123456789abcdef0123456789abcdef';
const types = {'.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.html': 'text/html; charset=utf-8', '.png': 'image/png'};

const firebase = {
  'firebase-app.js': 'export function initializeApp(){return {}}',
  'firebase-auth.js': `
    const auth = {currentUser: null}, observers = [];
    const account = uid => ({uid, providerData: [{providerId: 'microsoft.com'}]});
    window.__auth = {signIn(uid){ auth.currentUser = uid ? account(uid) : null; observers.forEach(cb => cb(auth.currentUser)); }};
    export function getAuth(){ return auth; }
    export class OAuthProvider {
      constructor(id){ this.providerId = id; }
      static credentialFromJSON(json){ return json; }
      credential(tokens){ return {providerId: this.providerId, ...tokens}; }
    }
    export function onAuthStateChanged(_, cb){
      observers.push(cb);
      setTimeout(() => { if (window.__options.signedIn !== false) auth.currentUser = account('excel-user'); cb(auth.currentUser); }, 0);
      return () => {};
    }
    export async function signInWithCredential(_, credential){
      if (window.__options.signInError) throw Object.assign(new Error('refused'), {code: window.__options.signInError});
      window.__signedInWith = credential;
      window.__auth.signIn('excel-user');
    }
    export async function getIdToken(){ return 'id-token'; }`,
  'firebase-database.js': `
    const listeners = [];
    window.__rtdb = {
      value(path, value){ listeners.filter(l => l.path === path).forEach(l => l.cb({val: () => value})); },
      paths(){ return listeners.map(l => l.path); }
    };
    export function getDatabase(){ return {}; }
    export function ref(_, path){ return {path}; }
    export function onValue(target, cb){
      const listener = {path: target.path, cb};
      listeners.push(listener);
      return () => { const index = listeners.indexOf(listener); if (index >= 0) listeners.splice(index, 1); };
    }`
};

// Excel as the pane uses it. window.__excel: {sheets: [{name, rows, hidden, rowCount, columnCount}], active, editing}.
// While `editing`, a batch's sync fails as Excel fails it, unless the batch was asked to wait for the cell
// (RunOptions.delayForCellEdit): its first sync then goes through once the cell is left. `hold`: a workbook slow to read.
const office = `
  const types = {boolean: 'Boolean', error: 'Error', double: 'Double', string: 'String', empty: 'Empty'};
  const range = (rows, rowCount = rows.length, columnCount = Math.max(1, ...rows.map(row => row.length))) => ({
    rowIndex: 0, columnIndex: 0, rowCount: Math.max(1, rowCount), columnCount, load(){}, values: rows, isNullObject: false,
    valueTypes: rows.map(row => row.map(value => typeof value === 'number' ? types.double : value === '' ? types.empty : types.string)),
    numberFormat: rows.map(row => row.map(() => 'General')),
    getCellProperties(){ return {value: []}; }, getMergedAreasOrNullObject(){ return {isNullObject: true, load(){}}; }
  });
  window.__excel = Object.assign({editing: false, runs: []}, window.__options.workbook);
  window.Excel = {RangeValueType: types, SheetVisibility: {visible: 'Visible', hidden: 'Hidden'}, async run(options, batch) {
    if (typeof options === 'function') { batch = options; options = {}; }
    const book = window.__excel;
    book.runs.push(options);
    let delayed = options.delayForCellEdit;
    const sync = async () => {
      if (book.editing && !options.delayForCellEdit) throw Object.assign(new Error('Excel is in cell-editing mode.'), {code: 'InvalidOperationInCellEditMode'});
      while (book.editing || (book.hold && !delayed)) await new Promise(resolve => setTimeout(resolve, 10));
      delayed = false;
      if (book.fail) throw new Error(book.fail);
    };
    const items = book.sheets.map(sheet => ({
      name: sheet.name, visibility: sheet.hidden ? 'Hidden' : 'Visible',
      getUsedRange(){ return range(sheet.rows, sheet.rowCount, sheet.columnCount); },
      getRangeByIndexes(row, column, height, width){ return range(sheet.rows.slice(row, row + height).map(cells => cells.slice(column, column + width))); }
    }));
    return batch({sync, workbook: {use1904DateSystem: false, load(){}, worksheets: {items, load(){},
      getActiveWorksheet(){ return {name: book.active || items[0].name, load(){}}; }}}});
  }};
  window.__dialogs = [];
  window.Office = {
    onReady: async () => {}, AsyncResultStatus: {Succeeded: 'succeeded'},
    EventType: {DialogMessageReceived: 'message', DialogEventReceived: 'event'},
    context: {requirements: {isSetSupported: () => true}, document: {url: 'https://example.com/Orders.xlsx'}, ui: {
      displayDialogAsync(url, options, callback) {
        if (window.__options.dialogError) return callback({status: 'failed', error: {code: window.__options.dialogError}});
        const handlers = {}, dialog = {url, closed: false, close(){ dialog.closed = true; }, addEventHandler(type, handler){ handlers[type] = handler; },
          send(message){ handlers.message({origin: location.origin, message: JSON.stringify(message)}); }, event(error){ handlers.event({error}); }};
        window.__dialogs.push(dialog);
        callback({status: 'succeeded', value: dialog});
      }
    }}
  };`;

const orders = [['Region', 'Product', 'Units', 'Revenue'], ['North', 'Lamp', 40, 1200], ['South', 'Lamp', 25, 750], ['North', 'Chair', 12, 960]];
const starters = ['How many rows are in "Orders"?', 'Count rows in "Orders" by "Region".', 'What is the total "Revenue" in "Orders"?'];

// Opens the pane. `options`: workbook ({sheets, active}), signedIn, signInError, dialogError, query ('?view=history'), and
// `replies`: a service's path to its reply, as {status, body}, 'network' for a request that never arrives, or a function
// of (body, how many requests came before it) that returns one. `/chat` without a reply waits: `pane.asked` holds each
// question ({body, answer(reply)}). -> {requests, of(path), asked}: what the pane sent, in order; a body is as the service
// reads it.
async function openPane(page, options = {}) {
  const pane = {requests: [], asked: [], of: name => pane.requests.filter(request => request.path === name).map(request => request.body)};
  const shown = {workbook: {sheets: [{name: 'Orders', rows: orders}]}, ...options};
  delete shown.replies;
  const replies = {
    '/chat/suggestions': {body: {source: 'gemini', questions: starters}},
    '/api/spreadsheet/conversation/restore': {body: {conversation_id: null, state: null, source_hash: '', turns: []}},
    '/api/spreadsheet/conversation/state': {body: {}},
    '/api/spreadsheet/conversation/clear': {body: {}},
    '/api/conversations': {body: {conversations: []}},
    // Each copy of the workbook has its hash; a chat is started where none is named.
    '/api/conversation/sync': (body, count) => ({body: {conversation_id: body.id || conversation, changed: true, source_hash: String(count % 10).repeat(64)}}),
    ...options.replies
  };
  await page.addInitScript(given => { window.__options = given; }, shown);
  await page.route('https://appsforoffice.microsoft.com/**', route => route.fulfill({contentType: 'text/javascript', body: office}));
  await page.route('https://www.gstatic.com/firebasejs/**', route => route.fulfill({contentType: 'text/javascript',
    headers: {'access-control-allow-origin': '*'}, body: firebase[path.basename(new URL(route.request().url()).pathname)]}));
  await page.route('https://chat.prereasoner.com/**', async route => {
    const request = route.request(), url = new URL(request.url()), name = url.pathname;
    if (name in replies || name === '/chat') {
      const sent = request.postDataBuffer(), headers = request.headers();
      const body = sent ? JSON.parse((headers['content-encoding'] === 'gzip' ? zlib.gunzipSync(sent) : sent).toString('utf8')) : Object.fromEntries(url.searchParams);
      const count = pane.of(name).length;
      pane.requests.push({path: name, body, headers});
      const reply = name in replies ? await (typeof replies[name] === 'function' ? replies[name](body, count) : replies[name])
        : await new Promise(resolve => pane.asked.push({body, answer: resolve}));
      if (reply === 'network') return route.abort('failed');
      return route.fulfill({status: reply.status || 200, contentType: reply.type || 'application/json',
        body: typeof reply.body === 'string' ? reply.body : JSON.stringify(reply.body || {})}).catch(() => {});
    }
    const file = path.join(publicDir, name);
    if (!file.startsWith(publicDir) || !fs.existsSync(file) || !fs.statSync(file).isFile()) return route.fulfill({status: 404, body: ''});
    return route.fulfill({contentType: types[path.extname(file)] || 'application/octet-stream', body: fs.readFileSync(file)});
  });
  await page.goto(PANE_URL + (options.query || ''));
  return pane;
}

// What the chat service answers `question` with: two steps, the answer's mark, and the chat it is kept in.
const check = (level, reason, state = 'answered') => ({level, reason, state, confidence: 0.9});
const views = [
  {name: 'north_orders', op: 'filter', label: "where Region = 'North'", inputs: [conversation], execution: {actual: 'python'}},
  {name: 'north_total', op: 'group_agg', label: 'SUM(Revenue)', sql: 'SELECT SUM(Revenue) FROM north_orders', inputs: ['north_orders'], is_output: true, execution: {actual: 'python'}}
];
const analysis = {slug: 'north_revenue', analysis_id: 'a_' + '1'.repeat(32), revision: 3};
const answered = (reply, engine = {}) => ({body: {reply, conversation_id: conversation, traces: [{jobId: 'job-1', question: 'the sum of Revenue where Region is North',
  engine: {views, analysis, check: check('very_likely_correct', 'This answer is very likely correct.'), ...engine}}]}});

module.exports = {PANE_URL, conversation, orders, starters, views, analysis, check, openPane, answered};
