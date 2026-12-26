// The parts of the add-ons' shared panel (web/public/lib/side-panel.js) and of the shared chat (turn-renderer.js) that need
// no page: links, the list of earlier chats, the words of a failure, the key that sends, and an answer's lists.
const assert = require('node:assert/strict');
globalThis.window = globalThis;
require('../public/lib/turn-renderer.js');
require('../public/lib/side-panel.js');
const {failureText, sendsQuestion, shortTime, renderMarkdown} = globalThis.PrereasonerTurnRenderer;
const {turnUrl, historyHtml} = globalThis.PrereasonerSidePanel;

// A turn's page: its chat, at the analysis the turn opens, for the account the panel names.
const base = 'https://chat.prereasoner.com/reason/', chat = 'c_0123456789abcdef0123456789abcdef';
const analysis = {analysis_id: 'a_' + '1'.repeat(32), revision: 3};
assert.equal(turnUrl(base, {conversationId: chat, analysis}), `${base}${chat}?analysis_id=${analysis.analysis_id}&revision=3`);
assert.equal(turnUrl(base, {conversationId: chat, analysis}, {auth: 'microsoft'}),
  `${base}${chat}?auth=microsoft&analysis_id=${analysis.analysis_id}&revision=3`);
assert.equal(turnUrl(base, {conversationId: chat}), base + chat);
assert.equal(turnUrl(base, {}), '');

// The list of earlier chats, in the Sheets window and the Excel pane.
{
  const html = historyHtml([{id: chat, question: '<b>Total</b>?', ts: '2026-12-23T10:15:00.123456+00:00'},
    {id: 'c_' + '2'.repeat(32), question: '', ts: ''}, {id: '"><script>', question: 'no chat'}], id => base + id);
  assert.equal((html.match(/class="history-item"/g) || []).length, 2);
  assert(html.includes(`href="${base}${chat}"`) && html.includes('&lt;b&gt;Total&lt;/b&gt;?') && html.includes('Untitled chat'), html);
  assert(!html.includes('2026-12-23T10:15'), 'no raw timestamp (2026-12-24)');
  assert.match(historyHtml([], id => id), /Your previous conversations will appear here\./);
  assert.match(historyHtml(undefined, id => id), /Your previous conversations will appear here\./);
}
assert.match(shortTime('2026-12-23T10:15:00.123456+00:00'), /^(?!.*2026).*2[234]/);   // the day, in the reader's own words
assert.deepEqual([shortTime(''), shortTime(null), shortTime('soon')], ['', '', '']);

// A failure in words a person can act on. The Sheets sidebar answered a question with "Failed to fetch" (2026-12-24).
{
  const reach = 'Prereasoner could not be reached. Check your connection, then try again.';
  const wrong = 'Something went wrong. Please try again in a moment.', slow = 'That took too long. Please try again.';
  const busy = 'Prereasoner is busy right now. Please try again shortly.';
  for (const [raw, said] of [
    [new TypeError('Failed to fetch'), reach], ['Load failed', reach], ['NetworkError when attempting to fetch resource.', reach],
    ['sign in required', 'Your sign-in has expired. Reload Prereasoner, then try again.'],
    ['chat request budget exceeded', 'Too many requests at once. Please try again in a minute.'],
    ['Prereasoner: chat request budget exceeded.', 'Too many requests at once. Please try again in a minute.'],
    ['Prereasoner is busy; try again shortly', busy], ['Exception: Prereasoner: Prereasoner is busy; try again shortly.', busy],
    ['chat request timed out', slow], ['Exception: Exceeded maximum execution time', slow],
    ['message is too long', 'That question is too long. Shorten it, then ask again.'],
    ['Request failed (504).', wrong], ['internal server error', wrong], ['Prereasoner: internal server error.', wrong], ['', wrong], [null, wrong],
    ['Exception: This spreadsheet needs a header row.', 'This spreadsheet needs a header row.'],
    ['the stored workbook was replaced', 'The stored workbook was replaced.'],
    // a person's own words about a service, or a sentence that only holds one of these words, stays as it is
    ['Prereasoner could not be reached. Try again in a moment.', 'Prereasoner could not be reached. Try again in a moment.'],
    ['The sheet "Timed" is empty.', 'The sheet "Timed" is empty.'],
    ['Firebase: Error (auth/network-request-failed).', 'Prereasoner could not be reached. Check your connection, then try again.'],
    ['Firebase: Error (auth/user-token-expired).', 'Your sign-in has expired. Reload Prereasoner, then try again.'],
    // a tab's name is no reason: "Busy season", left out for its size, was told as "Prereasoner is busy right now"
    ...['Busy season', 'The model is busy', 'Request budget exceeded', 'Timed out'].map(name =>
      ['“' + name + '” has more than 1,000 columns.', '“' + name + '” has more than 1,000 columns.']),
  ]) assert.equal(failureText(raw), said, String(raw));
}

// Enter sends; with a modifier, or while a word is being composed (Japanese, Chinese, Korean), it does not.
{
  const key = more => ({key: 'Enter', shiftKey: false, altKey: false, ctrlKey: false, metaKey: false, isComposing: false, keyCode: 13, ...more});
  assert.equal(sendsQuestion(key()), true);
  for (const more of [{key: 'a'}, {shiftKey: true}, {altKey: true}, {ctrlKey: true}, {metaKey: true}, {isComposing: true}, {keyCode: 229}]) {
    assert.equal(sendsQuestion(key(more)), false, JSON.stringify(more));
  }
}

// An answer's rows ("- label: value; label: value", engine/answer_presentation.py) are a table where every line names the
// same labels, and a list where they differ: no value is dropped or moved under another's label.
{
  const table = renderMarkdown('- Product: Lamp; Units: 65\n- Product: Chair; Units: 12');
  assert(table.includes('<table') && table.includes('Lamp') && table.includes('Units'), table);
  const list = renderMarkdown('- Product: Lamp; Units: 65\n- Product: Chair; Revenue: 960');
  assert(!list.includes('<table') && list.includes('Product: Chair; Revenue: 960'), list);
}

// A Retry on a reopened chat, over a stub page and a stub host. The panel does not know the copy its chat stores (the sheet
// was changed, or stored by another panel, since) until the sheet is read and sent again; a Retry pressed in that time sent
// no copy's name and ended "The retry did not finish.", and so did one whose copy another panel replaced (2026-12-25).
(async () => {
  const {holdsParts} = require('./thread_stand_in.js');
  const elements = {}, element = () => { const listeners = {}, span = {textContent: ''};
    return Object.assign(holdsParts(element), {listeners, dataset: {}, hidden: false, disabled: false, value: '', title: '', innerHTML: '',
      classList: {add() {}, remove() {}, toggle() {}}, setAttribute() {}, removeAttribute() {}, append() {}, focus() {},
      addEventListener(type, handler) { listeners[type] = handler; }, querySelector: () => span}); };
  globalThis.document = {getElementById: id => elements[id] || (elements[id] = element()), querySelectorAll: () => [],
    hasFocus: () => false, createElement: element};
  globalThis.setInterval = () => 0;
  console.info = () => {};
  require('../public/lib/sidebar-suggestions.js');
  const wait = ms => new Promise(done => setTimeout(done, ms)), stored = 'a'.repeat(64), newer = 'c'.repeat(64);
  const turn = {question: 'total amount?', reply: 'Total: 7', key: 'k'.repeat(16), check: {level: 'likely_wrong', state: 'warned', reason: 'two columns fit'}};
  async function retried(knows, replaced) {
    for (const id of Object.keys(elements)) delete elements[id];
    const sent = [], uploads = [];
    const host = {client: 'google-sheets-addon', noun: 'sheet', file: 'spreadsheet', url: () => '', errorText: error => String(error && error.message || error),
      suggest: async () => ({}), headers: async () => ({sheets: [{name: 'Orders', columns: ['Product', 'Amount']}], active_sheet: 'Orders', scope: ['Orders']}),
      read: async () => { await wait(10); return {}; },
      tables: async () => ({tables: [{name: 'Orders', data: 'Product,Amount\nLamp,5', import: null}], leftOut: [], active: 'Orders'}),
      restore: async () => ({conversationId: chat, sourceHash: stored, turns: [],
        state: {client: 'google-sheets-addon', version: 2, turns: [{...turn}], history: [], syncedSourceHash: knows ? stored : newer, syncedFingerprint: 'old', readMs: knows ? 1e6 : 0}}),
      upload: async id => { uploads.push(id); await wait(60); return {conversationId: chat, sourceHash: uploads.length > 1 || !knows ? newer : stored}; },
      send: async request => { sent.push(request.sourceHash); assert(request.retry && request.conversationId === chat && request.turnKey === turn.key);
        if (!/^[0-9a-f]{64}$/.test(request.sourceHash || '')) throw new Error('Send the sheet to Prereasoner before asking.');   // Code.js askPrereasoner
        if (replaced && sent.length === 1) return {sourceChanged: true};                                                       // the service's 409
        return {reply: 'Total: 5', conversationId: chat, history: [], traces: [{question: request.question, check: {level: 'likely_correct', state: 'retried'}}]}; },
      save: async () => {}, clear: async () => {}};
    const panel = globalThis.PrereasonerSidePanel.create(host);
    panel.setBusy(false); panel.open();
    for (let tries = 0; !panel.state.turns.length && tries < 100; tries++) await wait(2);
    elements.thread.listeners.click({target: {closest: () => ({dataset: {retry: '0'}})}});
    for (let tries = 0; (panel.state.turns[0].retrying || !sent.length) && tries < 200; tries++) await wait(5);
    return {reply: panel.state.turns[0].reply, note: panel.state.turns[0].check.note, sent};
  }
  assert.deepEqual(await retried(false, false), {reply: 'Total: 5', note: undefined, sent: [newer]}, 'it waits for the sheet, as a question does');
  const again = await retried(true, true);
  assert.deepEqual([again.reply, again.note, again.sent.length], ['Total: 5', undefined, 2], 'the sheet is stored again, then asked once more');
  console.log('add-on panel and shared chat: passed');
  process.exit(0);
})().catch(error => { console.error(error); process.exit(1); });
