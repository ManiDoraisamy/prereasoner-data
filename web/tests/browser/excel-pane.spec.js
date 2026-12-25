const {test, expect} = require('@playwright/test');
const {conversation, orders, starters, views, analysis, check, openPane, answered} = require('./excel-pane-harness');

// The Excel task pane, driven as a person drives it. It shares its chat with the Google Sheets sidebar (lib/side-panel.js),
// whose tests cover that chat; these hold what the pane does its own way, and each defect of the 2026-12-24 review of it.
async function ask(page, text) {
  await page.locator('#question').fill(text);
  await page.locator('#question').press('Enter');
}
async function asked(pane, count = 1) {
  await expect.poll(() => pane.asked.length).toBe(count);
  return pane.asked[count - 1];
}
async function opened(page, pane) {
  await expect.poll(() => pane.of('/api/conversation/sync').length).toBe(1);
  await expect(page.locator('.loading .spin')).toHaveCount(0);
}
// The answers as they read, each without its mark.
async function answers(page, texts) {
  await expect.poll(() => page.locator('.turn-answer').evaluateAll(all => all.map(answer => {
    const words = answer.cloneNode(true);
    words.querySelector('.turn-check')?.remove();
    return words.textContent.trim();
  }))).toEqual(texts);
}
const trace = (page, id, value) => page.evaluate(([name, data]) => window.__rtdb.value(`runs/excel-user/${name}`, data), [id, value]);
const wrapped = value => ({__pr_wire__: 'array/v1', json: JSON.stringify(value)});   // a list on the trace (engine/trace.py rtdb_encode)
// The chat saved for this workbook, as the pane saves it.
const saved = turns => ({'/api/spreadsheet/conversation/restore': {body: {conversation_id: conversation, source_hash: '', turns: [],
  state: {client: 'prereasoner-excel-addon', version: 2, turns, history: []}}}});
const answeredTurn = (question, reply, more) => ({question, reply, asks: ['the sum of Revenue'], analysis: null, conversationId: conversation,
  check: check('very_likely_correct', 'This answer is very likely correct. I read this as “the sum of Revenue”.'),
  steps: [{index: 0, viewName: 'north_orders', name: 'filtered', description: 'Kept only the rows where Region is North.', kind: 'filter', lineage: 'Orders', ran: 'py'}], ...more});
const hidden = async (page, ids) => { for (const id of ids) await expect(page.locator(id), id).toBeHidden(); };

test('signed out, the pane shows the sign-in alone, and a finished sign-in opens the chat', async ({page}) => {
  // The question box, "Previous conversations" and "New chat" stood under the sign-in and did nothing (2026-12-24).
  const pane = await openPane(page, {signedIn: false});
  await expect(page.locator('#authPanel')).toBeVisible();
  await hidden(page, ['#topline', '#historyTop', '#history', '#suggestions', '#thread', '#composer']);
  expect(pane.requests).toEqual([]);
  await page.getByRole('button', {name: 'Continue with Microsoft'}).click();
  await expect(page.locator('#authStatus')).toContainText('A separate Microsoft sign-in window is open.');
  await expect(page.locator('#authStatus')).not.toHaveClass(/auth-failed/);
  const credential = {providerId: 'microsoft.com', signInMethod: 'microsoft.com', accessToken: 'a', pendingToken: 'p'};
  await page.evaluate(sent => window.__dialogs[0].send({kind: 'pr-auth-result', provider: 'microsoft', credential: sent}), credential);
  await expect(page.locator('#composer')).toBeVisible();
  await hidden(page, ['#authPanel', '#historyTop', '#history']);
  expect(await page.evaluate(() => [window.__signedInWith, window.__dialogs[0].closed])).toEqual([credential, true]);
  await expect(page.locator('.starter-question')).toHaveText(starters);
});

test('a sign-in that fails says why, and stays on the sign-in', async ({page}) => {
  await openPane(page, {signedIn: false, dialogError: 12011});
  await page.getByRole('button', {name: 'Continue with Microsoft'}).click();
  await expect(page.locator('#authStatus')).toHaveText('Your browser blocked the sign-in window. Allow pop-ups for Excel, then try again.');
  await expect(page.locator('#authStatus')).toHaveClass(/auth-failed/);
  await page.evaluate(() => { window.__options.dialogError = 0; window.__options.signInError = 'auth/invalid-credential'; });
  await page.getByRole('button', {name: 'Continue with Microsoft'}).click();
  await page.evaluate(() => window.__dialogs[0].send({kind: 'pr-auth-result', provider: 'microsoft',
    credential: {providerId: 'microsoft.com', signInMethod: 'microsoft.com', accessToken: 'a'}}));
  await expect(page.locator('#authStatus')).toContainText('Microsoft sign-in could not be completed.');
  await hidden(page, ['#composer']);
});

test('the pane opens with the reading status and the starters, and sends the workbook ahead of any question', async ({page}) => {
  const pane = await openPane(page, {workbook: {hold: true, sheets: [{name: 'Orders', rows: [['Sales, in thousands', '', '', ''], ['', '', '', ''], ...orders]},
    {name: 'Notes', rows: [['Note'], ['Checked']]}, {name: 'Private', hidden: true, rows: orders}, {name: 'Blank', rows: [['']]}]}});
  await expect(page.locator('.loading .statusline')).toContainText('Reading your workbook…');
  await hidden(page, ['#topline', '#authPanel', '#history']);
  expect(await page.evaluate(() => document.activeElement.id)).toBe('question');
  await page.evaluate(() => { window.__excel.hold = false; });
  await opened(page, pane);
  const [stored] = pane.of('/api/conversation/sync');
  expect(stored.tables.map(table => [table.name, table.source.kind])).toEqual([['Orders', 'excel'], ['Notes', 'excel']]);
  expect(stored.tables[0].data).toBe('Region,Product,Units,Revenue\nNorth,Lamp,40,1200\nSouth,Lamp,25,750\nNorth,Chair,12,960');
  expect(JSON.stringify(stored.tables[0].import.titles)).toContain('Sales, in thousands');
  expect(JSON.stringify(pane.requests)).not.toContain('Private');
  await expect(page.locator('.starter-question')).toHaveText(starters);
  const [saved] = pane.of('/api/spreadsheet/conversation/state');
  expect([saved.host, saved.conversation_id, saved.state.client, saved.state.version]).toEqual(['excel', conversation, 'prereasoner-excel-addon', 2]);
});

test('a question shows at once while the workbook is read again and sent, and its steps and answer arrive live', async ({page}) => {
  // Nothing showed until the workbook had been read and uploaded again: the question left the box and the pane stood still.
  const pane = await openPane(page);
  await opened(page, pane);
  await page.evaluate(() => { window.__excel.hold = true; window.__excel.sheets[0].rows[1][3] = 1300; });
  await ask(page, 'What is the revenue in the north?');
  await expect(page.locator('.turn.user')).toHaveText('What is the revenue in the north?');
  await expect(page.locator('#liveTurn .statusline')).toContainText('Reading the workbook…');
  await page.locator('#question').fill('and in the south?');          // the next question can be typed meanwhile
  await page.evaluate(() => { window.__excel.hold = false; });
  const request = await asked(pane);
  expect(pane.of('/api/conversation/sync').map(body => [body.id, body.tables[0].data.split('\n')[1]]))
    .toEqual([['', 'North,Lamp,40,1200'], [conversation, 'North,Lamp,40,1300']]);
  expect(request.body).toEqual({message: 'What is the revenue in the north?', history: [], conversation_id: conversation,
    source_hash: '1'.repeat(64), active_sheet: 'Orders', turnId: expect.stringMatching(/^[0-9a-f]{32}$/), turnKey: expect.stringMatching(/^[0-9a-f]{32}$/)});
  // The live trace, its lists wrapped as the engine wraps them.
  const calls = {0: {jobId: 'job-1', question: 'the sum of Revenue where Region is North'}};
  await trace(page, request.body.turnId, {status: 'running', calls});
  await expect(page.locator('#liveTurn .statusline')).toContainText('Reading as: “the sum of Revenue where Region is North”…');
  await trace(page, 'job-1', {status: 'running', views: {0: {...views[0], inputs: wrapped(views[0].inputs), column_provenance: wrapped([])}}});
  await expect(page.locator('#liveTurn .steplink')).toHaveCount(1);
  await trace(page, 'job-1', {status: 'done', check: check('very_likely_correct', 'This answer is very likely correct.'),
    views: {0: {...views[0], inputs: wrapped(views[0].inputs)}, 1: {...views[1], inputs: wrapped(views[1].inputs)}}});
  await trace(page, request.body.turnId, {status: 'running', calls, reply: 'Revenue in the North is **2,260**.'});
  await expect(page.locator('#liveTurn .turn-answer')).toContainText('Revenue in the North is 2,260.');
  await expect(page.locator('#liveTurn .turn-check')).toHaveCount(1);
  request.answer(answered('Revenue in the North is **2,260**.'));
  await expect(page.locator('#liveTurn')).toHaveCount(0);
  await answers(page, ['Revenue in the North is 2,260.']);
  await expect(page.locator('#question')).toHaveValue('and in the south?');
  expect(await page.evaluate(() => window.__rtdb.paths())).toEqual([]);  // no listener is left behind
  // The next question is read with what came before it.
  await page.locator('#question').press('Enter');
  expect((await asked(pane, 2)).body.history).toEqual([{role: 'user', content: 'What is the revenue in the north?'},
    {role: 'assistant', content: 'Revenue in the North is **2,260**.'}]);
});

test('the pages an answer links to sign in with the account the pane has', async ({page}) => {
  // They offered a Google sign-in, and then could not find the Microsoft account's chat (2026-12-24).
  const pane = await openPane(page, {replies: {'/chat': answered('- Product: Lamp\n- Product: Chair\n\nThe first 10 of 25 rows.')}});
  await opened(page, pane);
  await ask(page, 'List the products');
  await page.locator('.turn-reasoning summary').click();
  const url = `https://chat.prereasoner.com/reason/${conversation}?auth=microsoft&analysis_id=${analysis.analysis_id}&revision=3`;
  const links = await page.locator('.turn-pair a').evaluateAll(all => all.map(link => link.href));
  expect(links.length).toBeGreaterThanOrEqual(4);                        // two steps, the full analysis, every row
  expect(new Set(links)).toEqual(new Set([url]));
});

test('a question that cannot reach the service says so in words, and Try again asks it under the same key', async ({page}) => {
  // It read "Failed to fetch" (2026-12-24).
  let reached = false;
  const pane = await openPane(page, {replies: {'/chat': () => reached ? answered('Three.') : 'network'}});
  await opened(page, pane);
  await page.evaluate(() => { window.PrereasonerTurnRenderer.TRACE_START_MS = 20; });
  await ask(page, 'How many orders are there?');
  await expect(page.locator('.answer.error')).toHaveText('Prereasoner could not be reached. Check your connection, then try again.');
  reached = true;
  await page.getByRole('button', {name: 'Try again'}).click();
  await answers(page, ['Three.']);
  await expect(page.locator('.turn-pair')).toHaveCount(1);
  const [first, second] = pane.of('/chat');
  expect(second.turnKey).toBe(first.turnKey);
  expect(second.turnId).not.toBe(first.turnId);
});

test('every way a request can end leaves one turn, on its own trace, with its own answer or reason', async ({page}) => {
  // The chat service ends a refused request's trace with an error (orchestrator/server.py, its StoredSourceError branch for
  // a 409): one trace id and one listener shared by a turn's requests lost the second one's late answer to that error, and
  // left a rejection unhandled (the 2026-12-15 review). The class: every first status (409, the service's own 503, a
  // gateway's 504 and 429, a network failure) times every second outcome (after a 409 the second request's; otherwise what
  // the trace does after the failed request: its late answer, its error, or never beginning).
  test.setTimeout(60000);
  const failures = [];
  page.on('pageerror', error => failures.push(error.message));
  const outcomes = {
    200: {reply: {body: {reply: 'http success', conversation_id: conversation, traces: []}}, trace: 'http', shown: 'http success'},
    409: {reply: {status: 409, body: {error: 'the stored workbook was replaced'}}, trace: 'refused', shown: 'The workbook keeps changing. Ask again in a moment.'},
    503: {reply: {status: 503, body: {error: 'assistant processing is unavailable for this request'}}, trace: 'none', shown: 'Something went wrong. Please try again in a moment.'}
  };
  for (const [name, reply] of [['504', {status: 504, type: 'text/html', body: '<html>'}], ['429', {status: 429, type: 'text/html', body: '<html>'}], ['network', 'network']]) {
    const unreached = name === 'network' ? 'Prereasoner could not be reached. Check your connection, then try again.' : 'Something went wrong. Please try again in a moment.';
    outcomes[`${name} late`] = {reply, trace: 'late', shown: 'late success'};
    outcomes[`${name} error`] = {reply, trace: 'error', shown: 'Late failure.'};
    outcomes[`${name} none`] = {reply, trace: 'none', shown: unreached};
  }
  const steps = [];                                       // the outcomes of the next requests, in order
  let left = null;                                        // the last request, whose trace the turn has left
  const pane = await openPane(page, {replies: {'/chat': async body => {
    const {reply, trace: kind} = outcomes[steps.shift()];
    if (left) await trace(page, left, {status: 'done', reply: 'a retired attempt'});
    left = body.turnId;
    if (kind !== 'none') await trace(page, body.turnId, {status: 'running'});
    if (kind === 'refused') await trace(page, body.turnId, {status: 'error', error: 'the stored workbook was replaced'});
    if (kind === 'http') await trace(page, body.turnId, {status: 'done', reply: 'http success'});
    if (kind === 'late') setTimeout(() => trace(page, body.turnId, {status: 'done', reply: 'late success'}), 30);
    if (kind === 'error') setTimeout(() => trace(page, body.turnId, {status: 'error', error: 'late failure'}), 30);
    return reply;
  }}});
  await opened(page, pane);
  await page.evaluate(() => { window.PrereasonerTurnRenderer.TRACE_START_MS = 60; });
  const sequences = Object.keys(outcomes).filter(name => name !== '409').map(name => [name])
    .concat(Object.keys(outcomes).map(name => ['409', name]));
  expect(sequences).toHaveLength(23);
  for (const [index, sequence] of sequences.entries()) {
    const label = sequence.join(', then '), before = pane.of('/chat').length, synced = pane.of('/api/conversation/sync').length;
    steps.push(...sequence);
    await ask(page, `question ${index + 1}`);
    await expect(page.locator('#send'), label).toBeEnabled();
    const shown = await page.locator('.turn-pair').last().evaluate(turn => [turn.querySelector('.turn.user').innerText.trim(),
      (turn.querySelector('.turn-answer') || turn.querySelector('.answer.error')).textContent.trim()]);
    expect(shown, label).toEqual([`question ${index + 1}`, outcomes[sequence.at(-1)].shown]);
    const requests = pane.of('/chat').slice(before);
    expect(requests.length, `${label}: requests`).toBe(sequence.length);
    expect(new Set(requests.map(body => body.turnId)).size, `${label}: a trace each`).toBe(sequence.length);
    expect(new Set(requests.map(body => body.turnKey)).size, `${label}: one turn`).toBe(1);
    // A refused copy is replaced by the live workbook once, and the question asked of that one.
    expect(pane.of('/api/conversation/sync').length - synced, `${label}: uploads`).toBe(sequence.length - 1);
    if (sequence.length > 1) expect(requests[1].source_hash, label).not.toBe(requests[0].source_hash);
    expect(await page.evaluate(() => window.__rtdb.paths()), `${label}: listeners left`).toEqual([]);
  }
  await expect(page.locator('.turn-pair')).toHaveCount(23);
  expect(failures).toEqual([]);
});

test('an answer that comes by the live trace after the request failed shows its steps', async ({page}) => {
  // "(view.column_provenance || []).some is not a function" stood in the answer's place: the trace's lists come wrapped.
  const pane = await openPane(page);
  await opened(page, pane);
  await ask(page, 'What is the revenue in the north?');
  const request = await asked(pane), calls = {0: {jobId: 'job-9', question: 'the sum of Revenue'}};
  await trace(page, request.body.turnId, {status: 'running', calls});
  request.answer({status: 504, type: 'text/html', body: '<html>'});
  const lists = view => ({...view, inputs: wrapped(view.inputs), column_provenance: wrapped([{kind: 'input', source: 'upload'}])});
  const changed = lists({name: 'per_unit', op: 'convert', label: 'calculated', columns: wrapped(['Revenue']), inputs: ['north_orders']});
  await trace(page, 'job-9', {status: 'done', views: {0: lists(views[0]), 1: changed}, analysis, check: check('likely_correct', 'This answer is likely correct.')});
  await trace(page, request.body.turnId, {status: 'done', calls, reply: 'Revenue in the North is 2,160.', conversation_id: conversation});
  await expect(page.locator('#liveTurn')).toHaveCount(0);
  await answers(page, ['Revenue in the North is 2,160.']);
  await expect(page.locator('.turn-check')).toHaveClass(/check-likely_correct/);
  await page.locator('.turn-reasoning summary').click();
  await expect(page.locator('.steplink .stx')).toHaveText([/Kept only the rows where Region is North\./, /Calculated a new value for each row/]);
});

test('a question whose engine call failed is a failure with Try again, by its reply and by the live trace', async ({page}) => {
  // The server keeps such a turn as failed: the pane drew its words as the answer (2026-12-24).
  const words = "Prereasoner couldn't answer that right now. Please ask again in a moment.";
  const pane = await openPane(page);
  await opened(page, pane);
  await ask(page, 'How many orders are there?');
  (await asked(pane)).answer({body: {reply: words, conversation_id: conversation, history: [],
    traces: [{jobId: 'job-1', question: 'the number of orders', engine: {status: 'error', error: 'internal server error'}}]}});
  await expect(page.locator('.answer.error')).toHaveText(words);
  await expect(page.locator('.turn-answer')).toHaveCount(0);

  await page.getByRole('button', {name: 'Try again'}).click();
  const again = await asked(pane, 2), called = {0: {jobId: 'job-2', question: 'the number of orders'}};
  expect(again.body.turnKey).toBe(pane.asked[0].body.turnKey);
  await trace(page, again.body.turnId, {status: 'running', calls: called});
  again.answer({status: 504, type: 'text/html', body: '<html>'});
  await trace(page, 'job-2', {status: 'error', error: 'internal server error'});
  await trace(page, again.body.turnId, {status: 'done', calls: called, reply: words, conversation_id: conversation});
  await expect(page.locator('#liveTurn')).toHaveCount(0);
  await expect(page.locator('.answer.error')).toHaveText(words);
  await expect(page.locator('.turn-answer')).toHaveCount(0);
  await expect(page.locator('.turn-pair')).toHaveCount(1);
});

test('a question that shows life is waited for past four minutes, and one gone quiet offers to be asked again', async ({page}) => {
  // The pane gave up on every turn four minutes after it was asked, whatever its trace showed (2026-12-24).
  await page.clock.install();
  const pane = await openPane(page);
  await opened(page, pane);
  await ask(page, 'What is the revenue in the north?');
  const request = await asked(pane), called = {0: {jobId: 'job-1', question: 'the sum of Revenue'}};
  await trace(page, request.body.turnId, {status: 'running'});
  request.answer({status: 504, type: 'text/html', body: '<html>'});
  await page.clock.fastForward(200000);
  await trace(page, request.body.turnId, {status: 'running', calls: called});
  await page.clock.fastForward(200000);
  await expect(page.locator('#liveTurn')).toHaveCount(1);
  await trace(page, 'job-1', {status: 'done', views: {0: views[0]}, analysis});
  await trace(page, request.body.turnId, {status: 'done', calls: called, reply: 'Revenue in the North is 2,160.', conversation_id: conversation});
  await answers(page, ['Revenue in the North is 2,160.']);

  await ask(page, 'And in the south?');
  const quiet = await asked(pane, 2);
  await trace(page, quiet.body.turnId, {status: 'running'});
  quiet.answer({status: 504, type: 'text/html', body: '<html>'});
  await page.clock.fastForward(241000);
  await expect(page.locator('.answer.error')).toHaveText('The analysis is taking longer than expected. You can try again.');
  await expect(page.getByRole('button', {name: 'Try again'})).toBeVisible();
});

test('a question asked while a cell is being edited waits for the cell, and says so', async ({page}) => {
  // Excel refuses a read then, and its own error was the answer (2026-12-24).
  const pane = await openPane(page, {replies: {'/chat': answered('Three.')}});
  await opened(page, pane);
  await page.evaluate(() => { window.__excel.editing = true; });
  await ask(page, 'How many orders are there?');
  await expect(page.locator('#liveTurn .statusline')).toContainText('Finish editing the cell to go on…');
  expect(pane.of('/chat')).toEqual([]);
  await page.evaluate(() => { window.__excel.editing = false; });
  await answers(page, ['Three.']);
});

test('the time a cell was open is not the time the workbook takes to read', async ({page}) => {
  // A workbook slow to read is not read again before each question. Half a minute in a cell counted as reading, and every
  // later question was answered on the rows of that moment (2026-12-24).
  await page.clock.install();
  const pane = await openPane(page, {replies: {'/chat': answered('Three.')}});
  await opened(page, pane);
  await page.evaluate(() => { window.__excel.editing = true; });
  await ask(page, 'How many orders are there?');
  await expect(page.locator('#liveTurn .statusline')).toContainText('Finish editing the cell to go on…');
  await page.clock.fastForward(30000);
  await page.evaluate(() => { window.__excel.editing = false; });
  await answers(page, ['Three.']);
  await page.evaluate(() => { window.__excel.sheets[0].rows.push(['West', 'Sofa', 1, 900]); });
  await ask(page, 'And how many now?');
  await answers(page, ['Three.', 'Three.']);
  const uploads = pane.of('/api/conversation/sync');
  expect(uploads.map(body => body.tables[0].data.includes('Sofa'))).toEqual([false, true]);
});

test('once the cell is left, the status is that of the reading again', async ({page}) => {
  // It asked for the cell to be left for as long as a large workbook took to read.
  const pane = await openPane(page, {replies: {'/chat': answered('Three.')}});
  await opened(page, pane);
  await page.evaluate(() => { window.__excel.editing = true; });
  await ask(page, 'How many orders are there?');
  await expect(page.locator('#liveTurn .statusline')).toContainText('Finish editing the cell to go on…');
  await page.evaluate(() => { window.__excel.hold = true; window.__excel.editing = false; });
  await expect(page.locator('#liveTurn .statusline')).toContainText('Reading the workbook…');
  await page.evaluate(() => { window.__excel.hold = false; });
  await answers(page, ['Three.']);
});

test('a pane opened while a cell is being edited says what it waits for', async ({page}) => {
  const pane = await openPane(page, {workbook: {editing: true, sheets: [{name: 'Orders', rows: orders}]}});
  await expect(page.locator('.loading .statusline')).toContainText('Finish editing the cell to go on…');
  await page.evaluate(() => { window.__excel.editing = false; });
  await opened(page, pane);
  await expect(page.locator('.starter-question')).toHaveText(starters);
});

test('a workbook past the limits is read as far as one read goes, the tab in view first, and the pane names the rest', async ({page}) => {
  // One tab too many, or one too large, refused the whole workbook (2026-12-24).
  const tab = name => ({name, rows: [['Item', 'Amount'], [name, 1]]});
  const pane = await openPane(page, {workbook: {active: 'Tab 11', sheets: [
    ...Array.from({length: 8}, (_, index) => tab(`Tab ${index + 1}`)), {...tab('Tab 9'), columnCount: 1001}, {...tab('Tab 10'), rowCount: 600001}, tab('Tab 11')]}});
  await opened(page, pane);
  expect(pane.of('/api/conversation/sync')[0].tables.map(table => table.name)).toEqual([1, 2, 3, 4, 5, 6, 7, 11].map(n => `Tab ${n}`));
  await expect(page.locator('#thread .statusline')).toHaveText('Not read: “Tab 8” (one read holds 8 tabs), “Tab 9” (one read holds 8 tabs), ' +
    '“Tab 10” (one read holds 8 tabs). The other tabs are read.');
});

test('a tab too large on its own is named, and a workbook with nothing to read says what it needs', async ({page}) => {
  const tab = (name, more) => ({name, rows: [['Item', 'Amount'], [name, 1]], ...more});
  const pane = await openPane(page, {workbook: {sheets: [tab('Wide', {columnCount: 1001}), tab('Long', {rowCount: 600001}), tab('Orders')]}});
  await opened(page, pane);
  await expect(page.locator('#thread .statusline')).toHaveText('Not read: “Wide” (it has more than 1,000 columns), “Long” (it has more than 1,000,000 cells). The other tabs are read.');
  await page.evaluate(() => { window.__excel.sheets = [{name: 'Sheet1', rows: [['']]}]; });
  await ask(page, 'How many items are there?');
  await expect(page.locator('.answer.error')).toHaveText('This workbook needs a header row and at least one data row.');
});

test('previous conversations are a list of their own, and Ask a question opens the chat from it', async ({page}) => {
  // The question box and the starters stayed under the list, and what was asked there was answered out of sight; "Ask a
  // question" from the list left the pane blank; the dates were raw timestamps (2026-12-24).
  const chat = (n, question) => ({id: 'c_' + String(n).padStart(32, '0'), question, ts: '2026-12-23T10:15:00.123456+00:00'});
  let release = null;
  const pane = await openPane(page, {query: '?view=history', replies: {'/api/conversations': body => body.before === 'page-2'
    ? new Promise(resolve => { release = () => resolve({body: {conversations: [chat(3, 'An older one')]}}); })
    : {body: {conversations: [chat(1, 'What is the revenue in the north?'), chat(2, '')], next_cursor: 'page-2'}}}});
  await expect(page.locator('.history-question')).toHaveText(['What is the revenue in the north?', 'Untitled chat']);
  await hidden(page, ['#topline', '#suggestions', '#thread', '#composer', '#authPanel']);
  await expect(page.locator('.history-time').first()).toHaveText(/^Dec 23, \d+:15 [AP]M$/);
  expect(await page.locator('.history-item').first().getAttribute('href')).toBe(`https://chat.prereasoner.com/reason/${chat(1).id}?auth=microsoft`);
  expect(pane.requests.map(request => request.path)).toEqual(['/api/conversations']);   // the workbook is not read for a list
  const more = page.getByRole('button', {name: 'Load older conversations'});
  await more.click();
  await expect(more).toBeDisabled();                       // a double click listed them twice
  await expect.poll(() => Boolean(release)).toBe(true);
  release();
  await expect(page.locator('.history-question')).toHaveCount(3);
  await expect(more).toBeHidden();
  await page.getByRole('button', {name: 'Ask a question'}).click();
  await hidden(page, ['#historyTop', '#history']);
  await expect(page.locator('.starter-question')).toHaveText(starters);
  await opened(page, pane);
  expect(await page.evaluate(() => document.activeElement.id)).toBe('question');
});

test('a list that cannot be loaded offers to try again, and an empty one says what will stand there', async ({page}) => {
  let fails = true;
  await openPane(page, {query: '?view=history', replies: {'/api/conversations': () => fails ? {status: 502, type: 'text/html', body: '<html>'} : {body: {conversations: []}}}});
  await expect(page.locator('.answer.error')).toHaveText('Something went wrong. Please try again in a moment.');
  fails = false;
  await page.getByRole('button', {name: 'Try again'}).click();
  await expect(page.locator('#historyList')).toHaveText('Your previous conversations will appear here.');
});

test('the saved chat comes back as it was, with the turns the server kept meanwhile', async ({page}) => {
  const saved = {question: 'How many orders are there?', reply: 'Three.', key: 'k'.repeat(32), asks: [], steps: [], analysis: null, conversationId: conversation};
  const kept = (key, seq, question, reply, more) => ({key, seq, question, reply, status: 'answered', analysis: null, check: null, retry: null, ...more});
  const pane = await openPane(page, {replies: {'/api/spreadsheet/conversation/restore': {body: {conversation_id: conversation, source_hash: '7'.repeat(64),
    state: {client: 'prereasoner-excel-addon', version: 2, turns: [saved], history: [], syncedFingerprint: 'x', syncedSourceHash: '7'.repeat(64)},
    turns: [kept(saved.key, 1, saved.question, saved.reply), kept('m'.repeat(32), 2, 'And in the north?', 'Two.',
      {calls: [{jobId: 'j2', question: 'And in the north?', read_as: 'the number of rows on "Q3 Orders" where Region is "North"'}]})]}}}});
  await expect(page.locator('.turn.user')).toHaveText(['How many orders are there?', 'And in the north?']);
  await expect(page.locator('.turn-answer')).toHaveText(['Three.', 'Two.']);
  await expect(page.locator('.cotask')).toHaveText('read as \u201cthe number of rows on "Q3 Orders" where Region is "North"\u201d');
  await expect(page.locator('#topline')).toBeVisible();
  await expect(page.locator('#newConversation')).toHaveText('New chat');
  await opened(page, pane);
  await expect(page.locator('#syncStatus')).toHaveText('Synced just now');
  await hidden(page, ['#suggestions']);
  expect(Object.keys(pane.of('/api/spreadsheet/conversation/restore')[0]).sort()).toEqual(['host', 'spreadsheet_id']);   // no cells
});

test('the steps and the reason a person opened stay open when the reading ends and the next question runs', async ({page}) => {
  // Both snapped shut when the workbook had been read, up to minutes after the saved chat was on screen (2026-12-24).
  const pane = await openPane(page, {workbook: {hold: true, sheets: [{name: 'Orders', rows: orders}]},
    replies: saved([answeredTurn('What is the revenue in the north?', '2,160')])});
  await page.locator('.turn-reasoning summary').click();
  await page.locator('.turn-check summary').click();
  await page.evaluate(() => { window.__excel.hold = false; });
  await opened(page, pane);
  const open = async () => {
    await expect(page.locator('.turn-pair').first().locator('.steplink')).toBeVisible();
    await expect(page.locator('.turn-pair').first().locator('.checkreason')).toHaveText('I read this as “the sum of Revenue”.');
    await expect(page.locator('.turn-pair').first().locator('.checkreason')).toBeVisible();
  };
  await open();
  await ask(page, 'And in the south?');
  (await asked(pane)).answer(answered('750'));
  await answers(page, ['2,160', '750']);
  await open();
});

test('the chat keeps its place for a reader who scrolled up, and what is opened comes into view', async ({page}) => {
  await page.setViewportSize({width: 334, height: 420});
  const turns = Array.from({length: 6}, (_, index) => answeredTurn(`Question ${index + 1}`, `Answer ${index + 1}`));
  const pane = await openPane(page, {replies: saved(turns)});
  await opened(page, pane);
  const last = page.locator('.turn-pair').last(), first = page.locator('.turn-pair').first();
  await expect(last).toBeInViewport({ratio: 1});            // a saved chat opens at its end
  // The reason opened under the foot of the chat: the mark of the last answer seemed to do nothing (2026-12-24).
  await last.locator('.turn-check summary').click();
  await expect(last.locator('.checkreason')).toBeInViewport({ratio: 1});
  // A question goes to the end; a step of it takes nobody down who has gone back up to read.
  await page.locator('#scroll').evaluate(scroll => { scroll.scrollTop = 0; });
  await ask(page, 'And in the south?');
  const request = await asked(pane);
  await expect(page.locator('#liveTurn')).toBeInViewport({ratio: 1});
  await page.locator('#scroll').evaluate(scroll => { scroll.scrollTop = 0; });
  await trace(page, request.body.turnId, {status: 'running', calls: {0: {jobId: 'job-1', question: 'the sum of Revenue'}}});
  await expect(page.locator('#liveTurn .statusline')).toContainText('Reading as');
  await expect(first).toBeInViewport({ratio: 1});
  request.answer(answered('750'));
  await expect(page.locator('#liveTurn')).toHaveCount(0);
  await expect(first).toBeInViewport({ratio: 1});
});

test('a chat deleted elsewhere starts anew, with the workbook as it is now', async ({page}) => {
  // The upload of a changed workbook stood outside the recovery, so every question failed from then on (2026-12-24).
  const fresh = 'c_' + 'f'.repeat(32), missing = {status: 404, body: {error: 'conversation not found', code: 'conversation_not_found'}};
  const pane = await openPane(page, {replies: {
    '/api/spreadsheet/conversation/restore': {body: {conversation_id: conversation, source_hash: '7'.repeat(64), turns: [],
      state: {client: 'prereasoner-excel-addon', version: 2, turns: [], history: [], syncedFingerprint: 'x', syncedSourceHash: '7'.repeat(64)}}},
    '/api/conversation/sync': body => body.id === conversation ? missing : {body: {conversation_id: fresh, source_hash: '8'.repeat(64)}},
    '/chat': body => body.conversation_id === fresh ? answered('Three.') : missing}});
  await ask(page, 'How many orders are there?');
  await answers(page, ['Three.']);
  expect(pane.of('/chat').map(body => [body.conversation_id, body.source_hash])).toEqual([[fresh, '8'.repeat(64)]]);
});

test('New chat pressed while the workbook is still being sent stays a new chat', async ({page}) => {
  // The upload that opened the pane finished after it and put the old chat back (2026-12-24).
  let release = null;
  const pane = await openPane(page, {replies: {
    '/api/spreadsheet/conversation/restore': {body: {conversation_id: conversation, source_hash: '', state: {client: 'prereasoner-excel-addon', version: 2,
      turns: [{question: 'How many orders are there?', reply: 'Three.', asks: [], steps: [], analysis: null}], history: []}, turns: []}},
    '/api/conversation/sync': body => body.id ? new Promise(resolve => { release = () => resolve({body: {conversation_id: body.id, source_hash: '7'.repeat(64)}}); })
      : {body: {conversation_id: 'c_' + 'e'.repeat(32), source_hash: '8'.repeat(64)}},
    '/chat': answered('Three.')}});
  await answers(page, ['Three.']);
  await expect.poll(() => Boolean(release)).toBe(true);
  await page.locator('#newConversation').click();
  release();
  await expect(page.locator('.turn-pair')).toHaveCount(0);
  await expect(page.locator('.starter-question')).toHaveText(starters);
  await expect.poll(() => pane.of('/api/conversation/sync').length).toBe(2);
  expect(pane.of('/api/conversation/sync')[1].id).toBe('');
  await ask(page, 'How many orders are there?');
  expect((await expect.poll(() => pane.of('/chat').length).toBe(1), pane.of('/chat')[0].conversation_id)).toBe('c_' + 'e'.repeat(32));
});

for (const colorScheme of ['light', 'dark']) {
  test(`every word can be read in ${colorScheme}`, async ({browser}) => {
    // In dark, what a person typed was pale on white (1.2:1), and so were a failure's reason and a hovered chat (2026-12-24).
    const context = await browser.newContext({colorScheme, viewport: {width: 334, height: 690}});
    const page = await context.newPage();
    const pane = await openPane(page, {replies: {...saved([
      answeredTurn('What is the revenue in the north?', 'Revenue in the North is **2,160**.'),
      answeredTurn('Which product is slowest?', 'Chair', {check: check('likely_wrong', 'This answer is likely wrong.', 'warned')}),
      {question: 'And in the west?', error: 'That took too long. Please try again.'}]),
      '/api/conversations': {body: {conversations: [{id: conversation, question: 'What is the revenue in the north?', ts: '2026-12-23T10:15:00+00:00'}]}}}});
    await opened(page, pane);
    await page.locator('.turn-reasoning summary').first().click();
    for (const mark of await page.locator('.turn-check > summary').all()) await mark.click();
    await page.locator('#question').fill('typed text');
    const faint = () => page.evaluate(() => {
      const canvas = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
      const rgba = color => { canvas.clearRect(0, 0, 1, 1); canvas.fillStyle = color; canvas.fillRect(0, 0, 1, 1); return [...canvas.getImageData(0, 0, 1, 1).data]; };
      const light = ([r, g, b]) => [r, g, b].map(v => v / 255).map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
        .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
      const ground = element => {
        for (let at = element; at; at = at.parentElement) {
          const color = rgba(getComputedStyle(at).backgroundColor);
          if (color[3] > 250) return color;
        }
        return [255, 255, 255];
      };
      const all = [...document.querySelectorAll('body *')].filter(element => element.checkVisibility() && !element.closest('svg,.sr-only') &&
        (element.tagName === 'TEXTAREA' || [...element.childNodes].some(node => node.nodeType === 3 && node.data.trim())));
      return {seen: all.length, faint: all.flatMap(element => {
        const [a, b] = [light(rgba(getComputedStyle(element).color)), light(ground(element))].sort((x, y) => y - x), ratio = (a + 0.05) / (b + 0.05);
        return ratio < 4.5 && !element.matches(':disabled') ? [`${element.className || element.tagName} "${(element.textContent || element.value).slice(0, 30)}" ${ratio.toFixed(2)}`] : [];
      })};
    });
    const chat = await faint();
    expect(chat.seen).toBeGreaterThan(15);
    expect(chat.faint).toEqual([]);
    await page.goto(page.url() + '?view=history');
    await page.locator('.history-item').first().hover();
    expect((await faint()).faint).toEqual([]);
    await page.evaluate(() => window.__auth.signIn(''));
    await expect(page.locator('#authPanel')).toBeVisible();
    expect((await faint()).faint).toEqual([]);
    await context.close();
  });
}
