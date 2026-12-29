// The home page sends picked sheets to a conversation at once (syncPicked), so the engine prepares them while the
// question is typed, and Ask keeps that conversation only while its sheets are the ones sent (syncedConversation).
// Runs the page's own code (index.html, workbook-conversations.js) in a VM with fetch stubbed.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const zlib = require('zlib');
const { webcrypto } = require('crypto');

const pub = path.join(__dirname, '..', 'public');
const html = fs.readFileSync(path.join(pub, 'index.html'), 'utf8');
const conversations = fs.readFileSync(path.join(pub, 'lib', 'workbook-conversations.js'), 'utf8');
const between = (text, start, end) => {
  const from = text.indexOf(start), to = text.indexOf(end, from);
  assert(from >= 0 && to > from, `the source between ${start} and ${end}`);
  return text.slice(from, to);
};
const source = [
  between(conversations, 'async function sheetsFingerprint', '// A reopened conversation'),
  between(conversations, 'async function syncSheets', 'async function uploadedSource'),
  between(html, 'let EARLY_SYNC=null;', '$(\'file\').addEventListener'),
].join('\n');

function page({ signedIn = true, sample = false } = {}) {
  const sent = [], store = new Map();
  const context = vm.createContext({
    TextEncoder, crypto: webcrypto, JSON, Object, Array, Uint8Array, Error,
    API_BASE: 'https://engine.test', SS: { UPLOADED: 'pr_uploaded' },
    sessionStorage: { setItem: (k, v) => store.set(k, v), getItem: k => store.get(k) ?? null },
    window: { __uid: signedIn ? 'u1' : null, ensureToken: async () => 'token' },
    CompressionStream, Blob, Response,
    fetch: async (url, init) => {
      const gzip = init.headers['Content-Encoding'] === 'gzip';
      const body = JSON.parse(gzip ? zlib.gunzipSync(init.body).toString('utf8') : init.body);
      sent.push({ url, body, gzip });
      return { ok: true, status: 200, json: async () => ({ conversation_id: body.id || `c_${String(sent.length).padStart(32, '0')}`, source_hash: `h${sent.length}` }) };
    },
  });
  vm.runInContext(fs.readFileSync(path.join(pub, 'lib', 'upload-limits.js'), 'utf8'), context);     // as the page loads it first
  vm.runInContext(source + `\nvar SHEETS=[{name:'orders',data:'a,b\\n1,2\\n'}], isSample=${sample};`, context);
  return { context, sent, store, run: code => vm.runInContext(code, context) };
}

(async () => {
  // Picked while signed in: one sync to a new conversation; picking the same sheets again sends nothing.
  const p = page();
  p.run('syncPicked()');
  const first = await p.run('syncedConversation(SHEETS)');
  assert.strictEqual(p.sent.length, 1);
  assert.strictEqual(p.sent[0].url, 'https://engine.test/api/conversation/sync');
  assert.strictEqual(p.sent[0].body.id, '');
  assert.strictEqual(p.sent[0].gzip, true, 'the sheets go gzip-compressed (upload-limits.js syncBody)');
  assert.strictEqual(first.conversation_id, 'c_' + '1'.padStart(32, '0'));
  assert.deepStrictEqual(JSON.parse(p.store.get('pr_uploaded')).cid, first.conversation_id,
    'the reason page finds the upload recorded and does not send the sheets again');
  p.run('syncPicked()');
  await p.run('syncedConversation(SHEETS)');
  assert.strictEqual(p.sent.length, 1, 'the same sheets are not sent twice');

  // Another sheet added: sent again to the same conversation, which Ask keeps.
  p.run(`SHEETS.push({name:'customers',data:'x,y\\n3,4\\n'}); syncPicked()`);
  const second = await p.run('syncedConversation(SHEETS)');
  assert.strictEqual(p.sent.length, 2);
  assert.strictEqual(p.sent[1].body.id, first.conversation_id);
  assert.strictEqual(second.conversation_id, first.conversation_id);

  // Sheets changed since the last sync: Ask starts a new conversation (the reason page uploads them).
  p.run(`SHEETS[0]={name:'orders',data:'a,b\\n9,9\\n'}`);
  assert.strictEqual(await p.run('syncedConversation(SHEETS)'), null);

  // A sheet without a data row is never sent early, and Ask does not keep a conversation for fewer sheets.
  const q = page();
  q.run(`SHEETS.push({name:'empty',data:'only a header\\n'}); syncPicked()`);
  assert.strictEqual(await q.run('syncedConversation(SHEETS.filter(sheetHasRows))'), null);
  assert.strictEqual(q.sent.length, 0);

  // Signed out, or still the demo: nothing is sent.
  for (const options of [{ signedIn: false }, { sample: true }]) {
    const r = page(options);
    r.run('syncPicked()');
    assert.strictEqual(await r.run('syncedConversation(SHEETS)'), null);
    assert.strictEqual(r.sent.length, 0, JSON.stringify(options));
  }

  // Where the page sends them (a file pick, a chip's removal, the picker's return) and that Ask keeps the conversation:
  // tests/browser/home-page.spec.js.

  // A user the home page opens signed in as is published as window.__uid, which syncPicked reads: the page restored
  // the user with auth.authStateReady() alone, only ensureSignedIn published one, and a returning user's picked file
  // was sent only at Ask (2026-12-12). firebase-init.js runs here with its Firebase modules stubbed.
  const stub = code => 'data:text/javascript,' + encodeURIComponent(code);
  const firebaseModule = name => new RegExp(`"https://www\\.gstatic\\.com/firebasejs/[^"]+/firebase-${name}\\.js"`);
  const init = fs.readFileSync(path.join(pub, 'lib', 'firebase-init.js'), 'utf8')
    .replace(firebaseModule('app'), JSON.stringify(stub('export const initializeApp=()=>({});')))
    .replace(firebaseModule('auth'), JSON.stringify(stub(
      'export const getAuth=()=>({authStateReady:async()=>{},get currentUser(){return globalThis.__signedIn;}});' +
      'export class GoogleAuthProvider{};export class OAuthProvider{};export const signInWithRedirect=async()=>{};' +
      'export const getRedirectResult=async()=>null;export const getIdToken=async()=>"token";' +
      'export const signInAnonymously=async()=>{};export const signInWithCredential=async()=>{};export const signOut=async()=>{};')))
    .replace(firebaseModule('database'), JSON.stringify(stub(
      'export const getDatabase=()=>({});export const ref=()=>({});export const onValue=()=>()=>{};' +
      'export const onChildAdded=()=>()=>{};export const off=()=>{};')))
    .replace('"./config.js"', JSON.stringify(stub('export const firebaseConfig={};export const AUTH_PROVIDER="google";')))
    .replace("import './result-wire.js';", '');
  globalThis.window = {};
  globalThis.__signedIn = { uid: 'returning' };
  const firebase = await import(stub(init));
  assert.strictEqual((await firebase.restoredUser()).uid, 'returning');
  assert.strictEqual(window.__uid, 'returning', 'a restored user is published as window.__uid');
  globalThis.window = {};
  globalThis.__signedIn = null;
  assert.strictEqual(await firebase.restoredUser(), null);
  assert.strictEqual(window.__uid, undefined, 'no user is published when signed out');

  // A chat opened from Home's history merges the turns the server kept, as a direct link does (the outside review of
  // 238f100d, 2026-12-16: Home loaded no turn renderer, so the loader kept the snapshot's turns alone, and marked the
  // read done, so the reason page skipped its own read: a turn asked in another tab or settled after its page went
  // was missing). Every page that loads the conversations script loads the renderer before it, each at one version.
  const pages = ['index.html', 'reason.html'].map(name => [name, fs.readFileSync(path.join(pub, name), 'utf8')]);
  const versions = {};
  for (const [name, text] of pages) {
    const renderer = text.search(/lib\/turn-renderer\.js\?v=\d+/), loader = text.search(/lib\/workbook-conversations\.js\?v=\d+/);
    assert(renderer >= 0 && loader > renderer, `${name} loads the turn renderer before the conversations script`);
    for (const [, file, version] of text.matchAll(/lib\/(turn-renderer|workbook-conversations)\.js\?v=(\d+)/g))
      (versions[file] = versions[file] || new Set()).add(version);
  }
  for (const [file, seen] of Object.entries(versions)) assert.strictEqual(seen.size, 1, `${file} at one version on every page`);
  const renderer = fs.readFileSync(path.join(pub, 'lib', 'turn-renderer.js'), 'utf8');
  const loaderSource = [between(conversations, 'function ownSheets', 'function storedName('),
    between(conversations, 'let conversationLoad=0;', 'async function openConversation'),
    between(conversations, 'function withKeptTurns', 'function restoreConvState')].join('\n');
  async function opened(withRenderer, turns, tables = []) {
    const handed = [];
    const context = vm.createContext({ JSON, Object, Array, Map, String, Number, location: { pathname: '/', search: '' },
      API_BASE: 'https://engine.test', embedded: () => false, SS: { TABLES: 'pr_tables', Q: 'pr_q' }, conversationSourceFields: () => ({}),
      SHEET_HANDOFF: { put: async (_key, sheets, { fields }) => { handed.push(fields); handed.push(sheets); return true; } },
      window: { ensureToken: async () => 'token' },
      fetch: async () => ({ ok: true, json: async () => ({ conversation_id: 'c_1', question: 'q', tables,
        state: { v: 3, cid: 'c_1', turns: [{ q: 'Bravo', reply: 'Saved Bravo', key: 'a'.repeat(32) }], sheets: [], history: [] }, turns }) }) });
    if (withRenderer) { context.self = context.window; vm.runInContext(renderer, context); context.window.PrereasonerTurnRenderer = context.self.PrereasonerTurnRenderer || context.PrereasonerTurnRenderer; }
    vm.runInContext(loaderSource, context);
    assert.strictEqual(await vm.runInContext("loadConversation('c_1')", context), 200);
    return tables.length ? JSON.parse(JSON.stringify(handed[1])) : handed[0];
  }
  const keptTurns = [{ key: 'a'.repeat(32), seq: 1, question: 'Bravo', status: 'chat', reply: 'Saved Bravo' },
    { key: 'b'.repeat(32), seq: 2, question: 'What changed?', status: 'chat', reply: 'The second message.' }];
  const merged = await opened(true, keptTurns);
  assert.deepStrictEqual(JSON.parse(merged.pr_conv_state).turns.map(turn => turn.q), ['Bravo', 'What changed?'],
    "Home's loader keeps the server's second turn");
  assert.strictEqual(merged.pr_turns_read, 'c_1', 'a read the loader merged is marked done');
  assert.strictEqual((await opened(false, keptTurns)).pr_turns_read, null, 'a read no merge ran is left to the reason page');
  assert.strictEqual((await opened(true, undefined)).pr_turns_read, null, 'a reply without the kept turns is left to the reason page');

  // A sheet of an opened chat is called what its tab is called; the store's identifier read "sales_us" (2026-12-25).
  assert.deepStrictEqual(await opened(true, keptTurns, [{ name: 'sales_us', display_name: 'Sales (US)', data: 'a\n1' }, { name: 'orders', data: 'b\n2' }]),
    [{ name: 'Sales (US)', data: 'a\n1' }, { name: 'orders', data: 'b\n2' }]);

  // A sheets upload's expanded body is bounded (upload-limits.js syncBytes, the engine's MAX_SYNC_BYTES, equal to one
  // request's body until Cloud Run measures more): a body past it is refused in words before it is sent, and one inside
  // it is sent (B0, 2026-12-17).
  const limits = fs.readFileSync(path.join(pub, 'lib', 'upload-limits.js'), 'utf8');
  const shared = {};
  vm.runInNewContext(limits, { globalThis: shared, Object });
  assert.strictEqual(shared.UPLOAD_LIMITS.requestBytes, 30 * 1024 * 1024, 'the body the engine and the chat read');
  assert.strictEqual(shared.UPLOAD_LIMITS.syncBytes, shared.UPLOAD_LIMITS.requestBytes, 'no limit raised before Cloud Run measures it');
  const bounded = page();
  bounded.context.UPLOAD_LIMITS = { requestBytes: 120, syncBytes: 120 };
  bounded.run(`SHEETS=[{name:'reviews',data:'r\\n${'x'.repeat(40)}\\n'}]`);
  await bounded.run(`syncSheets('token','','q','f')`);
  assert.strictEqual(bounded.sent.length, 1, 'a body inside the limit is sent');
  bounded.run(`SHEETS=[{name:'reviews',data:'r\\n${'x'.repeat(120)}\\n'}]`);
  await assert.rejects(bounded.run(`syncSheets('token','','q','f')`), /larger than one upload holds/);
  assert.strictEqual(bounded.sent.length, 1, 'a body past the limit is never sent');
  // At the limit itself, in bytes as sent (the eleventh outside review, 2026-12-17): cells whose JSON escapes or UTF-8
  // bytes outnumber their characters, padded to one byte under, at and one over the body the engine reads. Counted in
  // characters, each of these bodies is millions under it.
  for (const kind of ['escapes', 'multibyte']) {
    const special = kind === 'escapes' ? '\\"\n\u0001'.repeat(1 << 20) : 'é€😀'.repeat(1 << 20);
    const exact = page();
    exact.context.UPLOAD_LIMITS = shared.UPLOAD_LIMITS;
    const limit = shared.UPLOAD_LIMITS.syncBytes, cells = pad => [{name: 'cells', data: 'cell\n' + special + '\n' + 'a'.repeat(pad)}];
    const bytes = tables => Buffer.byteLength(JSON.stringify({id: '', question: 'q', tables}));
    const base = bytes(cells(0));
    for (const over of [-1, 0, 1]) {
      exact.context.SHEETS = cells(limit + over - base);
      assert.strictEqual(bytes(exact.context.SHEETS), limit + over);
      assert(exact.context.SHEETS[0].data.length < limit - 4 * 1048576, 'counted in characters, it is far under');
      const before = exact.sent.length;
      if (over > 0) await assert.rejects(exact.run(`syncSheets('token','','q','f')`), /larger than one upload holds \(30 MB\)/);
      else await exact.run(`syncSheets('token','','q','f')`);
      assert.strictEqual(exact.sent.length - before, over > 0 ? 0 : 1, `${kind}, ${over} byte(s) from the limit`);
    }
  }
  // Every page that runs the sheets' sync loads the upload limits, whose syncBody it reads when it sends: the chat page
  // loaded none until 2026-12-20, so its uploads went unmeasured.
  for (const name of fs.readdirSync(pub).filter(file => file.endsWith('.html'))) {
    const html = fs.readFileSync(path.join(pub, name), 'utf8');
    const sync = html.search(/<script src="\/?lib\/workbook-conversations\.js/);
    if (sync < 0) continue;
    const limits = html.search(/<script src="\/?lib\/upload-limits\.js/);
    assert(limits >= 0, `${name} loads the upload limits`);
  }
  console.log('early sync: passed');
})().catch(error => { console.error(error); process.exit(1); });
