// Dependency-free regression checks for reference-data state in the production classic script.
// Run: node web/tests/workbook_reference.test.js
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const {holdsParts, shownIn} = require('./thread_stand_in.js');

const referenceSource = fs.readFileSync(
  path.join(__dirname, '..', 'public', 'lib', 'workbook-reference.js'), 'utf8');
// The upload limits load before the page's conversation code (reason.html), whose sync sends through their syncBody.
const conversationSource = fs.readFileSync(path.join(__dirname, '..', 'public', 'lib', 'upload-limits.js'), 'utf8') + '\n'
  + fs.readFileSync(path.join(__dirname, '..', 'public', 'lib', 'workbook-conversations.js'), 'utf8');
const embeddedSource = fs.readFileSync(path.join(__dirname, '..', 'public', 'lib', 'embedded.js'), 'utf8');
const workbookSource = fs.readFileSync(
  path.join(__dirname, '..', 'public', 'lib', 'workbook.js'), 'utf8');
const turnRendererSource = fs.readFileSync(
  path.join(__dirname, '..', 'public', 'lib', 'turn-renderer.js'), 'utf8');
const firebaseSource = fs.readFileSync(
  path.join(__dirname, '..', 'public', 'lib', 'firebase-init.js'), 'utf8');
const source = fs.readFileSync(path.join(__dirname,'..','public','lib','result-wire.js'),'utf8')
  + '\n' + turnRendererSource + '\n' + referenceSource + '\n' + conversationSource + '\n' + workbookSource;
assert(!/world_join:\s*'wikipedia lookup'/.test(source),
  'shared-data joins must not label non-Wikidata sources such as ECB as Wikipedia');
assert(/world_join:\s*'reference lookup'/.test(source),
  'shared-data joins must use source-neutral provenance language');
assert(firebaseSource.includes("at('dataset_semantics')") && firebaseSource.includes('onDatasetSemantics'),
  'live engine traces must carry dataset-semantics set and clear state');
assert(firebaseSource.includes("at('analysis')") && firebaseSource.includes('onAnalysis'),
  'live engine traces must carry the server-owned analysis identity');
assert(firebaseSource.includes("at('execution')") && firebaseSource.includes('onExecution'),
  'live engine traces must carry the backend that produced each call');
let finish;
const done = new Promise((resolve, reject) => { finish = error => error ? reject(error) : resolve(); });
const storage = new Map();
const context = {
  console,
  esc: value => String(value),
  setTimeout,
  clearTimeout,
  TextEncoder,
  URL,
  crypto: {randomUUID: () => 'job', subtle: require('crypto').webcrypto.subtle},
  location: {search: '', pathname: '/reason'},
  history: {replaceState() {}},
  document: {getElementById: () => null, querySelector: () => null, querySelectorAll: () => []},
  sessionStorage: {getItem: key => storage.get(key) || null, setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key)},
  localStorage: {getItem: key => storage.get('local:' + key) || null, setItem: (key, value) => storage.set('local:' + key, value)},
  SS: {TABLES: 'tables', Q: 'question', RUNNING: 'running', SOURCE_INFO: 'source_info', UPLOADED: 'uploaded', EDITS: 'edits', EDITS_OF: 'edits_of', OWNER: 'owner'},
  // lib/shared.js's handoff, with nothing waiting in IndexedDB (the browser specs cover the large path).
  SHEET_HANDOFF: {waiting: () => false, get: async () => null, put: async () => {}, clear: async () => {}},
  forgetInputEdits: async () => { storage.delete('edits_of'); },
  API_BASE: '', embedded: () => false,
  parseCSV: () => ({cols: [], rows: [], lines: []}),
  confirm: () => true,
  __finish: finish,
};
context.window = context;
vm.createContext(context);

const checks = `
(async function () {
  const realSaveConvState = saveConvState;     // later checks stub it
  try {
    if (!hasCellValue(0)) throw new Error('numeric zero must be a real reference value');
    // Upload once (2026-10-02): the sheets go to the conversation when they change, and a question names
    // them by conversation and source hash.
    SHEETS.splice(0, SHEETS.length, {name: 'orders', data: 'id,amount;1,2'});
    const synced = [];
    fetch = async (url, init) => { synced.push([url, JSON.parse(init.body)]); return {ok: true, status: 200,
      json: async () => ({conversation_id: 'c_' + '1'.repeat(32), source_hash: 'a'.repeat(64)})}; };
    sessionStorage.removeItem('pr_conversation_id');
    const first = await uploadedSource('token', 'total amount');
    if (synced.length !== 1 || synced[0][0] !== '/api/conversation/sync' || synced[0][1].id !== ''
        || synced[0][1].question !== 'total amount' || synced[0][1].tables[0].name !== 'orders')
      throw new Error('the first question uploads the sheets and starts the conversation');
    if (first.conversation_id !== 'c_' + '1'.repeat(32) || first.source_hash !== 'a'.repeat(64))
      throw new Error('the question names the stored sheets');
    await uploadedSource('token', 'how about Lyon');
    if (synced.length !== 1) throw new Error('unchanged sheets are not uploaded again');
    SHEETS[0].data = 'id,amount;1,3';
    await uploadedSource('token', 'total amount');
    if (synced.length !== 2 || synced[1][1].id !== 'c_' + '1'.repeat(32))
      throw new Error('edited sheets are uploaded to the same conversation');
    await uploadedSource('token', 'total amount', true);
    if (synced.length !== 3) throw new Error('replaced stored sheets (409) are uploaded again');
    const reopenedFields=conversationSourceFields({conversation_id: 'c_' + '1'.repeat(32), source_hash: 'b'.repeat(64), tables: SHEETS});
    for(const [key,val] of Object.entries(reopenedFields))sessionStorage.setItem(key,val);
    await settleUploadRecord();
    const reopened = await uploadedSource('token', 'total amount');
    if (synced.length !== 3 || reopened.source_hash !== 'b'.repeat(64))
      throw new Error('a reopened conversation names its stored sheets without uploading them');
    // A share of a whole reads as a percentage in the rail; any other one-number answer as before.
    J = {result: {columns: ['share'], rows: [['0.62318840579710144928']]}, unit: 'percent'};
    if (resultSummary().v !== '62.32%') throw new Error('a share was not shown as a percentage: ' + resultSummary().v);
    J = {result: {columns: ['share'], rows: [['0.30000000000000000000']]}, unit: 'percent'};
    if (resultSummary().v !== '30%') throw new Error('a share was not shown as a percentage: ' + resultSummary().v);
    J = {result: {columns: ['avg'], rows: [['0.30000000000000000000']]}};
    if (resultSummary().v !== '0.3') throw new Error('a plain fraction was shown as a percentage: ' + resultSummary().v);
    J = null;
    if (referenceKey('products', ['sku', 'category']) !== 'sku') throw new Error('reference identity ignored its join key');
    const compact = referenceRows({rows: [[0, 'zero'], ['', ''], [null, null]]});
    if (compact.length !== 1 || compact[0][0] !== 0) throw new Error('referenceRows discarded or changed zero');

    BOOK = [{id:'m1', cls:'master', name:'sku', cols:['sku','category'], rows:[['A','Apparel']],
             saved:true, dirty:true, cellAI:new Set(['0,1'])}];
    CHAT = [{q:'prior', reply:'answer'}]; SETTLED=false;
    DS_META = [{table:'orders', column:'amount', currency:'EUR'}];
    const snapshot = convSnapshot();
    if (snapshot.v !== 3) throw new Error('per-sheet execution provenance requires snapshot v3');
    const saved = snapshot.sheets[0];
    if (!saved.dirty) throw new Error('dirty state was serialized as clean');
    if (!saved.cellAI || saved.cellAI[0] !== '0,1') throw new Error('cell provenance was not serialized');
    if (!snapshot.datasetSemantics || snapshot.datasetSemantics[0].currency !== 'EUR')
      throw new Error('dataset semantics were omitted from the restorable snapshot');

    // A turn can contain several engine calls whose auto policy chose different backends.
    // A late terminal event must annotate only that call's sheets, not relabel the whole turn.
    paint = () => {}; VIEWS = []; BOOK = []; RUN = 4; AUTO = true; J = null; EXEC = null; EXEC_BY_KEY = new Map();
    noteExecution({actual:'python', verified:false}, 'call-python');
    appendView({name:'from_python', op:'select', label:'from python', columns:['v'], rows:[[1]],
      sql:'SELECT 1', python:'python one'}, null, 'call-python');
    appendView({name:'from_sql', op:'select', label:'from sql', columns:['v'], rows:[[2]],
      sql:'SELECT 2', python:'python two'}, null, 'call-sql');
    noteExecution({actual:'sql', verified:false}, 'call-sql');
    const pySheet = BOOK.find(s => s.viewName === 'from_python');
    const sqlSheet = BOOK.find(s => s.viewName === 'from_sql');
    if (sheetSource(pySheet).primary !== 'py') throw new Error('a later SQL call relabelled a Python sheet');
    if (sheetSource(sqlSheet).primary !== 'sql') throw new Error('a SQL sheet did not retain its own backend');

    // An exact decimal from the engine displays at three decimals; an uploaded cell shows as typed
    // (formesign-contracts showed "19040.46312152585994148" on its Result sheet, 2026-10-01).
    if (fmt('19040.46312152585994148', true) !== '19040.463') throw new Error('a computed decimal was not rounded for display');
    if (fmt('3.14159') !== '3.14159') throw new Error('an uploaded cell was reformatted');
    if (fmt('365.631', true) !== '365.631' || fmt('ACME 1.2345', true) !== 'ACME 1.2345')
      throw new Error('a short decimal or a text cell was changed');

    // A world lookup the finished derivation never joined leaves the workbook when the turn settles
    // (bank-marketing leads, 2026-10-01); one a world_join used stays.
    const lookupBook = BOOK, lookupViews = VIEWS, lookupRun = RUN, lookupPaint = paint;
    paint = () => {}; RUN = 9;
    for (const [op, kept] of [['filter', 0], ['world_join', 2]]) {
      BOOK = [{id:'u', cls:'input', name:'leads'}, {id:'r9_1', cls:'ref', name:'city'},
              {id:'r9_2', cls:'ref', name:'city'}, {id:'v9_1', cls:'deriv', name:'count', result:true}];
      VIEWS = [{op, name:'step'}, {op:'group_agg', name:'count'}];
      dropUnusedLookups();
      if (BOOK.filter(s => s.cls === 'ref').length !== kept)
        throw new Error(op + ' kept ' + BOOK.filter(s => s.cls === 'ref').length + ' lookup sheets');
    }
    BOOK = lookupBook; VIEWS = lookupViews; RUN = lookupRun; paint = lookupPaint;

    // The flat tab strip names each sheet once: a branch name tells shared step names apart, and
    // a name still shared is numbered (complex-promotions and the two-lookup FX trail, 2026-10-01).
    const tabBook = BOOK;
    BOOK = [
      {id:'u', cls:'input', name:'orders'},
      {id:'a', cls:'deriv', name:'combined', sectionLabel:'top customers'},
      {id:'b', cls:'deriv', name:'total', sectionLabel:'top customers'},
      {id:'c', cls:'deriv', name:'combined', sectionLabel:'top products'},
      {id:'d', cls:'deriv', name:'candidate pairs', sectionLabel:'gaps'},
      {id:'e', cls:'deriv', name:'reference lookup'},
      {id:'f', cls:'deriv', name:'reference lookup'},
      {id:'r', cls:'deriv', name:'not yet matched', result:true},
    ];
    const flat = flatNames();
    const named = ['a','b','c','d','e','f'].map(id => flat.get(id)).join(' | ');
    if (named !== 'combined · top customers | total | combined · top products | candidate pairs | enriched 1 | enriched 2')
      throw new Error('tab names were not made unique: ' + named);
    if (flatName(BOOK[0]) !== 'orders') throw new Error('an uploaded sheet lost its own name');
    BOOK = tabBook;

    CHAT = [{q:'prior', reply:'answer'}]; SETTLED=false; REFCANDS=[];
    const perSheet = convSnapshot();
    if (perSheet.sheets[0].execution.actual !== 'python' || perSheet.sheets[1].execution.actual !== 'sql')
      throw new Error('snapshot omitted per-sheet execution provenance');
    if (restoredSheetExecution({v:3,execution:{actual:'sql'}},{}) !== null)
      throw new Error("v3 restore relabelled an unknown sheet with the turn's final backend");
    if (restoredSheetExecution({v:2,execution:{actual:'python'}},{}).actual !== 'python')
      throw new Error('legacy snapshots lost their turn-level execution fallback');

    const hugeRows = Array.from({length:500}, (_, index) => [index, 'x'.repeat(5000)]);
    BOOK = [
      {id:'large', cls:'deriv', name:'combined', cols:['id','payload'], rows:hugeRows,
       sql:'SELECT * FROM input', python:'combined = input.for_each(...)', execution:{actual:'python',verified:false}},
      {id:'answer', cls:'deriv', name:'result', cols:['total'], rows:[[500]], result:true,
       sql:'SELECT COUNT(*) FROM combined', python:'result = combined.reduce(...)', execution:{actual:'python',verified:false}},
    ];
    const large = convSnapshot(), compacted = compactConvSnapshot(large);
    if (!compacted || conversationStateBytes(compacted) > MAX_CONVERSATION_STATE_BYTES)
      throw new Error('large snapshots were discarded instead of compacted below the server limit');
    if (!compacted.compacted || compacted.sheets[0].rows.length >= large.sheets[0].rows.length)
      throw new Error('large derived rows were not trimmed');
    if (!compacted.sheets[0].python || !compacted.sheets[1].sql || compacted.sheets[1].rows[0][0] !== 500)
      throw new Error('snapshot compaction discarded source or the scalar result');

    const safeAnalysis = {analysis_id:'a_'+'1'.repeat(32), slug:'total_sales', revision:2};
    if (!analysisHeading(safeAnalysis).includes('loadAnalysis'))
      throw new Error('a valid analysis revision did not produce a workbook link');
    const unsafeHeading = analysisHeading({analysis_id:"x');alert(1)//", slug:'total_sales', revision:2});
    if (unsafeHeading.includes('loadAnalysis') || unsafeHeading.includes('alert(1)'))
      throw new Error('an invalid stored analysis id reached an inline workbook handler');
    const linkedReply = shared.renderMarkdown('See [source](https://example.com/data) and **verify**.');
    if (!linkedReply.includes('<a href="https://example.com/data"') || !linkedReply.includes('<strong>verify</strong>'))
      throw new Error('shared turn renderer flattened answer links or emphasis');
    if (shared.renderMarkdown('[bad](javascript:alert(1))').includes('<a '))
      throw new Error('shared turn renderer accepted an unsafe link');

    paint = () => {}; saveConvState = () => {};
    let posted = null;
    window.ensureToken = async () => 'token';
    fetch = async (url, options) => { posted = JSON.parse(options.body); return {ok:true,status:200,json:async()=>({name:'sku'})}; };
    BOOK = [{id:'m2', cls:'master', name:'sku', cols:['sku','score'], rows:[[0,0]], saved:false, dirty:true}];
    await autosaveRefs();
    if (!posted || posted.rows.length !== 1 || posted.rows[0][0] !== 0 || posted.rows[0][1] !== 0)
      throw new Error('autosave did not preserve numeric zero');
    if (!BOOK[0].saved || BOOK[0].dirty) throw new Error('successful autosave did not settle state');

    posted = null;
    BOOK = [{id:'m-clear', cls:'master', name:'sku', cols:['sku'], rows:[], saved:true, dirty:true}];
    await autosaveRefs();
    if (!posted || posted.columns.length !== 1 || posted.rows.length !== 0)
      throw new Error('clearing a saved reference left its stale server copy in use');

    fetch = async () => ({ok:false,status:400,json:async()=>({error:'duplicate sku key: A'})});
    BOOK = [{id:'m3', cls:'master', name:'sku', cols:['sku','category'], rows:[['A','x']], saved:false, dirty:true}];
    let rejected = false;
    try { await autosaveRefs(); } catch (error) { rejected = /duplicate sku key/.test(String(error.message)); }
    if (!rejected) throw new Error('autosave swallowed a server validation failure');
    if (BOOK[0].saved || !BOOK[0].dirty) throw new Error('failed autosave falsely marked reference clean');

    // Turn transition: a follow-up data turn must retire the PRIOR turn's stale steps, never show a stale/fresh
    // mix (regression: an Apparel total was grafted onto the previous "in France" turn's filtered/total steps).
    VIEWS = []; RUN = 7; AUTO = true;
    BOOK = [{id:'d1', cls:'deriv', name:'combined', stale:true},
            {id:'d2', cls:'deriv', name:'filtered', stale:true, sql:"SELECT * FROM x WHERE country='France'"},
            {id:'d3', cls:'deriv', name:'total', stale:true, result:true, rows:[[970]]}];
    ACTIVE = 'd3';
    appendView({op:'group_agg', columns:['sum'], rows:[[892]], sql:'SELECT SUM("amount") FROM "filtered"'});
    if (BOOK.some(s => s.stale)) throw new Error('a fresh derivation must retire the prior turn stale steps');
    if (BOOK.filter(s => s.cls === 'deriv').length !== 1) throw new Error('stale prior-turn steps were left showing');

    // A viewless data result path: dropStale (what onResult now calls when no fresh derivation exists) retires stale.
    BOOK = [{id:'s1', cls:'deriv', name:'filtered', stale:true, sql:"WHERE country='France'"},
            {id:'s2', cls:'deriv', name:'total', stale:true, result:true, rows:[[970]]}];
    ACTIVE = 's2';
    dropStale();
    if (BOOK.some(s => s.stale)) throw new Error('a viewless data result must retire the prior turn stale steps');

    // Completeness: a typed-AST own-data answer (sql + answer, no views stack) is surfaced as ONE reasoning step,
    // so the SQL and result are visible (regression: reference-join answers showed no steps/views/SQL at all).
    VIEWS = []; RUN = 9; AUTO = true; J = null;
    BOOK = [{id:'in', cls:'input', name:'orders', cols:[], rows:[]}];
    renderTurnFromHTTP({traces:[{question:'total amount for apparel', engine:{
      sql:'SELECT SUM("orders"."amount") FROM "orders" JOIN "ordered" ON "orders"."ordered"="ordered"."ordered" WHERE "ordered"."category"=\\'Apparel\\'',
      answer:{columns:['sum'], rows:[[892]]}}}]});
    const step = BOOK.find(s => s.cls === 'deriv');
    if (!step) throw new Error('a typed-AST answer (sql+answer, no views) must surface a reasoning step');
    if (!/SUM/.test(step.sql) || step.rows[0][0] !== 892) throw new Error('the surfaced step lost the SQL or the result');

    const currencyClarify = clarifyFallbackText({
      reason:'the selected computation does not convert mixed source currencies to EUR',
      proposed:'total order amount in US dollars'
    });
    if (!currencyClarify.includes('does not convert') || !currencyClarify.includes('Try'))
      throw new Error('typed currency reason or answerable proposal was hidden by the browser fallback');
    const ordinaryClarify = clarifyFallbackText({proposed:'total revenue by country'});
    if (!ordinaryClarify.includes('Did you mean'))
      throw new Error('ordinary clarification lost its existing proposal fallback');
    // Snapshot validation is atomic; malformed legacy rows must not erase the
    // current workbook or masquerade as a valid empty answer.
    const beforeRestore=JSON.stringify(BOOK);
    if(restoreConvState({v:3,turns:[{q:'notices',reply:'three rows'}],sheets:[
      {id:'bad',cls:'deriv',cols:['notice'],rows:{1:[7]}}
    ]}))throw new Error('malformed legacy snapshot was treated as valid');
    if(JSON.stringify(BOOK)!==beforeRestore)throw new Error('failed restore partially mutated the workbook');

    // A restored snapshot names each derived sheet as the rail does now: a projection saved before it had a
    // name showed "purch result" (complex-promotions-xlsx, 2026-10-01); other saved descriptions stand.
    const keepBook = BOOK, keepPaint = paint;
    BOOK = []; paint = () => {};
    if(!restoreConvState({v:3,turns:[{q:'pairs',reply:'two gaps'}],sheets:[
      {id:'p',cls:'deriv',op:'select',name:'purch result',desc:'purch result',cols:['customer_name'],rows:[['Cara']]},
      {id:'f',cls:'deriv',op:'filter',name:'filtered',desc:'Kept only the rows where city is Paris.',cols:['city'],rows:[['Paris']]},
      {id:'i',cls:'input',name:'orders',cols:['city'],rows:[['Paris']]},
    ]}))throw new Error('a valid snapshot was not restored');
    const restoredNames = BOOK.map(sheet => [sheet.name, sheet.desc]);
    if (JSON.stringify(restoredNames) !== JSON.stringify([
      ['selected columns', 'Kept the columns the answer needs.'],
      ['filtered', 'Kept only the rows where city is Paris.'],
      ['orders', ''],
    ])) throw new Error('restored sheet names: ' + JSON.stringify(restoredNames));
    // A saved step keeps the name it was served with: its logical name and what it computes are saved with it.
    // Reopened without them, "exchange rates" read "enriched" and a breakdown, whose SQL also takes each group's
    // first line by MIN, could read "lowest" (the outside review of U1, 2026-12-15). One saved before is named as before.
    BOOK = [];
    appendView({name:'t_rearranged', op:'arrange', logical_name:'rearranged', label:'each column of Table 20 a line', columns:['_a0__c0_t'], rows:[['2018']],
      sql:'SELECT 1', inputs:['Table 20'], column_provenance:[{kind:'input',source:'upload',table:'Table 20',column:'Year'}]}, null, 'call-rates');
    const laidOut = BOOK[BOOK.length - 1];
    if (laidOut.name !== 'rearranged' || laidOut.desc !== 'Rearranged the sheet: each column of Table 20 a line.' || STATUS !== 'Rearranging the sheet…')
      throw new Error('the rearranged tab: ' + JSON.stringify([laidOut.name, laidOut.desc, STATUS]));
    appendView({name:'t_rates', op:'world_join', logical_name:'rates', label:'look up the exchange rate', columns:['amount'], rows:[['310']],
      sql:'SELECT 1', inputs:['orders']}, null, 'call-rates');
    appendView({name:'t_total', op:'group_agg', logical_name:'total', computes:'total', label:'total', columns:['city','SUM(amount)'], rows:[['Paris', 1]],
      sql:'SELECT "_t0__c0_f" AS "key_0", decimal_sum("_t0__c1_n") AS "value", decimal_min("_t0___line") AS "rank_1" FROM a GROUP BY 1', inputs:['t_rates']}, null, 'call-rates');
    CHAT = [{q:'prior', reply:'answer'}]; SETTLED = false;
    const stepSnapshot = JSON.parse(JSON.stringify(convSnapshot()));
    BOOK = [];
    if(!restoreConvState({...stepSnapshot, sheets:[...stepSnapshot.sheets,
      {id:'old', cls:'deriv', op:'world_join', name:'reference lookup', desc:'', cols:['country'], rows:[['France']]}]}))
      throw new Error('a snapshot with saved step identity was not restored');
    const reopenedSteps = BOOK.filter(sheet => sheet.cls === 'deriv').map(sheet => sheet.name);
    if (JSON.stringify(reopenedSteps) !== JSON.stringify(['rearranged', 'exchange rates', 'total', 'reference lookup']))
      throw new Error('reopened step names: ' + JSON.stringify(reopenedSteps));
    // A step of more rows than a sheet shows is saved with its first rows and its full count, and reopens from the
    // complete analysis, never as a complete sheet of its first 500 (the outside review of U1, 2026-12-15); one that
    // fits reopens from the snapshot.
    for (const [lines, reopens] of [[MAX_RENDER_ROWS + 1, false], [MAX_RENDER_ROWS, true]]) {
      BOOK = [];
      appendView({name:'t_filtered', op:'filter', logical_name:'filtered', label:'where city is Paris', columns:['city'],
        rows:Array.from({length:lines}, () => ['Paris']), sql:'SELECT 1', inputs:['orders']}, null, 'call-wide');
      const wide = JSON.parse(JSON.stringify(convSnapshot()));
      if (wide.sheets[0].rows.length !== Math.min(lines, MAX_RENDER_ROWS) || wide.sheets[0].rowCount !== lines)
        throw new Error('a saved step does not keep its full count: ' + JSON.stringify([wide.sheets[0].rows.length, wide.sheets[0].rowCount]));
      BOOK = [];
      if (restoreConvState(wide) !== reopens)
        throw new Error(lines + ' saved lines ' + (reopens ? 'did not reopen' : 'reopened as a complete sheet of ' + MAX_RENDER_ROWS));
    }
    // A step's sheet carries its first 50 lines beside how many it holds (the run's record: "lines"). A filtered sheet of
    // 120 lines read as 50 with nothing said (the Accuracy review of U1, 2026-12-15): it says so when drawn, again when
    // reopened, and a sheet that shows every line it holds says nothing.
    for (const [held, said] of [[120, 'showing the first 50 of 120 rows'], [50, null]]) {
      BOOK = []; ACTIVE = null;
      appendView({name:'t_filtered', op:'filter', logical_name:'filtered', label:"where city → country = 'France'", columns:['city'],
        rows:Array.from({length:50}, () => ['Paris']), lines:held, sql:'SELECT 1', inputs:['orders']}, null, 'call-held');
      const drawn = renderGrid(BOOK.find(sheet => sheet.cls === 'deriv'));
      if (said ? !drawn.includes(said) : drawn.includes('showing the first'))
        throw new Error('a sheet of ' + held + ' lines showing 50 ' + (said ? 'did not say so' : 'said it showed part'));
      const saved = JSON.parse(JSON.stringify(convSnapshot()));
      BOOK = [];
      if (!restoreConvState(saved)) throw new Error('a sheet of its first 50 lines did not reopen');
      const reopened = renderGrid(BOOK.find(sheet => sheet.cls === 'deriv'));
      if (said ? !reopened.includes(said) : reopened.includes('showing the first'))
        throw new Error('a reopened sheet of ' + held + ' lines lost what it shows: ' + JSON.stringify(saved.sheets[0].lines));
    }
    // A rate is shown as the European Central Bank writes it, the factor the amount was multiplied by: shown 1.075,
    // 310 × 1.075 = 333.25 sat beside 333.374. The converted amount is a computation and is rounded for display.
    if (!asTyped({kind:'reference', source:'European Central Bank', operation:'knowledgebase lookup'}) || !asTyped({kind:'input', source:'upload'}))
      throw new Error('a rate or an uploaded cell was rounded for display');
    if (asTyped({kind:'reference', source:'European Central Bank', operation:'amount × rate'}) || asTyped({kind:'derived'}) || asTyped(undefined))
      throw new Error('a computed figure was shown unrounded');
    // A cross rate (0.7796981272710332619, 22 characters on the exchange rates sheet: the fifth outside review,
    // 2026-12-15) is drawn at the fewest significant digits, six at least, at which each line's amount times it is the
    // product the exact rate gives as drawn, one precision on every sheet of the answer that shows it, the tooltip the
    // exact factor. A published rate, a rate the sheet states and a rate with no amount at hand are drawn as written.
    {
      const rateProv = {kind:'reference', source:'European Central Bank', table:'exchange rates', column:'amount → GBP rate', operation:'knowledgebase lookup'};
      const amountProv = {kind:'input', source:'upload', table:'orders', column:'amount'};
      const codeProv = {kind:'input', source:'upload', table:'orders', column:'currency'};
      const sheet = (id, rows) => ({id, cls:'deriv', name:id, cols:['_t0__c6_t', '_t0__c7_t', '_t0_rates__c10_rate'],
        columnProvenance:[codeProv, amountProv, rateProv], rows});
      const small = sheet('v_filtered', [['USD', '25', '0.7796981272710332619'], ['EUR', '95', '0.82865'], ['IDR', '10', '1234.567'], ['GBP', '118', '1']]);
      BOOK = [small];
      let drawn = renderGrid(small);
      if (!drawn.includes('>0.779698<') || drawn.includes('>0.7796981272710332619<') || !drawn.includes('title="0.7796981272710332619"'))
        throw new Error('a cross rate is not drawn at the precision that reproduces its product, its tooltip the exact factor: ' + drawn);
      if (!drawn.includes('>0.82865<') || !drawn.includes('>1234.567<') || !drawn.includes('>1<'))
        throw new Error('a published rate was not drawn as written: ' + drawn);
      // 1,000,000 at the rate is 779698.127 as drawn, which 0.779698 makes 779698: nine digits, on every sheet showing it
      const whole = sheet('v_rates', [['USD', '1000000', '0.7796981272710332619'], ['USD', '25', '0.7796981272710332619']]);
      BOOK = [whole, small];
      if (!renderGrid(whole).includes('>0.779698127<') || !renderGrid(small).includes('>0.779698127<'))
        throw new Error('a cross rate does not reproduce every product, or reads differently on two sheets of one answer: ' + renderGrid(small));
      BOOK = [];
      const bare = {id:'v_bare', cls:'deriv', name:'v_bare', cols:['_t0_rates__c10_rate'], columnProvenance:[rateProv], rows:[['0.7796981272710332619']]};
      if (!renderGrid(bare).includes('>0.7796981272710332619<')) throw new Error('a rate with no amount at hand was shortened');
      const stated = sheet('v_stated', [['USD', '25', '0.7796981272710332619']]);
      stated.columnProvenance = [codeProv, amountProv, {kind:'input', source:'upload', table:'orders', column:'amount → GBP rate'}];
      BOOK = [stated];
      if (!renderGrid(stated).includes('>0.7796981272710332619<')) throw new Error('a rate the sheet states was shortened');
    }
    // A saved reference matching this data opens as a tab with its saved rows: the engine adds each saved reference the
    // request's tables join to the request (engine/server.py, master.relevant_tables), so an answer may read it, and a
    // sheet an answer reads is shown (rule 2). U1 offered it under "+ Reference" instead, on the false premise that no
    // request carries one; taken out before release (the Accuracy review, 2026-12-15).
    const keepMasterFetch = fetch;
    window.ensureToken = async () => 'token';
    fetch = async url => ({ok: true, status: 200, json: async () => String(url).includes('name=')
      ? {name: 'tier', columns: ['tier', 'discount'], rows: [['Gold', '10%'], ['Silver', '5%']]} : {tables: [{name: 'tier'}]}});
    BOOK = [{id: 'i1', cls: 'input', name: 'orders', cols: ['customer', 'tier'], rows: [['Ann', 'Gold'], ['Bob', 'Bronze']]}];
    REFCANDS = []; MDATA = {}; MSEEN = new Set();
    await loadMaster();
    const opened = BOOK.find(sheet => sheet.cls === 'master');
    if (!opened || JSON.stringify(opened.rows) !== JSON.stringify([['Gold', '10%'], ['Silver', '5%']]) || !opened.saved)
      throw new Error('a matching saved reference did not open as a tab with its saved rows: ' + JSON.stringify(opened));
    fetch = keepMasterFetch; REFCANDS = [];
    BOOK = keepBook; paint = keepPaint;

    // The /chat body's reply replaces a streamed prefix, and a settled turn is saved again with it
    // (a first reply was saved as "Your rest", 2026-10-01). An empty body reply changes nothing.
    const keepSave = saveConvState, keepRender = renderRail;
    let resaved = 0; saveConvState = () => { resaved++; }; renderRail = () => {};
    REPLY = 'Your rest'; CONV = 'Your rest'; SETTLED = true; FAILMSG = null;
    takeBodyReply('Your restaurant total comes to 9,600.');
    if (REPLY !== 'Your restaurant total comes to 9,600.' || CONV !== REPLY || resaved !== 1)
      throw new Error('the body reply did not replace a streamed prefix');
    takeBodyReply(''); takeBodyReply(null); takeBodyReply('Your restaurant total comes to 9,600.');
    if (CONV !== 'Your restaurant total comes to 9,600.' || resaved !== 1)
      throw new Error('an empty or unchanged body reply saved the turn again');
    SETTLED = false; REPLY = 'Your rest'; CONV = null;
    takeBodyReply('Your restaurant total comes to 9,600.');
    if (REPLY !== 'Your restaurant total comes to 9,600.' || CONV !== null || resaved !== 1)
      throw new Error('an unsettled turn was saved before it finished');
    saveConvState = keepSave; renderRail = keepRender;

    // The store says whether a saved answer is stale (engine/conversations.py _answer_stale): another tab may have
    // uploaded since it was computed, and it was marked current (release review, 2026-10-07). The source record names
    // its conversation, and one another conversation of the tab wrote says nothing of this one: the page took its
    // hash, and 75 of the gate account's 86 conversations offered a recalculation (the eleventh outside review,
    // 2026-12-17). The snapshot carries no hash.
    const keepFetch = fetch, cid = 'c_' + '7'.repeat(32), elsewhere = 'c_' + '8'.repeat(32);
    sessionStorage.setItem('pr_conversation_id', cid);
    CHAT = [{q: 'total amount', reply: '10'}]; SETTLED = false; BOOK = [];
    for (const stale of [true, false]) {
      sessionStorage.setItem('source_info', JSON.stringify({cid: elsewhere, kind: 'google-sheets', stale: !stale}));
      let posted = null;
      fetch = async (url, init) => { posted = JSON.parse(init.body); return {ok: true, status: 200, json: async () => ({saved: cid, stale})}; };
      realSaveConvState();
      await new Promise(resolve => setTimeout(resolve, 760));      // the save is debounced by 700 ms
      const info = currentSourceInfo();
      if (info.cid !== cid || info.stale !== stale || info.kind || !posted || 'sourceHash' in posted.state)
        throw new Error("a saved answer did not take the store's word for its own conversation: " + JSON.stringify(info));
    }
    sessionStorage.setItem('source_info', JSON.stringify({cid: elsewhere, kind: 'csv', stale: true}));
    if (Object.keys(currentSourceInfo()).length)
      throw new Error("another conversation's source record was read as this one's: " + JSON.stringify(currentSourceInfo()));
    // A sync says in its own response whether the answer shown is stale (the Accuracy review, 2026-12-17): a real edit
    // shows at once, with no reload, and the same sheets say current, in this conversation's own record.
    for (const stale of [true, false]) {
      sessionStorage.setItem('source_info', JSON.stringify({cid, kind: 'csv', stale: !stale}));
      fetch = async () => ({ok: true, status: 200,
        json: async () => ({conversation_id: cid, source_hash: 'c'.repeat(64), changed: stale, dataset_version: 2, stale})});
      const source = await uploadedSource('token', 'total amount', true);
      const info = currentSourceInfo();
      if (source.conversation_id !== cid || info.cid !== cid || info.stale !== stale || info.kind !== 'csv')
        throw new Error("a sync's word on the answer shown was not taken at once: " + JSON.stringify(info));
    }
    // The store's word about another conversation is not this page's: it neither marks this one stale nor clears it.
    for (const stale of [true, false]) {
      sessionStorage.setItem('source_info', JSON.stringify({cid, kind: 'csv', stale}));
      storeSaysStale(elsewhere, !stale);
      const info = currentSourceInfo();
      if (info.cid !== cid || info.stale !== stale)
        throw new Error("another conversation's word changed this one's: " + JSON.stringify(info));
    }
    fetch = keepFetch;

    // The own-data path's sheets alias its store's columns (_t0__c3_f): the header reads the request's name for
    // each from its provenance, the knowledgebase's column under its table with the reference's icon, the upload's
    // with its own; a line's own column reads its name alone (2026-12-09). A store column with no such record,
    // and any other engine alias, still splits into its table and column.
    const store = renderGrid({id: 'v1', cls: 'deriv', cols: ['_t0___role', '_t0__c2_n', '_t0__c3_f', '_t1__c9_f'],
      rows: [['record', 100, 'France', 'x']],
      columnProvenance: [{kind: 'derived', source: 'Prereasoner', column: 'line kind', operation: 'line'},
        {kind: 'input', source: 'upload', table: 'customers', column: 'amount'},
        {kind: 'reference', source: 'Wikidata', table: 'customers', column: 'city → country', operation: 'knowledgebase lookup'},
        {kind: 'derived', source: 'Prereasoner'}]});
    for (const shown of ['>line kind<', '>amount<span class=tabtag', '>city → country<span class=tabtag',
                         'aria-label="Reference data from Wikidata · knowledgebase lookup"><path d="M6 1.5a4.5', 'aria-label="From your uploaded data"><path d="M3 1.5h4', '>c9_f<span class=tabtag'])
      if (!store.includes(shown)) throw new Error('a store column was not named from its provenance: ' + shown + ' in ' + store);
    if (store.includes('>c3_f<') || store.includes('>_role<') || store.includes('_t0</span>'))
      throw new Error('a store column kept its store name: ' + store);
    // Any store column the engine computes reads the name its badge gives: a melted view's cell and the column it is
    // under, a prose column's number of words (the census of the program forms' sheets, 2026-12-16: a peer rank's sheet
    // read "_t0_peers_ n").
    const melted = renderGrid({id: 'v2', cls: 'deriv', cols: ['_t0_peers___name', '_t0_peers___n', '_t0__c6_w'],
      rows: [['Score', 7, 5]],
      columnProvenance: [{kind: 'derived', source: 'Prereasoner', column: 'column', operation: 'cells'},
        {kind: 'derived', source: 'Prereasoner', column: 'cell', operation: 'cells'},
        {kind: 'derived', source: 'Prereasoner', column: 'number of words of Notes', operation: 'words'}]});
    for (const shown of ['>column<', '>cell<', '>number of words of Notes<'])
      if (!melted.includes(shown)) throw new Error('a computed store column was not named from its provenance: ' + shown + ' in ' + melted);
    if (/_t0_peers_|>name<|>n<|c6_w/.test(melted)) throw new Error('a computed store column kept its store name: ' + melted);

    // A turn across its HTTP attempts (the 2026-12-15 review): one trace id and one subscription shared by the first
    // request and the one after a 409 failed the turn on the first attempt's error, and took any late event of a retired
    // attempt as the turn's. The class: every first status (409, the service's own 503, a gateway's 504 and 429, a
    // network failure) times every second outcome (after a 409 the second request's; otherwise what the trace does).
    {
      const held = {fetch, fail, markTurnDone, takeBodyReply, uploadedSource, storeSource, renderRail, setConversation, addCall,
        setTimeout, randomUUID: crypto.randomUUID, uid: window.__uid, subscribe: window.subscribeTurn,
        traceStart: window.PrereasonerTurnRenderer.TRACE_START_MS, executionRequestFields: typeof executionRequestFields === 'function' ? executionRequestFields : null};
      const OUT = {200: {status: 200, trace: 'http'}, 409: {status: 409, trace: 'refused'},
        503: {status: 503, trace: 'none'}, '504 late': {status: 504, trace: 'late'}, '504 error': {status: 504, trace: 'error'},
        '504 none': {status: 504, trace: 'none'}, '429 late': {status: 429, trace: 'late'}, '429 error': {status: 429, trace: 'error'},
        '429 none': {status: 429, trace: 'none'}, 'network late': {status: 'network', trace: 'late'},
        'network error': {status: 'network', trace: 'error'}, 'network none': {status: 'network', trace: 'none'}};
      let serial = 0;
      crypto.randomUUID = () => 'turn-' + (++serial);
      const realSetTimeout = held.setTimeout;
      setTimeout = (fn, ms) => ms >= 5000 ? 0 : realSetTimeout(fn, ms);     // the watch over a quiet turn never looks here
      window.PrereasonerTurnRenderer.TRACE_START_MS = 30;
      executionRequestFields = () => ({});
      uploadedSource = async () => ({conversation_id: 'c_' + '1'.repeat(32), source_hash: 'a'.repeat(64)});
      storeSource = async () => ({conversation_id: 'c_' + '1'.repeat(32), source_hash: 'b'.repeat(64)});   // after a 409: the store's sheets
      renderRail = () => {}; setConversation = () => {}; addCall = () => {};
      window.ensureToken = async () => 'token';
      window.__uid = 'user';
      const runTurn = async steps => {
        let at = 0;
        const ids = [], handlers = new Map(), late = [], got = {};
        const push = (id, event) => { const listen = handlers.get(id); if (listen) event(listen); };
        // a subscription is never torn down here: the page itself must ignore an attempt it left
        window.subscribeTurn = (uid, id, listen) => { handlers.set(id, listen); return () => {}; };
        fail = message => { if (!('fail' in got)) got.fail = String(message); SETTLED = true; };
        markTurnDone = () => { if (!('done' in got)) got.done = REPLY; SETTLED = true; };
        takeBodyReply = reply => { if (reply) REPLY = reply; };
        fetch = async (url, init) => {
          const step = OUT[steps[at++]], id = JSON.parse(init.body).turnId;
          ids.push(id);
          if (step.trace !== 'none') push(id, listen => listen.onStatus('running'));
          if (step.trace === 'refused') push(id, listen => listen.onStatus('error'));
          if (step.trace === 'http') push(id, listen => listen.onReply('http success'));
          if (step.trace === 'late') late.push(() => push(id, listen => { listen.onReply('late success'); listen.onStatus('done'); }));
          if (step.trace === 'error') late.push(() => push(id, listen => listen.onStatus('error')));
          if (step.status === 'network') throw new TypeError('Failed to fetch');
          const body = step.status === 200 ? {reply: 'http success'} : step.status === 409 ? {error: 'the stored sheets were replaced'}
            : step.status === 503 ? {error: 'assistant processing is unavailable for this request'} : null;
          return {ok: step.status === 200, status: step.status, text: async () => body ? JSON.stringify(body) : '<html>gateway</html>'};
        };
        SETTLED = false; REPLY = ''; VIEWS = []; FAILMSG = null; REVISED = false; RETRYING = false; OWED = false; question = 'how much?';
        await startTurn();
        await new Promise(resolve => realSetTimeout(resolve, 5));
        for (const old of ids.slice(0, -1)) push(old, listen => { listen.onReply('a retired attempt'); listen.onStatus('done'); });
        for (const event of late.splice(0)) event();
        for (let waited = 0; !('done' in got) && !('fail' in got) && waited < 100; waited++) await new Promise(resolve => realSetTimeout(resolve, 5));
        return {ids, got};
      };
      const seconds = ['200', '409', '503', '504 late', '504 error', '504 none', '429 late', '429 error', '429 none', 'network late', 'network error', 'network none'];
      try {
        for (const first of ['409', '503', '504', '429', 'network']) {
          for (const then of first === '409' ? seconds : ['late', 'error', 'none']) {
            const steps = first === '409' ? ['409', then] : first === '503' ? ['503'] : [first + ' ' + then];
            const label = first + ' then ' + then, last = OUT[steps[steps.length - 1]];
            const {ids, got} = await runTurn(steps);
            if (new Set(ids).size !== steps.length) throw new Error(label + ': each HTTP attempt has its own trace id: ' + ids);
            if (got.done === 'a retired attempt') throw new Error(label + ": a retired attempt's trace answered the turn");
            const service = last.status === 503;
            if (steps.length === 2 && steps[1] === '409') {
              // asked once more only: refused again, the turn ends with the page's own word, never the service's
              if (got.fail !== SHEETS_KEPT_CHANGING || 'done' in got) throw new Error(label + ': the page ends it: ' + JSON.stringify(got));
            } else if (service) {
              // a failure with the service's words: they were drawn as the answer, a warning sign before them (2026-12-24)
              if (got.fail !== 'assistant processing is unavailable for this request' || 'done' in got) throw new Error(label + ': the service error ends it: ' + JSON.stringify(got));
            } else if (last.trace === 'http' || last.trace === 'late') {
              const want = last.trace === 'http' ? 'http success' : 'late success';
              if (got.done !== want || 'fail' in got) throw new Error(label + ': ' + JSON.stringify(got));
            } else if (!('fail' in got) || 'done' in got) {
              throw new Error(label + ': the turn fails: ' + JSON.stringify(got));
            }
          }
        }
      } finally {
        fetch = held.fetch; fail = held.fail; markTurnDone = held.markTurnDone; takeBodyReply = held.takeBodyReply;
        uploadedSource = held.uploadedSource; storeSource = held.storeSource; renderRail = held.renderRail; setConversation = held.setConversation; addCall = held.addCall;
        setTimeout = held.setTimeout; crypto.randomUUID = held.randomUUID; window.__uid = held.uid; window.subscribeTurn = held.subscribe;
        window.PrereasonerTurnRenderer.TRACE_START_MS = held.traceStart;
        if (held.executionRequestFields) executionRequestFields = held.executionRequestFields;
        SETTLED = false; REPLY = ''; FAILMSG = null;
      }
    }
    __finish();
  } catch (error) { __finish(error); }
}());`;

// Execute as three distinct classic scripts, matching the browser's real loading model.
vm.runInContext(fs.readFileSync(path.join(__dirname,'..','public','lib','result-wire.js'),'utf8'),context);
vm.runInContext(turnRendererSource, context, {filename: 'turn-renderer.js'});

// The rail's step presentation is one shared component (turn-renderer.js): the web workspace and the
// Google Sheets add-on's sidebar render the same sentence, lineage and backend for an engine view.
{
  const R = context.PrereasonerTurnRenderer;
  const views = [
    {name: 'france_orders', op: 'filter', label: "where country = 'France'", inputs: ['c_0123456789abcdef0123456789abcdef'],
      execution: {actual: 'python', verified: false}},
    {name: 'france_total', op: 'group_agg', label: 'SUM(amount)', sql: 'SELECT SUM(amount) FROM france_orders',
      inputs: ['france_orders'], execution: {actual: 'verify', verified: true}, is_output: true}
  ];
  const steps = R.stepsFromViews(views, {sourceName: 'orders'});
  assert.deepStrictEqual(JSON.parse(JSON.stringify(steps.map(step => [step.name, step.description, step.lineage, step.ran]))), [
    ['filtered', 'Kept only the rows where country is France.', 'orders', 'py'],
    ['total', 'Added up the values to get the total.', 'filtered', 'both']
  ]);
  // A sheet is called what its tab is called: "Q3_Sales" read "Q3 Sales" (2026-12-25).
  assert.strictEqual(R.stepsFromViews([{...views[0], inputs: ['Q3_Sales', 'Sales (US)']}])[0].lineage, 'Q3_Sales, Sales (US)');
  assert.strictEqual(R.stepStatus(views[0]), 'Filtering the rows…');
  // A filter's sentence reads every comparison in its label. The engine's month comparison names the
  // month: "total transfers signed in August" read "where signed = 8" (Chrome gate, 2026-10-02).
  const filtered = label => R.stepDescription({op: 'filter', label: label});
  assert.strictEqual(filtered('where month(signed) = 8'), 'Kept only the rows where signed is in August.');
  assert.strictEqual(filtered('where month(signed) >= 7 and month(signed) <= 9'),
    'Kept only the rows where signed is in or after July and signed is in or before September.');
  assert.strictEqual(filtered("where country = 'France' and quarter = 'Q1'"),
    'Kept only the rows where country is France and quarter is Q1.');
  assert.strictEqual(filtered('where amount >= 100'), 'Kept only the rows where amount is at least 100.');
  assert.strictEqual(filtered("where city <> 'Paris'"), 'Kept only the rows where city is not Paris.');
  assert.strictEqual(filtered("where contestant_name LIKE '%al%'"), 'Kept only the rows where contestant_name contains al.');
  const link = R.renderStepLink(steps[1], 1, {href: 'https://chat.prereasoner.com/reason/c_1'});
  assert(link.startsWith('<a class="steplink" href="https://chat.prereasoner.com/reason/c_1"'), link);
  assert(link.includes('<span class=idx>2</span>') && link.includes('from filtered · <span class="stepbackend') && link.includes('PY = SQL'), link);
  // An answer the reply lists in part links to all of it (the add-ons have no workbook, 2026-10-05).
  const partial = 'Plan: a; sum: 1\n\nThe first 10 of 1,160 rows.\n\nFrom NT. SI could answer this too.';
  assert.strictEqual(R.renderResultLink(partial, 'https://chat.prereasoner.com/reason/c_1?analysis_id=a_1&revision=2'),
    '<a class="analysis-open result-open" href="https://chat.prereasoner.com/reason/c_1?analysis_id=a_1&amp;revision=2"' +
    ' target="_blank" rel="noopener noreferrer">See all 1,160 rows in Prereasoner &#8599;</a>');
  assert.strictEqual(R.renderResultLink('1,240.00 USD', 'https://chat.prereasoner.com/reason/c_1'), '');
  assert.strictEqual(R.renderResultLink(partial, ''), '');
  assert.strictEqual(R.renderResultLink(partial, 'javascript:alert(1)'), '');
  const legacyLink = R.renderStepLink({title: 'Legacy step', operation: 'filter'}, 0);
  assert(legacyLink.includes('Legacy step'), legacyLink);
  assert.strictEqual(R.renderAsks(['total amount in France']), '<div class=cotask>read as &ldquo;total amount in France&rdquo;</div>');
  // A decomposition sends the same question twice (probe, then proposal): it is read once.
  assert.strictEqual(R.renderAsks(['top customers by spend', 'top customers by spend']),
    '<div class=cotask>read as &ldquo;top customers by spend&rdquo;</div>');
  // The user's own words are not a reading: "read as" the typed question said nothing (2026-10-04).
  assert.strictEqual(R.renderAsks(['how many orders in Paris'], 'How many orders in  Paris?'), '');
  assert.strictEqual(R.renderAsks(['total amount in Belgium in US dollars'], 'how about Belgium?'),
    '<div class=cotask>read as &ldquo;total amount in Belgium in US dollars&rdquo;</div>');
  // Every per-row calculation is a `convert` step. Only one whose columns the server traced to the
  // exchange-rate reference is described as a currency conversion (payment-commissions, 2026-10-01).
  const commission = {op: 'convert', label: 'calculated', columns: ['payments__amount', 'aggregate_operand_1'],
    column_provenance: [{kind: 'input', source: 'upload'}, {kind: 'derived', source: 'Prereasoner'}]};
  const fx = {op: 'convert', label: 'calculated', columns: ['orders__amount', 'exchange_rate__rate_to_usd'],
    column_provenance: [{kind: 'input', source: 'upload'}, {kind: 'reference', source: 'European Central Bank'}]};
  assert.strictEqual(R.stepDescription(commission), 'Calculated a new value for each row from the columns before it.');
  assert.strictEqual(R.stepDescription({op: 'join', label: 'combined'}), 'Combined your tables into one table.');
  assert.strictEqual(R.stepDescription({op: 'join', label: 'join orders + tier'}), 'Combined orders and tier into one table.');
  // An upload laid out another way before anything is computed is a sheet of its own (docs/SHEETS_AS_REASONING.md SR22,
  // 2026-12-25): its tab, a sentence that says how in the label's words, and what the next step reads.
  const rearranged = {name: 'answer_rearranged', op: 'arrange', logical_name: 'rearranged', label: 'each column of Table 20 a line', inputs: ['Table 20']};
  assert.strictEqual(R.stepLabel(rearranged), 'rearranged');
  assert.strictEqual(R.stepDescription(rearranged), 'Rearranged the sheet: each column of Table 20 a line.');
  assert.strictEqual(R.stepStatus(rearranged), 'Rearranging the sheet…');
  assert.strictEqual(R.stepDescription({...rearranged, label: 'each figure of Table 20 less the one before it'}),
    'Rearranged the sheet: each figure of Table 20 less the one before it.');
  const over = R.stepsFromViews([rearranged, {name: 'answer_filtered', op: 'filter', label: 'where Year > 2015', inputs: ['answer_rearranged']}], {sourceName: 'Table 20'});
  assert.deepStrictEqual(JSON.parse(JSON.stringify(over.map(step => [step.name, step.lineage]))), [['rearranged', 'Table 20'], ['filtered', 'rearranged']]);
  // two such tables are two tabs, numbered as the trail numbers them, never both "rearranged"
  assert.strictEqual(R.stepLabel({...rearranged, logical_name: 'rearranged_2', label: 'each column of Table 21 a line'}), 'rearranged 2');
  // A cross of one line onto each line is named by what it puts beside them, not as candidate pairs (2026-12-16);
  // a cross of two ranked branches still is.
  const beside = {op: 'cross', label: "beside Amount where Customer = 'Bob'"};
  assert.strictEqual(R.stepLabel(beside), 'compared');
  assert.strictEqual(R.stepDescription(beside), "Put Amount where Customer = 'Bob' beside each row.");
  assert.strictEqual(R.stepLabel({op: 'cross', label: 'candidate pairs'}), 'candidate pairs');
  assert.strictEqual(R.stepDescription({op: 'cross', label: 'candidate pairs'}), 'Built every candidate pair from the two ranked branches.');
  assert.strictEqual(R.stepDescription({op: 'anti_join', label: "whose Customer is on no line where City = 'Paris'"}),
    "Kept the rows whose Customer is on no line where City = 'Paris'.");
  assert.strictEqual(R.stepDescription({op: 'anti_join', label: 'not yet matched'}), 'Removed pairs already present in the evidence branch.');
  // One extreme is named as such; only a step computing both is "extremes".
  assert.deepStrictEqual(['SELECT MAX(cost) FROM a', 'SELECT MIN(cost) FROM a', 'SELECT MIN(cost), MAX(cost) FROM a']
    .map(sql => R.stepLabel({op: 'group_agg', sql: sql, label: 'total'})), ['highest', 'lowest', 'extremes']);
  // The own-data path's exact-decimal SQL names its function "decimal_avg(" (2026-12-15: an average read "total");
  // a column's name is no function.
  assert.deepStrictEqual(['avg', 'max', 'min', 'median', 'stdev', 'sum']
    .map(fn => R.stepLabel({op: 'group_agg', sql: `SELECT decimal_${fn}("_t0__c6_n") AS "value" FROM "query_calculated"`, label: 'total'})),
    ['average', 'highest', 'lowest', 'median', 'standard deviation', 'total']);
  // A percentile and a correlation are figures of two arguments, named as the engine names them (engine/deterministic/
  // service.py _STEP_WORDS), and neither adds anything up: each read "Added up the values to get the total."
  // without a sentence of its own (2026-12-23).
  const percentile = {op: 'group_agg', sql: `SELECT decimal_percentile("_t0__c3_n", '0.9') AS "value" FROM "t_filtered"`, label: 'total'};
  const correlation = {op: 'group_agg', sql: 'SELECT decimal_correl("_t0__c3_n", "_t0__c4_n") AS "value" FROM "t_filtered"', label: 'total'};
  assert.deepStrictEqual([percentile, correlation].map(R.stepLabel), ['percentile', 'correlation']);
  assert.deepStrictEqual([percentile, correlation, {op: 'group_agg', computes: 'percentile', label: 'percentile', sql: ''},
    {op: 'group_agg', computes: 'correlation', label: 'correlation', sql: ''}].map(R.stepDescription),
    ['Found the value at the stated percentile of the values.', 'Measured how closely the two columns rise and fall together (their correlation).',
      'Found the value at the stated percentile of the values.', 'Measured how closely the two columns rise and fall together (their correlation).']);
  assert.strictEqual(R.stepLabel({op: 'group_agg', sql: 'SELECT decimal_sum("percentile") AS "value" FROM a', label: 'total'}), 'total');
  assert.strictEqual(R.stepLabel({op: 'group_agg', sql: 'SELECT decimal_sum("max speed") AS "value" FROM a', label: 'total'}), 'total');
  assert.strictEqual(R.stepLabel({op: 'group_agg', sql: 'SELECT SUM("count") AS "value" FROM a', label: 'total'}), 'total');
  // The own-data path names what a grouping step computes from the figures its sheet shows: a breakdown also calls
  // MIN on each group's first line, which only orders the groups, and read "lowest" (2026-12-15).
  const breakdown = {op: 'group_agg', computes: 'total', label: 'total',
    sql: 'SELECT "_t0__c0_f" AS "key_0", decimal_sum("_t0__c1_n") AS "value", decimal_min("_t0___line") AS "rank_1" FROM "t_filtered" GROUP BY "_t0__c0_f"'};
  assert.strictEqual(R.stepLabel(breakdown), 'total');
  assert.strictEqual(R.stepDescription(breakdown), 'Added up the values to get the total.');
  assert.strictEqual(R.stepLabel({op: 'group_agg', computes: 'average', label: 'average', sql: 'SELECT decimal_avg("_t0__c1_n") AS "value", decimal_min("_t0___line") AS "rank_1" FROM a'}), 'average');
  const owners = {op: 'group_agg', computes: 'each Team once', label: 'each Team once', sql: 'SELECT "c3_o" AS "owner", MIN("_line") AS "first_line" FROM a'};
  assert.strictEqual(R.stepLabel(owners), 'each Team once');
  assert.strictEqual(R.stepDescription(owners), 'Kept each Team once.');
  assert.strictEqual(R.stepDescription({op: 'group_agg', computes: 'total and count', label: 'total and count', sql: ''}), 'Computed the total and count.');
  assert(/ECB reference rate/.test(R.stepDescription(fx)), R.stepDescription(fx));
  // The conversion says what it did, never what a later step does: the Result may average or rank the column.
  assert(!/summed|Result/.test(R.stepDescription(fx)), R.stepDescription(fx));
  // A projection is named for what it does, never by the engine's label, which carries the
  // decomposition leaf's id ("purch result", complex-promotions-xlsx, 2026-10-01).
  // The own-data trail looks up what the links reach and each line's exchange rate on two sheets (2026-12-15).
  assert.strictEqual(R.stepLabel({op: 'world_join', logical_name: 'lookup', label: 'look up city → country on city'}), 'reference lookup');
  assert.strictEqual(R.stepLabel({op: 'world_join', logical_name: 'rates', label: 'look up the exchange rate to USD on currency'}), 'exchange rates');
  const projection = {op: 'select', label: 'purch result'};
  assert.strictEqual(R.stepLabel(projection), 'selected columns');
  assert.strictEqual(R.stepDescription(projection), 'Kept the columns the answer needs.');
}
vm.runInContext(referenceSource, context, {filename: 'workbook-reference.js'});
vm.runInContext(conversationSource, context, {filename: 'workbook-conversations.js'});
vm.runInContext(workbookSource + checks, context, {filename: 'workbook.js'});

// A /reason/<id> link opened in a tab whose session holds another conversation. Each page is its own VM: run() reads
// the module-level sheets and question once, as the browser does. The session holds payment-commissions' conversation
// (its snapshot, transcript, question and sheets); `answer` is the server's reply to GET /api/conversation.
const PREVIOUS = 'c_' + 'a'.repeat(32), LINKED = 'c_' + 'b'.repeat(32);
async function linkedPage(answer, extra = {}, scenario = {}) {
  const storage = new Map(Object.entries(Object.assign({
    pr_conversation_id: PREVIOUS,
    pr_conv_state: JSON.stringify({v: 3, cid: PREVIOUS, turns: [{q: 'total commission', reply: '1,240'}],
      sheets: [{id: 'i', cls: 'input', name: 'payments', cols: ['amount'], rows: [['10']]}]}),
    pr_orch_history: JSON.stringify([{role: 'user', content: 'total commission'}, {role: 'assistant', content: '1,240'}]),
    question: 'total commission',
    tables: JSON.stringify([{name: 'payments', data: 'amount\n10'}]),
  }, extra)));
  const elements = new Map(), requests = [], reloads = [];
  const node = id => ({id, innerHTML: '', textContent: '', value: '', title: '', className: '',
    disabled: false, hidden: false, scrollTop: 0, scrollHeight: 0, scrollLeft: 0, scrollWidth: 0, clientWidth: 0, clientHeight: 0,
    style: {}, dataset: {}, classList: {add() {}, remove() {}, toggle() {}, contains: () => false},
    setAttribute() {}, getAttribute: () => null, removeAttribute() {}, addEventListener() {}, focus() {}, contains: () => false,
    querySelector: () => null, querySelectorAll: () => [], appendChild() {}, prepend() {},
    scrollIntoView() {}, getBoundingClientRect: () => ({top: 0, left: 0, width: 0, height: 0}), ...holdsParts(node)});
  const element = id => {
    if (!elements.has(id)) elements.set(id, node(id));
    return elements.get(id);
  };
  const page = {
    console, setTimeout, clearTimeout, TextEncoder, URL, URLSearchParams, esc: value => String(value),
    crypto: {randomUUID: () => 'job', subtle: require('crypto').webcrypto.subtle},
    location: {search: '', pathname: '/reason/' + LINKED, reload: () => reloads.push(page.location.pathname)},
    history: {replaceState() {}},
    document: {getElementById: element, querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
      body: element('body'), activeElement: null},
    sessionStorage: {getItem: key => storage.has(key) ? storage.get(key) : null, setItem: (key, value) => storage.set(key, String(value)),
      removeItem: key => storage.delete(key)},
    localStorage: {getItem: () => null, setItem() {}},
    SS: {TABLES: 'tables', Q: 'question', RUNNING: 'running', SOURCE_INFO: 'source_info', UPLOADED: 'uploaded', EDITS: 'edits', EDITS_OF: 'edits_of', OWNER: 'owner'},
    forgetInputEdits: async () => { storage.delete('edits_of'); },
    SHEET_HANDOFF: {waiting: () => false, get: async () => null, clear: async () => {},
      put: async (key, value, {current,fields}) => {
        if(!current())return false;
        storage.set(key,JSON.stringify(value));
        for(const [k,v] of Object.entries(fields))if(v==null)storage.delete(k);else storage.set(k,v);
        return true;
      }},
    API_BASE: '', embedded: () => false, parseCSV: () => ({cols: [], rows: [], lines: []}),
    confirm: () => true, addEventListener() {}, requestAnimationFrame: fn => fn(), ResizeObserver: class { observe() {} },
    fetch: async (url, init) => {
      requests.push({url, body: init && init.body ? String(init.body) : ''});
      if (String(url).startsWith('/api/conversation?id=')) return answer(url, page);
      return {ok: true, status: 200, json: async () => ({})};
    },
  };
  page.window = page;
  page.ensureToken = async () => 'token';
  // Don't keep Node alive for the 180-second browser watchdog used only by the Home control.
  page.setTimeout = (fn, delay, ...args) => setTimeout(fn, delay, ...args).unref();
  page.executionRequestFields = () => ({});
  page.executionQuery = () => '';
  if (scenario.path) page.location.pathname = scenario.path;
  page.location.search = scenario.search || '';
  const fallback = page.fetch;
  page.fetch = async (url, init) => {
    if (String(url).startsWith('/api/analyses?') || String(url).startsWith('/api/analysis?')) {
      requests.push({url, body: ''});
      return scenario.analysis(url, page);
    }
    return fallback(url, init);
  };
  vm.createContext(page);
  vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'public', 'lib', 'result-wire.js'), 'utf8'), page);
  vm.runInContext(turnRendererSource, page, {filename: 'turn-renderer.js'});
  vm.runInContext(referenceSource, page, {filename: 'workbook-reference.js'});
  vm.runInContext(conversationSource, page, {filename: 'workbook-conversations.js'});
  vm.runInContext(embeddedSource, page, {filename: 'embedded.js'});
  vm.runInContext(workbookSource, page, {filename: 'workbook.js'});
  const start = page.startRun;
  let launched;
  page.startRun = () => (launched = start());
  await page.run();
  if (launched) await launched;
  await new Promise(resolve=>setImmediate(resolve));
  const asked = async () => {                   // type a follow-up and send it as the composer does; return what went out
    const before = requests.length;
    element('chatq').value = 'how about Belgium?';
    page.sendChat();
    await new Promise(resolve => setTimeout(resolve, 20));
    return requests.slice(before);
  };
  return {storage, element, chat: () => shownIn(element('thread')), requests, reloads, asked, value: code => vm.runInContext(code, page)};
}
const json = (status, body) => async () => ({ok: status >= 200 && status < 300, status, json: async () => body});

// Follow the reload: the original direct-link test stopped as soon as the first page handed over.
async function recoveryChecks() {
  const aid='a_'+'1'.repeat(32), other='a_'+'2'.repeat(32);
  const good={analysis_id:aid,revision:1,slug:'total',stale:false};
  const source={conversation_id:LINKED,question:'Total orders',tables:[{name:'orders',data:'amount\n42'}],
    source_hash:'e'.repeat(64),state:null};
  const opened=await linkedPage(json(200,source));
  const held={pr_conv_state:null,pr_orch_history:null,...Object.fromEntries(opened.storage)};
  const cases=['no snapshot','empty catalog','bad server id','wrong revision','wrong inner id','route moved',
    'different session id','valid link','home asks once','missing source','catalog failed','stale result','stale catalog',
    'catalog moved','catalog multiple','mismatched snapshot','unanswered question waits','follow-up while it opens'];
  const broken=[];
  const opening=[];
  for(const name of cases){
    const analysis=async (url,page)=>{
      if(url.startsWith('/api/analyses?')){
        if(name==='catalog moved')page.location.pathname='/reason/'+PREVIOUS;
        if(name==='catalog failed')return json(503,{})();
        const analyses=name==='empty catalog'||name==='unanswered question waits'?[]:name==='stale catalog'?[{...good,stale:true}]:
          name==='catalog multiple'?[{...good,analysis_id:other},good]:[good];
        return json(200,{analyses})();
      }
      if(name==='route moved')page.location.pathname='/reason/'+PREVIOUS;
      if(name==='follow-up while it opens'){
        // the catalog named the saved workbook and the page is settled on its conversation, its turns not yet drawn:
        // a follow-up sent now would go out before the answers it follows (canFollowUp's recoveringAnalysis)
        opening.push(vm.runInContext('canFollowUp()',page));
        page.document.getElementById('chatq').value='how about Belgium?';
        page.sendChat();
      }
      if(name==='different session id')page.sessionStorage.setItem('pr_conversation_id',PREVIOUS);
      const desc={...good};
      if(name==='bad server id')desc.analysis_id=other;
      if(name==='wrong revision')desc.revision=2;
      if(name==='stale result')desc.stale=true;
      const inner={...desc};
      if(name==='wrong inner id')inner.analysis_id=other;
      return json(200,{analysis:desc,question:source.question,
        response:{analysis:inner,sql:'SELECT 42',result:{columns:['Total'],rows:[[42]]}},
        turn:{question:source.question,reply:'42 saved'}})();
    };
    const extra={...held};
    if(name==='mismatched snapshot')extra.pr_conv_state=JSON.stringify({cid:PREVIOUS,turns:[{q:'old',reply:'7'}]});
    if(name==='missing source')extra.tables='[]';
    const explicit=['bad server id','wrong revision','wrong inner id','valid link','route moved','different session id'].includes(name);
    const ctx=await linkedPage(json(200,source),extra,{analysis,path:name==='home asks once'?'/reason':undefined,
      search:explicit?'?analysis_id='+aid+'&revision=1':''});

    const posts=ctx.requests.filter(r=>r.body).map(r=>r.url);
    const revision=ctx.requests.find(r=>r.url.startsWith('/api/analysis?'));
    const drew=ctx.value('CONV')==='42 saved';
    const valid=['no snapshot','valid link','catalog multiple','mismatched snapshot','follow-up while it opens'].includes(name);
    const stale=['route moved','different session id','catalog moved'].includes(name);
    try{
      assert.deepStrictEqual(posts,name==='home asks once'?['/chat']:[]);
      assert.strictEqual(drew,valid);
      if(valid){
        assert.strictEqual(ctx.value('TURN_ANALYSIS.analysis_id'),aid);
        assert.strictEqual(ctx.value('TURN_ANALYSIS.revision'),1);
        assert(revision && revision.url.includes('conversation_id='+LINKED) && revision.url.includes('analysis_id='+aid));
        assert.strictEqual(ctx.value('ANALYSIS_ERROR || FAILMSG'),null);
      }else if(name!=='home asks once'){
        assert(!ctx.value('BOOK.some(sheet=>sheet.cls==="deriv")'));
        if(!stale)assert(ctx.value('ANALYSIS_ERROR || FAILMSG'));
      }
      if(name==='missing source'){
        assert.strictEqual(ctx.value('SHEETS.length'),0);
        assert.strictEqual(ctx.value('canFollowUp()'),false);
      }
      if(stale)assert.strictEqual(ctx.value('FAILMSG || ANALYSIS_ERROR'),null);
      // a conversation whose question was never answered: the question waits in the box, unsent, ready to send
      if(name==='unanswered question waits'){
        assert.strictEqual(ctx.element('chatq').value,source.question);
        assert.strictEqual(ctx.value('canFollowUp()'),true);
      }
      // nothing is sent while the saved workbook opens; once it is drawn the conversation takes a follow-up
      if(name==='follow-up while it opens'){
        assert.deepStrictEqual(opening,[false]);
        assert.strictEqual(ctx.value('canFollowUp()'),true);
      }
    }catch(error){broken.push({name,posts,drew,error:error.message});}
  }
  assert.deepStrictEqual(broken,[]);
  console.log('saved analysis and no-snapshot reopen: '+cases.length+' passed');
}

async function deepLinkChecks() {
  // Deleted (or not this account's): the server answers 404. The page says so and offers a new chat; it shows nothing
  // of the session's conversation, forgets it, and a follow-up typed there goes nowhere. The page kept the previous
  // conversation, and a gate pass's follow-ups went into it (production, 2026-12-14).
  const missing = await linkedPage(json(404, {error: 'conversation not found'}));
  const notFound = 'This chat was not found. It may have been deleted, or belong to another account.';
  assert.strictEqual(missing.value('FAILMSG'), notFound, 'a deleted conversation\'s link did not say it was not found');
  const rail = missing.chat();
  assert(rail.includes(notFound) && rail.includes('onclick="newConversation()"') && rail.includes('New chat'), rail);
  assert(!rail.includes('location.reload()'), 'a missing conversation offered a retry that cannot find it: ' + rail);
  assert(!rail.includes('total commission'), 'the previous conversation was shown under the link: ' + rail);
  assert(missing.element('sheetcard').innerHTML.includes(notFound), missing.element('sheetcard').innerHTML);
  for (const key of ['pr_conversation_id', 'pr_conv_state', 'pr_orch_history'])
    assert(!missing.storage.has(key), key + ' still names the previous conversation');
  assert.strictEqual(missing.element('chatsend').disabled, true, 'the composer stayed open on a missing conversation');
  assert.deepStrictEqual(await missing.asked(), [], 'a follow-up was sent from a missing conversation\'s page');
  assert.deepStrictEqual(missing.reloads, []);
  assert.strictEqual(missing.element('convlist')._convBound, true, 'the chats drawer could not open another chat');

  // Not reached (5xx, network): nothing says it was deleted. The page offers Try again, keeps the session as it was, and
  // still shows and asks nothing of the previous conversation, whose stale answer offers no recalculation here.
  const staleSource = {source_info: JSON.stringify({cid: PREVIOUS, kind: 'csv', stale: true})};
  for (const answer of [json(503, {error: 'unavailable'}), async () => { throw new TypeError('Failed to fetch'); }]) {
    const down = await linkedPage(answer, staleSource);
    const loadFailed = 'This conversation could not be loaded. Check your connection, then try again.';
    assert.strictEqual(down.value('FAILMSG'), loadFailed);
    const downRail = down.chat();
    assert(downRail.includes('onclick="location.reload()"') && !downRail.includes('newConversation()'), downRail);
    assert(!downRail.includes('total commission'), 'the previous conversation was shown under the link: ' + downRail);
    assert.strictEqual(down.storage.get('pr_conversation_id'), PREVIOUS, 'a transient failure was taken for a deletion');
    assert(down.storage.has('pr_conv_state') && down.storage.has('pr_orch_history'), 'a transient failure cleared the session');
    assert.strictEqual(down.element('chatsend').disabled, true);
    assert.strictEqual(down.element('syncstate').hidden, true, 'the previous conversation\'s recalculation was offered');
    assert.deepStrictEqual(await down.asked(), [], 'a follow-up went into the previous conversation');
  }

  // Answered, but not with the linked conversation: nothing is taken. The session keeps what it held, the page does
  // not reload (taken, it reloaded into a link that still named another conversation, without end), offers Retry and
  // asks nothing. Three ways (the fifth outside review): the server names another conversation; the answer for B lands
  // once the page has moved to C; a Retry after a failure is answered with another conversation.
  const OTHER = 'c_' + 'c'.repeat(32), THIRD = 'c_' + 'd'.repeat(32);
  const otherBody = {conversation_id: OTHER, question: 'total spend by vendor', tables: [{name: 'vendors', data: 'vendor\nAcme'}],
    source_hash: 'o'.repeat(64), state: {v: 3, cid: OTHER, turns: [{q: 'total spend by vendor', reply: '9'}], sheets: []}};
  const moved = async (url, page) => { page.location.pathname = '/reason/' + THIRD; return json(200, {...otherBody, conversation_id: LINKED})(); };
  const failed = await linkedPage(json(503, {error: 'unavailable'}));
  const ways = [['another conversation', json(200, otherBody), {}], ['an answer for B once the page names C', moved, {}],
    ['a Retry answered with another conversation', json(200, otherBody), Object.fromEntries(failed.storage)]];
  for (const [way, answer, extra] of ways) {
    const wrong = await linkedPage(answer, extra);
    assert.deepStrictEqual(wrong.reloads, [], way + ': the page reloaded into an answer that is not the link\'s');
    assert.strictEqual(wrong.storage.get('pr_conversation_id'), PREVIOUS, way + ': the session took another conversation');
    assert.strictEqual(wrong.storage.get('question'), 'total commission', way + ': another conversation\'s question was taken');
    assert.strictEqual(JSON.parse(wrong.storage.get('tables'))[0].name, 'payments', way + ': another conversation\'s sheets were taken');
    assert.strictEqual(JSON.parse(wrong.storage.get('pr_conv_state')).cid, PREVIOUS, way + ': another conversation\'s snapshot was taken');
    if(answer===moved){
      assert.strictEqual(wrong.value('FAILMSG'), null, 'the obsolete load painted over the new page');
      assert.deepStrictEqual(await wrong.asked(), [], way + ': a follow-up was sent');
      continue;
    }
    assert.strictEqual(wrong.value('FAILMSG'), 'This conversation could not be loaded. Check your connection, then try again.', way);
    assert(wrong.chat().includes('onclick="location.reload()"'), way + ': no Try again was offered');
    assert.strictEqual(wrong.element('chatsend').disabled, true, way + ': the composer stayed open');
    assert.deepStrictEqual(await wrong.asked(), [], way + ': a follow-up was sent');
  }

  // Found: the session takes the linked conversation and reloads into it. The previous conversation's transcript is
  // not carried into it (it was, whenever the linked conversation had no snapshot to replace it).
  const found = await linkedPage(json(200, {conversation_id: LINKED, question: 'total amount by customer',
    tables: [{name: 'orders', data: 'customer,amount\nAda,10'}], source_hash: 'h'.repeat(64), state: null}));
  assert.deepStrictEqual(found.reloads, ['/reason/' + LINKED]);
  assert.strictEqual(found.storage.get('pr_conversation_id'), LINKED);
  assert.strictEqual(found.storage.get('question'), 'total amount by customer');
  assert.strictEqual(JSON.parse(found.storage.get('tables'))[0].name, 'orders');
  assert(!found.storage.has('pr_conv_state') && !found.storage.has('pr_orch_history'),
    'the previous conversation\'s snapshot or transcript was kept for the linked one');
}

// Exercise the real queue with delayed acknowledgements and a page-hide copy that fails.
async function saveChecks(){
  const turn=()=>new Promise(r=>setImmediate(r));
  const cid='c_'+'1'.repeat(32), other='c_'+'2'.repeat(32);
  async function saveCase(scenario){
    const mem=new Map([['pr_conversation_id',cid]]);
    const sent=[],errors=[];
    const ctx={console,TextEncoder,URL,SS:{SOURCE_INFO:'source'},crypto:require('crypto').webcrypto,
      API_BASE:'',window:{addEventListener(){},ensureToken:async()=>'fake'},document:{addEventListener(){}},
      sessionStorage:{getItem:k=>mem.get(k)||null,setItem:(k,v)=>mem.set(k,v),removeItem:k=>mem.delete(k)},
      fetch:(path,opt)=>new Promise((resolve,reject)=>sent.push({path,body:JSON.parse(opt.body),keep:opt.keepalive,resolve,reject}))};
    vm.createContext(ctx);vm.runInContext(conversationSource,ctx);
    let live;
    ctx.convSnapshot=()=>live;
    ctx.conversationSaveError=msg=>{ if(msg)errors.push(msg); };       // '' says a save landed
    async function save(n){live={cid,v:3,turns:Array.from({length:n},(_,i)=>({q:'turn '+(i+1)}))};ctx.saveConvState();await turn()}
    const cached=()=>JSON.parse(mem.get('pr_conv_state')||'null');
    async function finish(n,ok=true){sent[n].resolve({ok,status:ok?200:500,json:async()=>({saved:cid,stale:false})});await turn()}
    await save(1); assert.equal(sent.length,1);
    if(scenario==='changed chat'){
      mem.set('pr_conversation_id',other);mem.set('pr_conv_state',JSON.stringify({cid:other,turns:[{q:'different'}]}));mem.set('source',JSON.stringify({cid:other,stale:true}));
      await finish(0);assert.equal(cached().cid,other);assert.deepStrictEqual(JSON.parse(mem.get('source')),{cid:other,stale:true});
    }else if(scenario==='oversized'){
      await save(2); // valid snapshot 2 waits behind snapshot 1
      live={cid,v:3,turns:[...live.turns,{q:'turn 3'}],sheets:[
        {cls:'master',dirty:true,rows:[['x'.repeat(2*1024*1024)]]}]};
      ctx.saveConvState();
      assert.equal(errors.length,1);
      assert.equal(cached().turns.length,3);
      await finish(0);
      assert.deepStrictEqual(sent.map(s=>s.body.state.turns.length),[1,2],
        'a too-large snapshot erased the most recent savable turn');
      await finish(1);
      ctx.flushConvState();
      assert.equal(sent.length,2,'already confirmed turn was sent again');
      assert.equal(cached().turns.length,3,'a smaller acknowledged snapshot replaced the local draft');
    }else if(scenario==='pending'){
      await save(2);assert.equal(cached().turns.length,2);
      await finish(0);assert.equal(cached().turns.length,2);await finish(1);assert.equal(cached().turns.length,2);
    }else if(scenario==='hidden'){
      await save(2);ctx.flushConvState();await turn();
      if(sent.length>1)await finish(1,false);
      await finish(0);await turn();
      assert.equal(cached().turns.length,2);assert.equal(sent.at(-1).body.state.turns.length,2);
      assert.ok(sent.length>=3||sent.length===2&&!sent[1].keep,'page hide discarded unconfirmed latest save');
    }else if(scenario==='refused older'){
      // a refusal of a save a newer one has replaced says nothing: the newer save is what the person's view waits on
      await save(2);
      await finish(0,false);
      assert.deepStrictEqual(errors,[],'a refusal of a replaced save was shown as the view not saved');
      await finish(1);
      assert.equal(cached().turns.length,2);
    }else if(scenario==='refused latest'){
      await finish(0,false);
      assert.equal(errors.length,1,'a refusal of the latest save was not shown');
    }else if(scenario==='failed older'){
      // a connection lost on a save a newer one has replaced says nothing either: the catch asks the same question
      // (the Accuracy review of U1a.2, finding 5: no test failed without it)
      await save(2);
      sent[0].reject(new TypeError('Failed to fetch'));await turn();
      assert.deepStrictEqual(errors,[],'a lost connection on a replaced save was shown as the view not saved');
      await finish(1);
      assert.equal(cached().turns.length,2);
    }else if(scenario==='failed latest'){
      sent[0].reject(new TypeError('Failed to fetch'));await turn();
      assert.equal(errors.length,1,'a lost connection on the latest save was not shown');
    }else if(scenario==='small'){
      await finish(0);assert.equal(cached().turns.length,1);assert.equal('sourceHash' in cached(),false);assert.deepStrictEqual(JSON.parse(mem.get('source')),{cid,stale:false});
    }
    assert(sent.every(entry=>entry.body.state.saveOrder.sequence===entry.body.state.turns.length));
  }
  for(const name of ['small','pending','changed chat','hidden','oversized','refused older','refused latest','failed older','failed latest'])await saveCase(name);
  console.log('workbook save order: passed');
}

done.then(() => console.log('workbook reference state: passed'))
  .then(saveChecks).then(deepLinkChecks).then(recoveryChecks).then(() => console.log('workbook deep link: passed'))
  .catch(error => { console.error(error.stack || error); process.exitCode = 1; });
