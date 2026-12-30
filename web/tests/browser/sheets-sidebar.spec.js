// The Google Sheets add-on's sidebar (sheets-addon/Sidebar.html) and its "Previous conversations" window, run as Sheets
// runs them (sheets-sidebar-harness.js).
const {test, expect} = require('@playwright/test');
const {SIDEBAR_URL, conversation, orders, views, openSidebar, openPrevious, answer} = require('./sheets-sidebar-harness.js');

const calls = (page, name) => page.evaluate(n => window.__calls.filter(call => call.name === n), name);
async function ask(page, question) {
  await page.evaluate(() => { window.__server.pendingAsk = null; });
  await page.locator('#question').fill(question);
  await page.locator('#question').press('Enter');
}
// The request the script was given for the question; -> what it holds.
async function asked(page) {
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  return page.evaluate(() => window.__server.pendingAsk.arg);
}

test('hosted shell loads three shared schema-only questions while the composer stays editable', async ({page}) => {
  await openSidebar(page, orders, {}, {delays: {getSidebarContext: 1000}});
  await expect(page.locator('#question')).toBeEditable();
  await page.locator('#question').fill('my draft');
  await expect(page.locator('#suggestions .starter-question')).toHaveCount(3);
  await expect(page.locator('#suggestions')).toHaveText(
    ['How many rows are in "Orders"?', 'Count rows in "Orders" by "country".', 'What is the total "amount" in "Orders"?'].join(''));
  await expect(page.locator('#suggestions .starter-question').first()).toHaveCSS('white-space','normal');
  await expect(page.locator('#sheetScope')).toHaveCount(0);
  const [request] = await calls(page, 'getPrereasonerSuggestions');
  expect(request.arg).toEqual({sheets:[{name:'Orders',columns:['country','amount']}],active_sheet:'Orders',scope:['Orders']});
  expect(JSON.stringify(request.arg)).not.toContain('840');
  // A click asks the starter at once and leaves the draft in the composer; it only filled the composer, and
  // the user had to press send too (2026-10-08).
  await page.locator('#suggestions .starter-question').first().click();
  await expect.poll(()=>page.evaluate(()=>window.__server.pendingAsk && window.__server.pendingAsk.arg.question))
    .toBe('How many rows are in "Orders"?');
  await expect(page.locator('.turn.user')).toHaveText('How many rows are in "Orders"?');
  await expect(page.locator('#question')).toHaveValue('my draft');
  await expect(page.locator('#suggestions')).toBeHidden();
});

test('suggestion failure never blocks reading, typing or sending a question, and shows nothing', async ({page}) => {
  await openSidebar(page, orders, {getPrereasonerSuggestions:'Gemini unavailable'});
  await expect(page.locator('#newConversation')).toBeEnabled();
  await expect.poll(async () => (await calls(page, 'getPrereasonerSuggestions')).length).toBeGreaterThan(0);
  await expect(page.locator('#suggestions')).toBeHidden();
  await expect(page.locator('#thread')).toHaveText('');
  await expect(page.locator('#topline')).toBeHidden();
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(()=>page.evaluate(()=>Boolean(window.__server.pendingAsk))).toBe(true);
});

test('long suggested questions wrap into full-height cards without overlapping', async ({page}) => {
  await openSidebar(page, orders);
  await page.locator('#scroll').evaluate(element => { element.style.width = '220px'; });
  const buttons = page.locator('#suggestions .starter-question');
  await expect(buttons).toHaveCount(3);
  // Apps Script's add-on stylesheet gives buttons a compact fixed height. The shared component
  // must override that host default for multi-line generated prompts.
  await page.addStyleTag({content: 'button { height: 28px; max-height: 28px; }'});
  await buttons.first().evaluate(element => {
    element.textContent = 'What is the total amount across every customer and currency in this sheet, grouped by tier?';
  });
  const first = await buttons.first().evaluate(element => {
    const rect = element.getBoundingClientRect();
    return {height: rect.height, bottom: rect.bottom, scrollHeight: element.scrollHeight};
  });
  const second = await buttons.nth(1).evaluate(element => {
    const rect = element.getBoundingClientRect();
    return {top: rect.top};
  });
  expect(first.height).toBeGreaterThan(44);
  expect(first.height).toBeGreaterThanOrEqual(first.scrollHeight - 1);
  expect(second.top).toBeGreaterThanOrEqual(first.bottom);
});

test('suggested questions stay aligned under a host stylesheet that spaces adjacent buttons', async ({page}) => {
  // Google's add-on stylesheet sets `button + button { margin-left: 12px }`, which pushed every
  // card after the first to the right (2026-10-04).
  await openSidebar(page, orders);
  await page.addStyleTag({content: 'button + button { margin-left: 12px; }'});
  const buttons = page.locator('#suggestions .starter-question');
  await expect(buttons).toHaveCount(3);
  const lefts = await buttons.evaluateAll(elements => elements.map(element => element.getBoundingClientRect().left));
  expect(new Set(lefts).size).toBe(1);
});

test('suggestions receive every sheet name and column plus the active sheet without a scope picker', async ({page}) => {
  const schema={sheets:[{name:'Orders',columns:['country','amount']},{name:'Archive',columns:['id']}],
    active_sheet:'Orders',scope:['Orders','Archive']};
  const grids=[{name:'Orders',rows:orders},{name:'Archive',rows:[['id'],[1]]}];
  await openSidebar(page,orders,{}, {schema,grids});
  await expect(page.locator('#newConversation')).toBeEnabled();
  await expect(page.locator('#suggestions .starter-question')).toHaveCount(3);
  await expect(page.locator('#sheetScope')).toHaveCount(0);
  const [request] = await calls(page, 'getPrereasonerSuggestions');
  expect(request.arg).toEqual(schema);
});

test('the Sheets sidebar renders the web rail, with live steps from the realtime trace', async ({page}) => {
  await openSidebar(page, orders);
  // Empty: the composer and three starter questions, nothing else.
  await expect(page.locator('#newConversation')).toBeEnabled();
  await expect(page.locator('#suggestions .starter-question')).toHaveCount(3);
  await expect(page.locator('#thread')).toHaveText('');
  await expect(page.locator('#topline')).toBeHidden();
  await expect(page.locator('#syncStatus')).toBeHidden();
  for (const removed of ['.data-notice', '#note', '.starter-title', '.empty', '.loading'])
    await expect(page.locator(removed)).toHaveCount(0);
  expect(await page.evaluate(() => window.__signedInWith)).toBe('google-token');
  // Restoring the sheet's chat sends no cells: the sidebar compares fingerprints (upload once).
  const [restore] = await calls(page, 'restorePrereasonerSheetConversation');
  expect(restore.arg).toBeNull();

  await page.locator('#question').fill('What are total sales in France?');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await expect(page.locator('#suggestions')).toBeHidden();   // starters belong to an empty chat
  const ask = await page.evaluate(() => window.__server.pendingAsk.arg);
  expect(ask.question).toBe('What are total sales in France?');
  // Upload once: the cells travel with the sync that starts the conversation; the question names them.
  const [sync] = await calls(page, 'syncPrereasonerConversation');
  expect(sync.arg.tables).toEqual([{name: 'Orders', data: 'country,amount\nFrance,840\nFrance,400\nGermany,620',
    import: expect.objectContaining({sourceSheet: 'Orders', headerRow: 1, dataRows: 3}),
    source: {kind: 'google-sheets-addon', warnings: [], scope: {mode:'all', included:['Orders'], available:['Orders']}}}]);
  expect(sync.arg.conversationId).toBeNull();               // the upload starts the conversation
  expect(ask.tables).toBeUndefined();
  expect(ask.sourceHash).toBe('a'.repeat(64));
  expect(ask.conversationId).toBe('c_0123456789abcdef0123456789abcdef');
  const turn = 'runs/sheet-user/' + ask.turnId;
  await expect.poll(() => page.evaluate(() => window.__rtdb.paths())).toContain('child:' + turn + '/calls');

  // Live: the call, each step as it finishes (the web's sentences and backend badge), and the reply.
  await page.evaluate(path => window.__rtdb.child(path + '/calls', '0', {jobId: 'job-1', question: 'total amount in France'}), turn);
  await expect(page.locator('#liveTurn .statusline')).toContainText('Reading as: “total amount in France”');
  await page.evaluate(view => window.__rtdb.child('runs/sheet-user/job-1/views', '0', view), views[0]);
  await page.evaluate(() => window.__rtdb.value('runs/sheet-user/job-1/execution', {actual: 'python', verified: false}));
  await expect(page.locator('#liveTurn .steplink')).toHaveText(['1 Kept only the rows where country is France. from Orders · PY ran']);
  await expect(page.locator('#liveTurn .statusline')).toContainText('Filtering the rows…');
  await page.evaluate(path => window.__rtdb.value(path + '/reply', 'Total sales in France are **US$1,240**.'), turn);
  await expect(page.locator('#liveTurn .turn-answer')).toHaveText('Total sales in France are US$1,240.');

  // The finished turn: the authoritative trace, linked to the full analysis, and saved for this sheet.
  await answer(page, 'Total sales in France are **US$1,240**.', views);
  await expect(page.locator('#liveTurn')).toHaveCount(0);
  await expect(page.locator('.turn-answer')).toHaveText('Total sales in France are US$1,240.');
  await expect(page.locator('.reasoning-title')).toHaveText('Reasoning steps for France sales');
  await expect(page.locator('.cotask')).toHaveText('read as “total amount in France”');
  const steps = page.locator('.turn-reasoning .steplink');
  await expect(steps).toHaveText(['1 Kept only the rows where country is France. from Orders · PY ran',
    '2 Added up the values to get the total. from filtered · PY ran']);
  await expect(steps.first()).toHaveAttribute('href',
    'https://chat.prereasoner.com/reason/' + conversation + '?analysis_id=a_11111111111111111111111111111111&revision=1');
  await expect.poll(async () => (await calls(page, 'savePrereasonerSheetConversation')).length).toBe(2);   // opening, answer
  const [, save] = await calls(page, 'savePrereasonerSheetConversation');
  expect(save.arg.conversationId).toBe(conversation);
  expect(save.arg.state.version).toBe(2);
  expect(save.arg.state.turns[0].steps.map(step => step.description))
    .toEqual(['Kept only the rows where country is France.', 'Added up the values to get the total.']);

  // The header: New chat on the left, and on the right when the sheet the answer used was read.
  await expect(page.locator('#topline')).toBeVisible();
  await expect(page.locator('#syncStatus')).toHaveText('Synced just now');
  const [newChat, synced] = [await page.locator('#newConversation').boundingBox(), await page.locator('#syncStatus').boundingBox()];
  expect(newChat.x + newChat.width).toBeLessThan(synced.x);

  // New chat unbinds the sheet and brings the starters back.
  await expect(page.locator('#topline')).toBeVisible();
  await page.locator('#newConversation').click();
  await expect(page.locator('#thread')).toHaveText('');
  await expect(page.locator('#suggestions .starter-question')).toHaveCount(3);
  await expect(page.locator('#topline')).toBeHidden();
  expect((await calls(page, 'clearPrereasonerSheetConversation')).length).toBe(1);
});

test('a reworded question is the turn\'s visible read-as line, and the answer is only the answer', async ({page}) => {
  // The owner's sheet (2026-10-04): "Gemini reworded the question as: ..." sat under "5,000" in the
  // answer. What the engine read belongs on the line the live "Reading as" status becomes.
  const reading = "What is the Avg. monthly searches for the Keyword 'home inspection checklist'?";
  await openSidebar(page, orders);
  await page.locator('#question').fill('keyword volume for home inspection checklist');
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await page.evaluate(({conversation, reading, views}) => window.__server.pendingAsk.ok({reply: '5,000',
    conversationId: conversation, history: [],
    traces: [{jobId: 'job-1', question: reading, analysis: {analysis_id: 'a_11111111111111111111111111111111', revision: 1,
      display_name: 'keyword volume'}, views}]}), {conversation, reading, views});
  await expect(page.locator('.turn-answer')).toHaveText('5,000');
  await expect(page.locator('.turn-reading .cotask')).toHaveText('read as “' + reading + '”');
  await expect(page.locator('.turn-reading .cotask')).toBeVisible();
  await expect(page.locator('details.reasoning .cotask')).toHaveCount(0);
  // The engine reading the typed words adds no line.
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => window.__server.pendingAsk.arg.question)).toBe('total amount');
  await page.evaluate(({conversation, views}) => window.__server.pendingAsk.ok({reply: '1,860', conversationId: conversation,
    history: [], traces: [{jobId: 'job-2', question: 'total amount', views}]}), {conversation, views});
  await expect(page.locator('.turn-answer')).toHaveText(['5,000', '1,860']);
  await expect(page.locator('.turn-reading')).toHaveCount(1);
});

test('an answer listed in part links to all its rows under the answer', async ({page}) => {
  // The owner's sheets (2026-10-05): a 160-row total read "the result and its reasoning are shown in the
  // workbook", and the sidebar has no workbook; the full analysis sat in the collapsed reasoning panel.
  await openSidebar(page, orders);
  await page.locator('#question').fill('total Amount broken down by Plan and Currency');
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  const reply = '- Plan: price_a; Currency: usd; sum: 6,583\n- Plan: price_b; Currency: inr; sum: 6,370\n\n' +
    'The first 2 of 160 rows.';
  await page.evaluate(({conversation, reply, views}) => window.__server.pendingAsk.ok({reply, conversationId: conversation,
    history: [], traces: [{jobId: 'job-1', question: 'total Amount broken down by Plan and Currency', views}]}),
  {conversation, reply, views});
  const link = page.locator('.turn-content > a.result-open');
  await expect(link).toHaveText('See all 160 rows in Prereasoner ↗');
  await expect(link).toBeVisible();
  await expect(link).toHaveAttribute('href', 'https://chat.prereasoner.com/reason/' + conversation);
  // A whole answer needs no link.
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => window.__server.pendingAsk.arg.question)).toBe('total amount');
  await page.evaluate(({conversation, views}) => window.__server.pendingAsk.ok({reply: '1,860', conversationId: conversation,
    history: [], traces: [{jobId: 'job-2', question: 'total amount', views}]}), {conversation, views});
  await expect(page.locator('.turn-answer')).toHaveCount(2);
  await expect(page.locator('a.result-open')).toHaveCount(1);
});

test('messy headers are read without a warning and without preventing a question', async ({page}) => {
  await openSidebar(page, [['id','amount','amount',null],[1,10,20,'note']]);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await expect(page.locator('.sheet-error')).toHaveCount(0);
  await expect(page.locator('#scroll')).not.toContainText('Repeated headers');
  await page.locator('#question').fill('How many rows are there?');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  const [sync] = await calls(page, 'syncPrereasonerConversation');      // the cells go with the upload
  const table = sync.arg.tables[0];
  expect(table.data).toBe('id,amount [column B],amount [column C],Column D\n1,10,20,note');
  expect(table.source.warnings.join(' ')).toContain('Repeated headers were kept');   // still sent with the data
});

test('a column\'s format and a failed formula reach the upload as a date and an error', async ({page}) => {
  // The script sends each column's format once and the cells holding an error (Code.js readGrids_); the
  // hosted importer reads them back as per-cell formats and flags were read.
  const rows = [['placed', 'amount', 'ratio'], [45292, 10, 0.5], [45293, 12.5, '#DIV/0!']];
  await openSidebar(page, rows, {}, {grids: [{name: 'Orders', rows, merges: [], date1904: false,
    columnFormats: [{f: 'yyyy-mm-dd'}, {f: '0.00', x: [[2, '0.000']]}, {f: 'General'}], errorCells: [[2, 2]]}]});
  await page.locator('#question').fill('How many rows are there?');
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  const [sync] = await calls(page, 'syncPrereasonerConversation');
  const table = sync.arg.tables[0];
  expect(table.data).toBe('placed,amount,ratio\n2024-01-01,10,0.5\n2024-01-02,12.5,#DIV/0!');
  expect(table.source.warnings.join(' ')).toContain('Formula results are unavailable in columns C');
});

test('typing while reading and answering preserves the draft even on failure', async ({page}) => {
  await openSidebar(page, orders, {}, {delays: {getSidebarContext: 1500}});
  await expect(page.locator('#question')).toBeEnabled();
  await expect(page.locator('#send')).toBeEnabled();   // a question sent while the sheet is read waits for it
  await page.locator('#question').fill('total amount');
  await expect(page.locator('#send')).toBeEnabled();
  await expect(page.locator('#question')).toHaveValue('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await expect(page.locator('#question')).toBeEnabled();
  await page.locator('#question').fill('and for Germany?');
  await page.evaluate(() => window.__server.pendingAsk.fail({message:'Network unavailable'}));
  await expect(page.locator('.answer.error')).toContainText('Network unavailable');
  // The failed question stays in the thread; it is never silently dropped.
  await expect(page.locator('.turn.user')).toHaveText('total amount');
  await expect(page.locator('#question')).toHaveValue('and for Germany?');
});

test('a tab left out of a read is told once in the reading status, and the other tabs are read', async ({page}) => {
  // Five real workbooks failed to open over one tab (2026-11-01). The other tabs are read; the tab left out is named
  // once, with why, in the status the sidebar already shows, with no button and no notice to dismiss.
  const leftOut = 'Not read: “Results” (it has more than 1,000,000 cells), “Archive” (one read holds 8 tabs). The other tabs are read.';
  await openSidebar(page, orders, {}, {tabs: ['Orders', 'Results'], tabLeftOut: {Results: 'it has more than 1,000,000 cells'},
    leftOut: [{name: 'Archive', reason: 'one read holds 8 tabs'}]});
  await expect(page.locator('#thread .statusline')).toHaveText(leftOut);
  await expect(page.locator('#thread .sheet-error')).toHaveCount(0);
  await expect(page.locator('#suggestions .starter-question')).toHaveCount(3);
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  const [sync] = await calls(page, 'syncPrereasonerConversation');
  expect(sync.arg.tables.map(table => table.name)).toEqual(['Orders']);
  // The saved chat remembers it was told, and the next question's read does not tell it again.
  await expect.poll(async () => JSON.stringify((await calls(page, 'savePrereasonerSheetConversation')).map(call => call.arg.state.leftOutTold)))
    .toContain('Results');
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect(page.locator('#scroll')).not.toContainText('Not read');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await answer(page, 'Total sales are **US$1,860**.', views);
  await expect(page.locator('#scroll')).not.toContainText('Not read');
});

test('a chat that was told about a tab left out is not told again when the sidebar reopens', async ({page}) => {
  const saved = {client: 'google-sheets-addon', version: 2, turns: [{question: 'total', reply: 'Total is 1'}],
    history: [], syncedFingerprint: '', leftOutTold: ['Results']};
  await openSidebar(page, orders, {}, {tabs: ['Orders', 'Results'], tabLeftOut: {Results: 'it has more than 1,000,000 cells'},
    restored: {conversationId: conversation, state: saved, stale: false}});
  await expect(page.locator('.turn.user')).toHaveText('total');
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  await expect(page.locator('#scroll')).not.toContainText('Not read');
});

test('a tab the importer cannot hold is left out the same way', async ({page}) => {
  // WORKBOOK_IMPORT.convert with `leaveOut`: the sidebar has no picker for the user to choose again from.
  await openSidebar(page, orders, {}, {tabs: ['Orders', 'Huge'], tabRows: {Huge: [['note'], ['x'.repeat(200)]]}});
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  await page.evaluate(() => { window.UPLOAD_LIMITS = Object.assign({}, window.UPLOAD_LIMITS, {totalChars: 100}); });
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  const [, changed] = await calls(page, 'syncPrereasonerConversation');
  expect(changed.arg.tables.map(table => table.name)).toEqual(['Orders']);
  await answer(page, 'Total sales are **US$1,860**.', views);
  await expect(page.locator('#thread .loading .statusline')).toHaveText(
    'Not read: “Huge” (the expanded workbook is too large). The other tabs are read.');
});

test('a sheet with every tab left out says why instead of asking for a populated tab', async ({page}) => {
  await openSidebar(page, orders, {}, {tabs: ['Results'], tabLeftOut: {Results: 'it has more than 1,000,000 cells'}});
  await expect(page.locator('.sheet-error')).toHaveText('Not read: “Results” (it has more than 1,000,000 cells).');
  await expect(page.locator('#suggestions')).toBeHidden();
});

test('a failed start-up shows its real reason on every question, never a missing function', async ({page}) => {
  // 2026-11-01: a chart tab or a tab over the limits failed getSidebarContext, so the sidebar knew nothing of the
  // script. Every question then called a function the script no longer has, and "runner[name] is not a function"
  // was the whole reply, ten times on five workbooks.
  const reason = 'The action is not supported for OBJECT sheet.';
  await openSidebar(page, orders, {getSidebarContext: 'Exception: ' + reason});
  await expect(page.locator('.empty.sheet-error')).toHaveText(reason);
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect(page.locator('.answer.error')).toHaveText(reason);
  await expect(page.locator('#scroll')).not.toContainText('runner');
  expect((await calls(page, 'getSidebarContext')).length).toBe(2);
  expect(await calls(page, 'askPrereasoner')).toEqual([]);
});

test('a start-up that failed once is made whole by the next question', async ({page}) => {
  // The context says how the script works: the question that recovers it uploads once and asks by hash, as a sidebar
  // that opened cleanly does, and signs in with its token.
  await openSidebar(page, orders, {}, {failOnce: {getSidebarContext: 'Exception: Service error: Spreadsheets'}});
  await expect(page.locator('.empty.sheet-error')).toHaveText('Service error: Spreadsheets.');
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  const ask = await page.evaluate(() => window.__server.pendingAsk.arg);
  expect(ask.sourceHash).toBe('a'.repeat(64));
  expect(ask.tables).toBeUndefined();
  expect(await page.evaluate(() => window.__signedInWith)).toBe('google-token');
  expect((await calls(page, 'getSidebarContext')).length).toBe(2);
});

test('a function the running script does not have fails in plain words', async ({page}) => {
  await openSidebar(page, orders, {}, {missing: ['getWorkbookPlan']});
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect(page.locator('.answer.error')).toContainText('This copy of Prereasoner is out of date');
  await expect(page.locator('#scroll')).not.toContainText('runner');
});

test('an automatically selected active-sheet scope reads the current sheet without a selectbox', async ({page}) => {
  await openSidebar(page, orders, {}, {scope:'active', availableTabs:['Orders','Archive']});
  await expect(page.locator('#newConversation')).toBeEnabled();
  await expect(page.locator('#sheetScope')).toHaveCount(0);
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(async () => (await calls(page, 'getWorkbookPlan')).length).toBe(1);
  // the call carries the page's one definition of the limits (upload-limits.js), which the script reads (Code.js limits_)
  const limits = await page.evaluate(() => window.UPLOAD_LIMITS);
  expect((await calls(page,'getWorkbookPlan'))[0].arg).toEqual({scope:'active', limits});
});

test('a saved chat that cannot be read is tried again, and never replaced by a new chat', async ({page}) => {
  // A passing outage was treated as an expired chat, which wiped the sheet's saved conversation
  // (2026-10-04). The question fails and stays; nothing is asked over the unread chat.
  await openSidebar(page, orders, {restorePrereasonerSheetConversation: 'Prereasoner: request failed.'});
  await expect(page.locator('#newConversation')).toBeEnabled();
  await expect(page.locator('#scroll')).not.toContainText('request failed');
  await page.locator('#question').fill('keyword volume for home inspection checklist');
  await page.locator('#question').press('Enter');
  await expect(page.locator('.answer.error')).toHaveText('Something went wrong. Please try again in a moment.');
  await expect(page.locator('.turn.user')).toHaveText('keyword volume for home inspection checklist');
  expect((await calls(page, 'restorePrereasonerSheetConversation')).length).toBe(2);
  expect(await calls(page, 'askPrereasoner')).toEqual([]);
});

test('a chat opened again keeps each answer\'s read-as line', async ({page}) => {
  // The server kept no reading, so every answer a sidebar had not drawn itself came back without its line, and was saved
  // so (2026-12-25). Each is the server's: of the turn this sidebar never drew, and of the one it saved with none.
  const line = 'the total of Amount on "Sales (US)"';
  const kept = (key, seq, question, reply, calls) => ({key: key.repeat(32), seq, question, reply, status: 'answered', analysis: null, check: null, retry: null, calls});
  await openSidebar(page, orders, {}, {restored: {conversationId: conversation, sourceHash: '',
    state: {client: 'google-sheets-addon', version: 2, history: [], turns: [{question: 'total?', reply: 'It is 180.', steps: [], asks: [], key: 'a'.repeat(32)}]},
    turns: [kept('a', 1, 'total?', 'It is 180.', [{jobId: 'j1', question: 'total?', read_as: line}]),
      kept('b', 2, 'and in the east?', 'It is 120.', [{jobId: 'j2', question: 'and in the east?', read_as: line + ' where Region is "East"'}]),
      kept('c', 3, 'thanks', 'You are welcome.', null)]}});
  await expect(page.locator('.turn.user')).toHaveText(['total?', 'and in the east?', 'thanks']);
  await expect(page.locator('.cotask')).toHaveText([`read as \u201c${line}\u201d`, `read as \u201c${line} where Region is "East"\u201d`]);
});

test('a question in a chat deleted elsewhere is asked once more as a new chat, keeping the thread', async ({page}) => {
  // The chat service answered 500 to every question in a deleted conversation, and the sidebar kept
  // sending the dead id (2026-10-04). Its 404 now drops the id, and the question runs once more.
  const saved = {client: 'google-sheets-addon', version: 2, syncedFingerprint: '',
    turns: [{question: 'What are total sales in France?', reply: 'Total sales in France are US$1,240.', steps: [], asks: []}],
    history: [{role: 'user', content: 'What are total sales in France?'}, {role: 'assistant', content: 'Total sales in France are US$1,240.'}]};
  await openSidebar(page, orders, {}, {restored: {conversationId: conversation, state: saved},
    failOnce: {askPrereasoner: 'Prereasoner: conversation not found.'}});
  await expect(page.locator('.turn-answer')).toHaveText('Total sales in France are US$1,240.');
  await page.locator('#question').fill('and in Germany?');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  // The dead chat is synced and asked; then the sheet goes to a new chat, which is asked by its hash.
  const asks = await calls(page, 'askPrereasoner');
  expect(asks.map(ask => ask.arg.conversationId)).toEqual([conversation, 'c_0123456789abcdef0123456789abcdef']);
  expect((await calls(page, 'syncPrereasonerConversation')).map(sync => sync.arg.conversationId)).toEqual([conversation, null]);
  expect(asks[1].arg.history).toEqual(saved.history);
  await expect(page.locator('.answer.error')).toHaveCount(0);
  await expect(page.locator('.turn.user').first()).toHaveText('What are total sales in France?');
});

test('a passing sync failure keeps the chat and the earlier turns', async ({page}) => {
  const saved = {client: 'google-sheets-addon', version: 2, syncedFingerprint: 'an-older-sheet',
    turns: [{question: 'What are total sales in France?', reply: 'Total sales in France are US$1,240.', steps: [], asks: []}],
    history: []};
  await openSidebar(page, orders, {}, {restored: {conversationId: conversation, state: saved},
    failOnce: {syncPrereasonerConversation: 'Prereasoner: request failed.'}});
  await expect(page.locator('.turn-answer')).toHaveText('Total sales in France are US$1,240.');
  // The upload when the sidebar opened failed and said nothing: the question tries it again, and reports it.
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  await expect(page.locator('.answer.error')).toHaveCount(0);
  await page.evaluate(() => { window.__server.workbookOptions.failOnce = {syncPrereasonerConversation: 'Prereasoner: request failed.'}; });
  await page.locator('#question').fill('and in Germany?');
  await page.locator('#question').press('Enter');
  await expect(page.locator('.answer.error')).toHaveText('Something went wrong. Please try again in a moment.');
  expect(await calls(page, 'askPrereasoner')).toEqual([]);
  // Asked again, the same chat is synced and asked.
  await page.locator('#question').fill('and in Germany?');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  expect((await calls(page, 'askPrereasoner'))[0].arg.conversationId).toBe(conversation);
  await expect(page.locator('.turn.user')).toHaveText(['What are total sales in France?', 'and in Germany?', 'and in Germany?']);
});

test('a chat that can no longer take the changed sheet keeps its turns and history for the next question', async ({page}) => {
  const saved = {client: 'google-sheets-addon', version: 2, syncedFingerprint: 'an-older-sheet',
    turns: [{question: 'What are total sales in France?', reply: 'Total sales in France are US$1,240.', steps: [], asks: []}],
    history: [{role: 'user', content: 'What are total sales in France?'}, {role: 'assistant', content: 'Total sales in France are US$1,240.'}]};
  await openSidebar(page, orders, {}, {restored: {conversationId: conversation, state: saved},
    failOnce: {syncPrereasonerConversation: 'conversation not found'}});
  await expect(page.locator('.turn-answer')).toHaveText('Total sales in France are US$1,240.');
  await page.locator('#question').fill('and in Germany?');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  // The sheet goes to a new chat, and the question is asked there.
  expect((await calls(page, 'syncPrereasonerConversation')).map(sync => sync.arg.conversationId)).toEqual([conversation, null]);
  const request = await page.evaluate(() => window.__server.pendingAsk.arg);
  expect(request.conversationId).toBe('c_0123456789abcdef0123456789abcdef');
  expect(request.history).toEqual(saved.history);
  await expect(page.locator('.turn.user').first()).toHaveText('What are total sales in France?');
  await expect(page.locator('#scroll')).not.toContainText('could not');
});

test('the title lines over a header go with the sheet, and a changed one is sent before the next question', async ({page}) => {
  // The signed-in upload sent each sheet's cells without its import record, which alone holds the lines over the header
  // ("Amounts in thousands"): the engine never saw them (2026-12-24). A title changed since the upload changed no cell of
  // the table, so the sheet was not sent again either.
  const titled = title => [[title, ''], ['', ''], ...orders];
  await openSidebar(page, titled('Sales, in thousands'));
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  const [first] = await calls(page, 'syncPrereasonerConversation');
  expect(first.authorization).toBe('Bearer id-token');
  expect(first.arg.tables[0].data).toBe('country,amount\nFrance,840\nFrance,400\nGermany,620');
  expect(JSON.stringify(first.arg.tables[0].import.titles)).toContain('Sales, in thousands');
  await page.evaluate(rows => { window.__server.rows = rows; }, titled('Sales, in millions'));
  await page.locator('#question').fill('What are total sales in France?');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  const uploads = await calls(page, 'syncPrereasonerConversation');
  expect(uploads).toHaveLength(2);
  expect(JSON.stringify(uploads[1].arg.tables[0].import.titles)).toContain('Sales, in millions');
});

test('the Sheets sidebar explains a multi-account refusal instead of blaming the sheet', async ({page}) => {
  // A user signed in to two Google accounts (2026-10-02): the menu opened the sidebar, then Apps Script
  // refused every sidebar call, made as the browser's default account, before any add-on code ran.
  const refused = 'Authorization is required to perform that action.';
  await openSidebar(page, orders, {getSidebarContext: refused});
  const account = 'This happens when the browser is signed in to more than one Google account. Open the sheet in a ' +
    'window signed in only to the account that installed Prereasoner (an Incognito window works)';
  await expect(page.locator('.empty.sheet-error')).toContainText(account);
  await expect(page.locator('.empty.sheet-error')).not.toContainText('Fix the sheet');
  await expect(page.locator('.empty.sheet-error')).not.toContainText(refused);

  await page.locator('#question').fill('What is the keyword volume for permit management?');
  await page.locator('#question').press('Enter');
  await expect(page.locator('.answer.error')).toContainText(account);
  // The question stands once, in the chat, with the way to ask it again; the composer took it back as well.
  await expect(page.locator('.turn.user')).toHaveText('What is the keyword volume for permit management?');
  await expect(page.locator('#question')).toHaveValue('');
  await expect(page.locator('.turn-failure .turn-action')).toHaveText('Try again');
  expect(await calls(page, 'askPrereasoner')).toEqual([]);
});

test('the Sheets sidebar keeps the answer without a notice when sheet history cannot save', async ({page}) => {
  await openSidebar(page, orders, {savePrereasonerSheetConversation: 'Prereasoner: spreadsheet session limit reached.'});
  await page.locator('#question').fill('What are total sales in France?');
  await expect(page.locator('#send')).toBeEnabled();
  await expect.poll(async () => (await calls(page, 'savePrereasonerSheetConversation')).length).toBe(1);
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await answer(page, 'Total sales in France are **US$1,240**.', views);
  await expect(page.locator('.turn-answer')).toHaveText('Total sales in France are US$1,240.');
  await expect.poll(async () => (await calls(page, 'savePrereasonerSheetConversation')).length).toBe(2);   // opening, answer
  await expect(page.locator('#scroll')).not.toContainText('could not be saved');
  await expect(page.locator('#newConversation')).toBeEnabled();
});

test('a slow sheet read shows what the sidebar is doing from the first moment, with the starters', async ({page}) => {
  // A six-tab workbook left the sidebar blank for ten minutes, and its starters waited for the whole
  // read (2026-10-04). The status is there at once, the starters come with the headers, and typing works.
  await page.clock.install();
  await openSidebar(page, orders, {}, {delays: {getSidebarContext: 120000}});
  await expect(page.locator('#thread .loading')).toContainText('Reading 1 tab…');
  await expect(page.locator('#suggestions .starter-question')).toHaveCount(3);
  await expect(page.locator('#question')).toBeEditable();
  await expect(page.locator('#send')).toBeEnabled();
  await expect(page.locator('#thread .loading-hint')).toBeHidden();
  await page.clock.fastForward(25000);
  await expect(page.locator('#thread .loading .elapsed')).toContainText(' · 0:2');
  await expect(page.locator('#thread .loading-hint')).toHaveText('Large spreadsheets take a few minutes to read.');
  await page.clock.fastForward(100000);
  await expect(page.locator('#thread .loading')).toHaveCount(0);
  await expect(page.locator('#thread')).toHaveText('');
  await expect(page.locator('#suggestions .starter-question')).toHaveCount(3);
  await expect(page.locator('#newConversation')).toBeEnabled();
});

test('a saved chat shows at once while a slow sheet is read, the read being the header\'s Syncing…', async ({page}) => {
  // The sheet's chat waited for the whole read: "Reading 6 tabs… 1:27" in place of the conversation
  // (2026-10-07). It is restored when the sidebar opens, without the cells, and the read goes on in the header.
  const saved = {client: 'google-sheets-addon', version: 2, syncedFingerprint: '', syncedSourceHash: 'a'.repeat(64),
    turns: [{question: 'What are total sales in France?', reply: 'Total sales in France are US$1,240.', steps: [], asks: []}],
    history: [{role: 'user', content: 'What are total sales in France?'}, {role: 'assistant', content: 'Total sales in France are US$1,240.'}]};
  await page.clock.install();
  await openSidebar(page, orders, {}, {delays: {getSidebarContext: 120000},
    restored: {conversationId: conversation, state: saved, stale: false, sourceHash: 'a'.repeat(64)}});
  await expect(page.locator('.turn-answer')).toHaveText('Total sales in France are US$1,240.');
  await expect(page.locator('#thread .loading')).toHaveCount(0);
  await expect(page.locator('#topline')).toBeVisible();
  await expect(page.locator('#syncStatus')).toHaveText('Syncing…');
  await expect(page.locator('#newConversation')).toBeEnabled();
  // The header keeps its space above the first question, the composer sits on the panel's own surface, and
  // send is an icon (2026-10-07: the header sat on the bubble, a white band read as a patch, and send was "↑").
  const gap = await page.evaluate(() => document.querySelector('.turn.user').getBoundingClientRect().top -
    document.querySelector('#newConversation').getBoundingClientRect().bottom);
  expect(gap).toBeGreaterThanOrEqual(10);
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  await expect(page.locator('#send svg')).toBeVisible();
  await expect(page.locator('#send')).not.toContainText('↑');
  const [restore] = await calls(page, 'restorePrereasonerSheetConversation');
  expect(restore.arg).toBeNull();
  await page.clock.fastForward(121000);
  await expect(page.locator('#syncStatus')).toHaveText('Synced just now');
  expect((await calls(page, 'restorePrereasonerSheetConversation')).length).toBe(1);
  // Contrast: a sheet with no saved chat shows the reading status in the thread, under no header.
  await openSidebar(page, orders, {}, {delays: {getSidebarContext: 120000}});
  await expect(page.locator('#thread .loading')).toContainText('Reading 1 tab…');
  await expect(page.locator('#topline')).toBeHidden();
});

test('the sheet goes to its chat when the sidebar opens, straight to the API, and the first question names it', async ({page}) => {
  // It went with the first question, through Apps Script, and the question then waited for the preparation it
  // started: 45 s of upload and 62 s of waiting on a six-tab workbook (2026-10-30).
  await openSidebar(page, orders);
  await expect.poll(async () => (await calls(page, 'savePrereasonerSheetConversation')).length).toBe(1);
  const [opened] = await calls(page, 'syncPrereasonerConversation');
  expect(opened.authorization).toBe('Bearer id-token');
  expect(opened.arg.question).toBe('');
  expect(opened.arg.conversationId).toBeNull();
  const [saved] = await calls(page, 'savePrereasonerSheetConversation');
  expect(saved.arg.conversationId).toBe(conversation);        // opening this sheet again finds its chat
  expect(saved.arg.state.syncedSourceHash).toBe('a'.repeat(64));
  // An empty chat still looks like one: the starters, no header.
  await expect(page.locator('#suggestions .starter-question')).toHaveCount(3);
  await expect(page.locator('#topline')).toBeHidden();
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  expect((await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  const ask = await page.evaluate(() => window.__server.pendingAsk.arg);
  expect(ask.conversationId).toBe(conversation);
  expect(ask.sourceHash).toBe('a'.repeat(64));
  expect(ask.tables).toBeUndefined();
});

test('a question asked while the sheet is being sent waits for that upload and sends nothing more', async ({page}) => {
  await page.addInitScript(() => { window.addEventListener('DOMContentLoaded', () => { window.__server.holdUpload = true; }); });
  await openSidebar(page, orders);
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect(page.locator('#liveTurn .statusline')).toContainText('Sending the sheet…');
  expect(await calls(page, 'askPrereasoner')).toEqual([]);
  await page.evaluate(() => window.__server.releaseUpload());
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  expect((await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
});

test('the script gives the token first, then each tab, and the sheet reads the same', async ({page}) => {
  await openSidebar(page, orders);
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  const limits = await page.evaluate(() => window.UPLOAD_LIMITS);
  expect((await calls(page, 'getWorkbookTab')).map(call => call.arg)).toEqual([{name: 'Orders', limits}]);
  expect(await page.evaluate(() => window.__signedInWith)).toBe('google-token');
  const [sync] = await calls(page, 'syncPrereasonerConversation');
  expect(sync.arg.tables[0].data).toBe('country,amount\nFrance,840\nFrance,400\nGermany,620');
  // A question reads the sheet again the same way.
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  expect((await calls(page, 'getWorkbookPlan')).length).toBe(1);
  expect((await calls(page, 'getWorkbookTab')).length).toBe(2);
});

test('a sidebar with no sign-in token uploads through the script', async ({page}) => {
  await openSidebar(page, orders, {}, {hostToken: false});
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  const [opened] = await calls(page, 'syncPrereasonerConversation');
  expect(opened.authorization).toBeUndefined();
  expect(opened.arg.tables[0].name).toBe('Orders');
});

test('a sheet read after another account signed in elsewhere is not sent as theirs', async ({page}) => {
  // Two sheets open in one browser under two accounts share the sign-in of the sidebar that opened last: the other sheet
  // was stored under that account (2026-12-24). Its own script sends it instead.
  await openSidebar(page, orders);
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.evaluate(() => { window.__auth.currentUser = {uid: 'someone-else'}; window.__server.rows = window.__server.rows.concat([['Spain', 100]]); });
  await ask(page, 'total amount');
  await asked(page);
  expect((await calls(page, 'syncPrereasonerConversation')).map(sync => sync.authorization)).toEqual(['Bearer id-token', undefined]);
});

test('New chat sends the sheet to the new chat at once', async ({page}) => {
  const saved = {client: 'google-sheets-addon', version: 2, turns: [{question: 'q', reply: 'a', steps: [], asks: []}], history: []};
  await openSidebar(page, orders, {}, {restored: {conversationId: conversation, state: saved}});
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#newConversation').click();
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(2);
  expect((await calls(page, 'syncPrereasonerConversation'))[1].arg.conversationId).toBeNull();
});

test('a slow sheet whose chat stores it answers on that copy without waiting for its read', async ({page}) => {
  // A six-tab workbook took 1:50 to read before any question could start (2026-10-30).
  const saved = {client: 'google-sheets-addon', version: 2, turns: [{question: 'q', reply: 'a', steps: [], asks: []}], history: [],
    syncedFingerprint: 'the-stored-sheet', syncedSourceHash: 'b'.repeat(64), readMs: 110000};
  await page.clock.install();
  await openSidebar(page, orders, {}, {delays: {getSidebarContext: 120000},
    restored: {conversationId: conversation, state: saved, sourceHash: 'b'.repeat(64)}});
  await expect(page.locator('.turn-answer')).toHaveText('a');
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  const ask = await page.evaluate(() => window.__server.pendingAsk.arg);
  expect(ask.sourceHash).toBe('b'.repeat(64));
  expect(ask.conversationId).toBe(conversation);
  expect(ask.tables).toBeUndefined();
  expect(await calls(page, 'syncPrereasonerConversation')).toEqual([]);
});

test('the sidebar says it is opening before its scripts have loaded', async () => {
  // The panel was blank until the importer and the rail had loaded.
  const html = require('fs').readFileSync('web/public/office/sheets/sidebar.html', 'utf8');
  expect(html).toMatch(/<div id="thread"[^>]*><div class="loading" role="status">.*Opening Prereasoner…/);
});

test('a slow sheet is read once: a question asked while it is read waits, and later ones reuse that read', async ({page}) => {
  // The six-tab workbook was read again before every question, five minutes each (2026-10-04). A sheet
  // whose read takes 15 s or more keeps that read; the header says how old it is and reads it again on a click.
  await page.clock.install();
  await openSidebar(page, orders, {}, {delays: {getSidebarContext: 20000}});
  await expect(page.locator('#thread .loading')).toContainText('Reading 1 tab…');
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect(page.locator('#liveTurn .statusline')).toContainText('Waiting for the sheet to finish reading…');
  await expect(page.locator('#suggestions')).toBeHidden();
  await page.clock.fastForward(21000);
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  expect(await calls(page, 'getWorkbookPlan')).toEqual([]);
  await answer(page, 'Total sales are **US$1,860**.', views);
  await expect(page.locator('#syncStatus')).toHaveText('Synced just now');
  await page.clock.fastForward(5 * 60000);
  await expect(page.locator('#syncStatus')).toHaveText('Synced 5 mins ago');
  await page.clock.fastForward(3 * 3600000);
  await expect(page.locator('#syncStatus')).toHaveText('Synced 3 hours ago');
  await page.clock.fastForward(2 * 86400000);
  await expect(page.locator('#syncStatus')).toHaveText('Synced 2 days ago');

  await page.locator('#question').fill('and in France?');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => window.__server.pendingAsk.arg.question)).toBe('and in France?');
  expect(await calls(page, 'getWorkbookPlan')).toEqual([]);
  await answer(page, 'Total sales in France are **US$1,240**.', views);
  await expect(page.locator('#syncStatus')).toHaveText('Synced 2 days ago');

  await page.evaluate(() => { window.__server.rows = window.__server.rows.concat([['Spain', 100]]); });
  await page.locator('#syncStatus').click();
  await expect.poll(async () => (await calls(page, 'getWorkbookPlan')).length).toBe(1);
  await expect(page.locator('#syncStatus')).toHaveText('Synced just now');
  // A sheet the click finds changed is sent at once.
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(2);
});

test('a quick sheet is read again before each question, so an edit is in the answer', async ({page}) => {
  await openSidebar(page, orders);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  expect((await calls(page, 'getWorkbookPlan')).length).toBe(1);
  await expect(page.locator('#liveTurn .statusline')).not.toContainText('Waiting');
});

// Owner, 2026-11-27: "never ever wait for neon to show engine's answer ... the icon can change into retry loading for
// errors like Very likely Wrong". The answer and its mark are in the thread at once and the composer is open; the
// sidebar asks the retry of an answer served very likely wrong by itself (the script's askPrereasoner with retry, the
// transcript before the turn), and the retry's answer takes the turn's place while a later question runs.
// The Chrome gate of 417f2d07 (2026-12-17): a request delivered twice, the server keeping the first run's answer and
// refusing the second's. The reply names the turn kept (Code.js passes the chat's ``kept``), and the thread, its mark
// and the history the next question is asked with hold the kept answer, never the refused run's words.
test('a question whose turn the server keeps another answer of shows the kept answer', async ({page}) => {
  const refused = 'This request ID belongs to a different input. Start a new request.';
  const sure = {state: 'answered', level: 'very_likely_correct', confidence: 0.97, reason: 'I read this as the highest average.'};
  await openSidebar(page, orders);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').fill('which country has the highest average amount?');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await page.evaluate(({conversation, refused, sure}) => {
    const waiting = window.__server.pendingAsk;
    window.__server.pendingAsk = null;
    waiting.ok({reply: refused, conversationId: conversation,
      history: [{role: 'user', content: waiting.arg.question}, {role: 'assistant', content: refused}],
      traces: [{jobId: 'job-2', question: waiting.arg.question, check: null}],
      kept: {outcome: 'conflict', retry: null, turn: {key: waiting.arg.turnKey, seq: 12, question: waiting.arg.question,
        status: 'answered', reply: 'United States: 876.00 USD', analysis: null, check: sure, retry: null}}});
  }, {conversation, refused, sure});
  const first = page.locator('.turn-pair').first();
  await expect(first.locator('.turn-answer')).toContainText('United States: 876.00 USD');
  await expect(first.locator('.turn-check')).toHaveClass(/check-very_likely_correct/);
  await expect(page.locator('#thread')).not.toContainText('different input');
  await page.locator('#question').fill('and the lowest?');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  const next = await page.evaluate(() => window.__server.pendingAsk.arg);
  expect(next.history).toEqual([{role: 'user', content: 'which country has the highest average amount?'},
    {role: 'assistant', content: 'United States: 876.00 USD'}]);
});

// The owner's screenshot (2026-12-24): "How many templates per product?" was answered "Failed to fetch". The browser sent
// nothing, so the answer is the browser's word for that; the header still said "Synced just now"; the question stood in
// the chat and in the composer; and the only way on was to send it from there as a new question.
test('a sheet that could not be sent says so in words, and Try again asks the same question in place', async ({page}) => {
  await openSidebar(page, orders);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.evaluate(() => {
    const through = window.fetch;
    window.__offline = true;
    window.fetch = (url, init) => window.__offline && String(url).endsWith('/api/conversation/sync')
      ? Promise.reject(new TypeError('Failed to fetch')) : through(url, init);
    window.__server.rows = window.__server.rows.concat([['Spain', 100]]);      // an edit, so the question sends the sheet
  });
  await page.locator('#question').fill('How many units per product?');
  await page.locator('#question').press('Enter');
  await expect(page.locator('.answer.error')).toHaveText('Prereasoner could not be reached. Check your connection, then try again.');
  await expect(page.locator('#syncStatus')).toHaveText('Not synced');
  await expect(page.locator('.turn.user')).toHaveText(['How many units per product?']);
  await expect(page.locator('#question')).toHaveValue('');
  expect(await calls(page, 'askPrereasoner')).toEqual([]);

  await page.locator('#question').fill('my next question');
  await page.evaluate(() => { window.__offline = false; });
  await page.locator('.turn-failure .turn-action').click();
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await expect(page.locator('#syncStatus')).toHaveText('Synced just now');
  await answer(page, '12 units.', views);
  await expect(page.locator('.turn-answer')).toHaveText('12 units.');
  await expect(page.locator('.turn.user')).toHaveText(['How many units per product?']);
  await expect(page.locator('.answer.error')).toHaveCount(0);
  await expect(page.locator('#question')).toHaveValue('my next question');
});

test('Try again keeps the failed question\'s turn key, so the turn the server kept as failed takes the answer', async ({page}) => {
  await openSidebar(page, orders, {}, {failOnce: {askPrereasoner: 'Exception: chat request budget exceeded'}});
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect(page.locator('.answer.error')).toHaveText('Too many requests at once. Please try again in a minute.');
  await page.locator('.turn-failure .turn-action').click();
  await expect.poll(async () => (await calls(page, 'askPrereasoner')).length).toBe(2);
  const [first, second] = (await calls(page, 'askPrereasoner')).map(call => call.arg);
  expect(second.question).toBe('total amount');
  expect(second.turnKey).toBe(first.turnKey);
  expect(second.turnId).not.toBe(first.turnId);
  // An earlier failure offers no button: only the last question can be asked in its own place.
  await page.evaluate(() => window.__server.pendingAsk.fail({name: 'ScriptError', message: 'Prereasoner is busy; try again shortly'}));
  await expect(page.locator('.turn-action')).toHaveCount(1);
  await page.locator('#question').fill('and in France?');
  await page.locator('#question').press('Enter');
  await expect(page.locator('#liveTurn')).toHaveCount(1);
  await expect(page.locator('.turn-action')).toHaveCount(0);
});

for (const way of ['the reply', 'the live trace alone', 'the live trace beside a reply that does not say']) {
  test(`a question whose engine call failed is a failure with Try again, by ${way}`, async ({page}) => {
    // The server keeps such a turn as failed and a reload showed it so: the sidebar drew its words as the answer
    // (2026-12-24).
    const words = "Prereasoner couldn't answer that right now. Please ask again in a moment.";
    await openSidebar(page, orders);
    await expect(page.locator('#newConversation')).toBeEnabled();
    await page.locator('#question').fill('total amount');
    await page.locator('#question').press('Enter');
    await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
    if (way === 'the reply') {
      await page.evaluate(({conversation, reply}) => window.__server.pendingAsk.ok({reply, conversationId: conversation, history: [],
        traces: [{jobId: 'job-1', question: 'total amount', status: 'error', check: null, analysis: null, execution: null, views: []}]}),
      {conversation, reply: words});
    } else {
      const turn = 'runs/sheet-user/' + await page.evaluate(() => window.__server.pendingAsk.arg.turnId);
      await expect.poll(() => page.evaluate(() => window.__rtdb.paths())).toContain('child:' + turn + '/calls');
      await page.evaluate(path => window.__rtdb.child(path + '/calls', '0', {jobId: 'job-1', question: 'total amount'}), turn);
      await page.evaluate(([path, reply, alone, conversation]) => { window.__rtdb.value('runs/sheet-user/job-1/status', 'error');
        window.__rtdb.value(path + '/reply', reply); window.__rtdb.value(path + '/status', 'done');
        if (alone) window.__server.pendingAsk.fail({name: 'ScriptError', message: 'Exceeded maximum execution time'});
        else window.__server.pendingAsk.ok({reply, conversationId: conversation, history: [],
          traces: [{jobId: 'job-1', question: 'total amount', check: null, analysis: null, execution: null, views: []}]}); },
      [turn, words, way === 'the live trace alone', conversation]);
    }
    await expect(page.locator('.answer.error')).toHaveText(words);
    await expect(page.locator('.turn-answer')).toHaveCount(0);
    await expect(page.locator('#liveTurn')).toHaveCount(0);
    const [first] = (await calls(page, 'askPrereasoner')).map(call => call.arg);
    await page.evaluate(() => { window.__server.pendingAsk = null; });
    await page.locator('.turn-failure .turn-action').click();
    await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
    expect(await page.evaluate(() => window.__server.pendingAsk.arg.turnKey)).toBe(first.turnKey);
    await answer(page, 'Three orders.', views);
    await expect(page.locator('.turn-answer')).toHaveText('Three orders.');
    await expect(page.locator('.answer.error')).toHaveCount(0);
  });
}

test('a question the same words cannot answer says why and offers no Try again', async ({page}) => {
  // The reason itself says what to change, and Try again under it asked the very words it had just turned down.
  const words = "I couldn't find a way to answer that from your sheets. Try asking again with the column names as they appear in the sheet.";
  await openSidebar(page, orders);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').fill('which are good');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await page.evaluate(({conversation, reply}) => window.__server.pendingAsk.ok({reply, conversationId: conversation, history: [],
    traces: [{jobId: 'job-1', question: 'which are good', status: 'error', check: null, analysis: null, execution: null, views: []}]}),
  {conversation, reply: words});
  await expect(page.locator('.answer.error')).toHaveText(words);
  await expect(page.locator('.turn-action')).toHaveCount(0);
  await expect(page.locator('#question')).toHaveValue('which are good');          // to be reworded where it is typed
  // and it leaves alone what was typed meanwhile
  await ask(page, 'which are the good ones');
  await asked(page);
  await page.locator('#question').fill('my draft');
  await page.evaluate(({conversation, reply}) => window.__server.pendingAsk.ok({reply, conversationId: conversation, history: [],
    traces: [{jobId: 'job-2', question: 'which are the good ones', status: 'error', check: null, analysis: null, execution: null, views: []}]}),
  {conversation, reply: words});
  await expect(page.locator('.answer.error')).toHaveCount(2);
  await expect(page.locator('#question')).toHaveValue('my draft');
});

// Apps Script ends a call at its own time limit, and a connection can drop, while the turn runs on: the sidebar said the
// question had failed, and its answer was kept without it (2026-12-24).
test.describe('a question whose request is cut while it runs', () => {
  // The question asked and its turn begun; -> its live trace's path.
  async function running(page) {
    await openSidebar(page, orders);
    await expect(page.locator('#newConversation')).toBeEnabled();
    await ask(page, 'total amount');
    const turn = 'runs/sheet-user/' + (await asked(page)).turnId;
    await expect.poll(() => page.evaluate(() => window.__rtdb.paths())).toContain('value:' + turn + '/error');
    return turn;
  }
  const says = (page, path, value) => page.evaluate(([path, value]) => window.__rtdb.value(path, value), [path, value]);
  const cut = page => page.evaluate(() => window.__server.pendingAsk.fail({name: 'ScriptError', message: 'Exceeded maximum execution time'}));

  test('gets its answer from the live trace', async ({page}) => {
    const turn = await running(page);
    await says(page, turn + '/status', 'running');
    await cut(page);
    await page.waitForTimeout(300);
    await expect(page.locator('#liveTurn')).toHaveCount(1);
    await expect(page.locator('.answer.error')).toHaveCount(0);
    await says(page, turn + '/reply', 'Total sales are US$1,860.');
    await says(page, turn + '/conversation_id', conversation);
    await says(page, turn + '/status', 'done');
    await expect(page.locator('.turn-answer')).toHaveText('Total sales are US$1,860.');
    await expect(page.locator('.answer.error')).toHaveCount(0);
  });

  test('gets the reason it failed from there', async ({page}) => {
    const turn = await running(page);
    await says(page, turn + '/status', 'running');
    await cut(page);
    await says(page, turn + '/error', 'Prereasoner is busy; try again shortly');
    await says(page, turn + '/status', 'error');
    await expect(page.locator('.answer.error')).toHaveText('Prereasoner is busy right now. Please try again shortly.');
  });

  test('is given up after four minutes without a sign of life', async ({page}) => {
    await page.clock.install();
    const turn = await running(page);
    await says(page, turn + '/status', 'running');
    await cut(page);
    await page.clock.fastForward(200000);
    await expect(page.locator('#liveTurn')).toHaveCount(1);
    await page.clock.fastForward(41000);
    await expect(page.locator('.answer.error')).toHaveText('That took too long. Please try again.');
    await expect(page.locator('.turn-failure .turn-action')).toBeVisible();
  });

  test('has failed at once where its turn never began', async ({page}) => {
    await running(page);
    await cut(page);
    await expect(page.locator('.answer.error')).toHaveText('That took too long. Please try again.', {timeout: 2000});
  });
});

// Google answered nothing to one read of the saved chat, no error either: the sidebar stayed at "Preparing your sheets…",
// a question asked meanwhile waited with it, and only closing the sidebar ended it (2026-12-30).
test.describe('a call Google never answers', () => {
  const kept = {conversationId: conversation, sourceHash: '', state: {client: 'google-sheets-addon', version: 2,
    turns: [{question: 'total amount', reply: '1,860', steps: [], asks: []}], history: []}};

  for (const [name, options] of [['restorePrereasonerSheetConversation', {}], ['getSidebarContext', {}], ['getWorkbookTab', {after: 120000}]]) {
    test(`is made once more when it only reads: ${name}`, async ({page}) => {
      await page.clock.install();
      await openSidebar(page, orders, {}, {restored: kept, loseOnce: {[name]: true}});
      await expect.poll(async () => (await calls(page, name)).length).toBe(1);
      await page.clock.fastForward((options.after || 20000) - 2000);
      expect((await calls(page, name)).length).toBe(1);
      await expect(page.locator('#syncStatus')).toHaveText('Syncing…');
      await page.clock.fastForward(3000);
      await expect(page.locator('#syncStatus')).toHaveText(/^Synced/);
      await expect(page.locator('.turn.user')).toHaveText('total amount');
      expect((await calls(page, name)).length).toBe(2);
      await ask(page, 'and the number of orders');
      expect((await asked(page)).question).toBe('and the number of orders');
    });
  }

  test('is not made again once it has answered', async ({page}) => {
    await page.clock.install();
    await openSidebar(page, orders, {}, {restored: kept});
    await expect(page.locator('#syncStatus')).toHaveText(/^Synced/);
    await page.clock.fastForward(130000);
    for (const name of ['restorePrereasonerSheetConversation', 'getSidebarContext', 'getWorkbookTab', 'savePrereasonerSheetConversation']) {
      expect((await calls(page, name)).length, name).toBe(1);
    }
  });

  test('clears the chat the second time for New chat', async ({page}) => {
    await page.clock.install();
    await openSidebar(page, orders, {}, {restored: kept, loseOnce: {clearPrereasonerSheetConversation: true}});
    await expect(page.locator('#syncStatus')).toHaveText(/^Synced/);
    await page.locator('#newConversation').click();
    await expect.poll(async () => (await calls(page, 'clearPrereasonerSheetConversation')).length).toBe(1);
    await page.clock.fastForward(21000);
    await expect(page.locator('.turn.user')).toHaveCount(0);
    expect((await calls(page, 'clearPrereasonerSheetConversation')).length).toBe(2);
  });

  // A question runs once: the engine is asked, and the turn kept, for each time it is sent.
  test('takes a question\'s answer from its trace, and never sends the question twice', async ({page}) => {
    await page.clock.install();
    await openSidebar(page, orders);
    await expect(page.locator('#newConversation')).toBeEnabled();
    await ask(page, 'total amount');
    const turn = 'runs/sheet-user/' + (await asked(page)).turnId;
    await expect.poll(() => page.evaluate(() => window.__rtdb.paths())).toContain('value:' + turn + '/error');
    const says = (path, value) => page.evaluate(([path, value]) => window.__rtdb.value(path, value), [path, value]);
    await says(turn + '/status', 'running');
    await says(turn + '/reply', 'Total sales are US$1,860.');
    await says(turn + '/conversation_id', conversation);
    await says(turn + '/status', 'done');
    await page.clock.fastForward(19000);
    await expect(page.locator('#liveTurn')).toHaveCount(1);
    await page.clock.fastForward(2000);
    await expect(page.locator('#liveTurn')).toHaveCount(0);
    await expect(page.locator('.turn-answer')).toHaveText('Total sales are US$1,860.');
    expect((await calls(page, 'askPrereasoner')).length).toBe(1);
  });

  test('ends a retry, which leaves the answer and its Retry', async ({page}) => {
    await page.clock.install();
    await openSidebar(page, orders);
    await expect(page.locator('#newConversation')).toBeEnabled();
    await ask(page, 'total amount');
    await asked(page);
    await page.evaluate(conversation => {
      window.__server.workbookOptions.loseOnce = {askPrereasoner: true};
      window.__server.pendingAsk.ok({reply: '2', conversationId: conversation, history: [], traces: [{jobId: 'job-1',
        question: 'total amount', check: {state: 'erred', level: 'very_likely_wrong', confidence: 0.31, reason: 'Very likely wrong.'}, views: []}]});
    }, conversation);
    const mark = page.locator('.turn-check');
    await expect.poll(async () => (await calls(page, 'askPrereasoner')).length).toBe(2);
    await page.clock.fastForward(259000);
    await expect(mark).toHaveClass(/check-retrying/);
    await page.clock.fastForward(2000);
    await expect(mark).not.toHaveClass(/check-retrying/);
    await expect(page.locator('.turn-answer')).toContainText('2');
    await mark.locator('summary').click();
    await expect(mark.locator('.checkretry')).toBeVisible();
    expect((await calls(page, 'askPrereasoner')).length).toBe(2);
  });

  test('ends a question that never began with Try again', async ({page}) => {
    await page.clock.install();
    await openSidebar(page, orders);
    await expect(page.locator('#newConversation')).toBeEnabled();
    await ask(page, 'total amount');
    await asked(page);
    await page.clock.fastForward(239000);
    await expect(page.locator('#liveTurn')).toHaveCount(1);
    await page.clock.fastForward(2000);
    await page.clock.fastForward(21000);
    await expect(page.locator('.answer.error')).toHaveText('The analysis is taking longer than expected. You can try again.');
    await expect(page.locator('.turn-failure .turn-action')).toBeVisible();
    expect((await calls(page, 'askPrereasoner')).length).toBe(1);
  });
});

test('the send button works while the sidebar opens, as the Enter key does', async ({page}) => {
  await openSidebar(page, orders, {}, {delays: {getSidebarContext: 1500, restorePrereasonerSheetConversation: 1500}});
  await page.waitForFunction(() => window.__calls.some(call => call.name === 'getSidebarContext'));   // the read it must not wait for begins here
  await page.locator('#question').fill('total amount');
  await page.locator('#send').click({timeout: 1000});
  await expect(page.locator('#liveTurn .turn.user')).toHaveText('total amount');
  expect((await asked(page)).question).toBe('total amount');
});

test.describe('a click on the sync status of a sheet slow to read', () => {
  // A sheet whose read takes 15 s or more keeps that read for the questions after it.
  async function slow(page) {
    await page.clock.install();
    await openSidebar(page, orders, {}, {delays: {getSidebarContext: 20000}});
    await expect(page.locator('#thread .loading')).toContainText('Reading 1 tab…');
    await page.clock.fastForward(21000);
    await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
    await ask(page, 'total amount');
    await asked(page);
    await answer(page, 'Total sales are **US$1,860**.', views);
    await expect(page.locator('.turn-answer')).toContainText('US$1,860');
    expect(await calls(page, 'getWorkbookPlan')).toEqual([]);
    await page.evaluate(() => { window.__server.rows = window.__server.rows.concat([['Spain', 100]]); window.__server.syncHash = 'b'.repeat(64); });
  }
  const uploaded = async page => (await calls(page, 'syncPrereasonerConversation')).map(sync => sync.arg.tables[0].data.includes('Spain'));

  test('is waited for by the question asked meanwhile', async ({page}) => {
    // The question was answered on the cells of before the click.
    await slow(page);
    await page.evaluate(() => { window.__server.workbookOptions.delays = {getWorkbookPlan: 20000}; });
    await page.locator('#syncStatus').click();
    await expect(page.locator('#syncStatus')).toHaveText('Syncing…');
    await ask(page, 'and in Spain?');
    await expect(page.locator('#liveTurn .statusline')).toContainText('Reading the sheet…');
    await page.clock.fastForward(21000);
    expect((await asked(page)).sourceHash).toBe('b'.repeat(64));
    expect(await uploaded(page)).toEqual([false, true]);
    expect(await calls(page, 'getWorkbookPlan')).toHaveLength(1);
  });

  test('that failed leaves the next question to read the sheet again', async ({page}) => {
    await slow(page);
    await page.evaluate(() => { window.__server.workbookOptions.failOnce = {getWorkbookPlan: 'Exception: Service Spreadsheets timed out'}; });
    await page.locator('#syncStatus').click();
    await expect(page.locator('#thread .answer.error')).toHaveText('That took too long. Please try again.');
    await ask(page, 'and in Spain?');
    expect((await asked(page)).sourceHash).toBe('b'.repeat(64));
    expect(await uploaded(page)).toEqual([false, true]);
  });
});

test('New chat pressed while a click on the sync status reads the sheet makes one chat', async ({page}) => {
  // The sheet went twice, to two new chats.
  const saved = {client: 'google-sheets-addon', version: 2, turns: [{question: 'q', reply: 'a', steps: [], asks: []}], history: []};
  await openSidebar(page, orders, {}, {restored: {conversationId: conversation, state: saved}, delays: {getWorkbookPlan: 500}});
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  await expect(page.locator('#syncStatus')).toHaveText('Synced just now');
  await page.evaluate(() => { window.__server.holdUpload = true; window.__server.rows = window.__server.rows.concat([['Spain', 100]]); });
  await page.locator('#syncStatus').click();
  await page.locator('#newConversation').click();
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(2);
  await page.waitForTimeout(800);                                                       // the clicked read has ended
  expect((await calls(page, 'syncPrereasonerConversation')).length).toBe(2);
  await page.evaluate(() => { window.__server.holdUpload = false; window.__server.releaseUpload(); });
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).map(sync => sync.arg.conversationId))
    .toEqual([conversation, null, 'c_0123456789abcdef0123456789abcdef']);              // the sheet as read since, to the same new chat
});

test('a sheet whose unsent change is undone is synced again', async ({page}) => {
  // It stayed "Not synced" although the chat held it.
  await openSidebar(page, orders);
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.evaluate(() => { window.__before = window.__server.rows; window.__server.rows = window.__before.concat([['Spain', 100]]);
    window.__server.workbookOptions.failOnce = {syncPrereasonerConversation: 'Prereasoner: request failed.'}; });
  await ask(page, 'total amount');
  await expect(page.locator('.answer.error')).toBeVisible();
  await expect(page.locator('#syncStatus')).toHaveText('Not synced');
  await page.evaluate(() => { window.__server.rows = window.__before; });
  await ask(page, 'and in France?');
  await asked(page);
  await answer(page, 'Total sales in France are US$1,240.', views);
  await expect(page.locator('#syncStatus')).toHaveText('Synced just now');
  expect((await calls(page, 'syncPrereasonerConversation')).length).toBe(2);
});

test('a sheet that could not be read offers to read it again', async ({page}) => {
  await openSidebar(page, orders, {}, {failOnce: {getSidebarContext: 'Exception: This spreadsheet needs a header row and at least one data row.'}});
  await expect(page.locator('.empty.sheet-error')).toHaveText('This spreadsheet needs a header row and at least one data row.');
  await page.locator('#thread .turn-action').click();
  await expect(page.locator('.empty.sheet-error')).toHaveCount(0);
  await expect(page.locator('#suggestions .starter-question')).toHaveCount(3);
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  await expect(page.locator('#thread')).toHaveText('');
});

test('a New chat that fails is said under the chat, and is no turn of it', async ({page}) => {
  const saved = {client: 'google-sheets-addon', version: 2, history: [], turns: [{question: 'q', reply: 'a', steps: [], asks: []},
    {question: '', error: 'Prereasoner is busy.'}]};                // a failed New chat, saved as a turn by an earlier sidebar
  await openSidebar(page, orders, {clearPrereasonerSheetConversation: 'NetworkError: Connection failure due to HTTP 0'},
    {restored: {conversationId: conversation, state: saved}});
  await expect(page.locator('.turn.user')).toHaveText(['q']);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#newConversation').click();
  await expect(page.locator('#thread .answer.error')).toHaveText('Prereasoner could not be reached. Check your connection, then try again.');
  await expect(page.locator('.turn-pair')).toHaveCount(1);
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect(page.locator('#thread .answer.error')).toHaveCount(0);
});

test('the Enter that accepts a word being composed sends nothing', async ({page}) => {
  // Japanese, Chinese and Korean are typed through an input method, whose Enter accepts the word: it sent the half
  // question typed so far (2026-12-24). Chrome marks that key press as composing; Safari gives it the key code 229.
  await openSidebar(page, orders);
  await expect(page.locator('#suggestions .starter-question')).toHaveCount(3);
  await page.locator('#question').fill('売上の合');
  await page.locator('#question').dispatchEvent('keydown', {key: 'Enter', isComposing: true});
  await page.locator('#question').evaluate(field => field.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', keyCode: 229, bubbles: true, cancelable: true})));
  await expect(page.locator('.turn.user')).toHaveCount(0);
  await expect(page.locator('#question')).toHaveValue('売上の合');
  await page.locator('#question').press('Enter');
  await expect(page.locator('.turn.user')).toHaveText('売上の合');
});

test('neither the end of a read nor an answer takes the keyboard from the sheet', async ({page}) => {
  // The question box took the focus when the reading ended and after every answer, seconds or minutes later, from the
  // cell the person had gone back to (2026-12-24).
  await page.clock.install();
  await openSidebar(page, orders, {}, {delays: {getSidebarContext: 20000}});
  await expect(page.locator('#question')).toBeFocused();
  const leave = () => page.evaluate(() => { document.hasFocus = () => false; document.activeElement.blur(); });
  await leave();                                                    // back to the sheet, which is another frame
  await page.clock.fastForward(21000);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await expect(page.locator('#question')).not.toBeFocused();
  await page.evaluate(() => { document.hasFocus = () => true; });
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await leave();
  await answer(page, 'Total sales are **US$1,860**.', views);
  await expect(page.locator('.turn-answer')).toHaveText('Total sales are US$1,860.');
  await expect(page.locator('#send')).toBeEnabled();
  await expect(page.locator('#question')).not.toBeFocused();
});

test('one left edge and one right edge, and a header that stays in place', async ({page}) => {
  // Google insets the page 16 px in its own panel, and the page added 16 px more: the header, the chat and the composer
  // stood on three different lines, with loose gaps around them (the owner's marked screenshot, 2026-12-24).
  await page.setViewportSize({width: 300, height: 480});
  await openSidebar(page, orders);
  await expect(page.locator('#suggestions .starter-question')).toHaveCount(3);
  const box = selector => page.locator(selector).last().boundingBox();
  const spans = async selector => { const at = await box(selector); expect([selector, at.x, at.x + at.width]).toEqual([selector, 0, 300]); return at; };
  await spans('#suggestions .starter-question');
  const composer = await spans('#composer');
  expect(composer.y + composer.height).toBe(480);
  // The header comes with the first question, before its answer, and nothing under it moves when the answer comes.
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await expect(page.locator('#topline')).toBeVisible();
  const header = await spans('#topline'), asked = await box('.turn.user .msg');
  expect(header.y).toBe(0);
  expect(asked.x + asked.width).toBe(300);
  await answer(page, 'Total sales are **US$1,860**.', views);
  await expect(page.locator('#send')).toBeEnabled();
  expect((await box('.turn.user .msg')).y).toBe(asked.y);
  // It stays there while a long chat scrolls under it.
  for (const question of ['and in France?', 'and in Germany?', 'and in Spain?', 'and in Italy?']) {
    await page.locator('#question').fill(question);
    await page.locator('#question').press('Enter');
    await expect.poll(() => page.evaluate(() => window.__server.pendingAsk && window.__server.pendingAsk.arg.question)).toBe(question);
    await answer(page, 'Total sales are **US$1,860**.', views);
    await expect(page.locator('.turn-answer')).toHaveCount(await page.locator('.turn.user').count());
  }
  const scroll = page.locator('#scroll');
  expect(await scroll.evaluate(element => element.scrollHeight > element.clientHeight)).toBe(true);
  expect((await box('#topline')).y).toBe(0);
  expect((await box('#newConversation')).x).toBe(0);
  // The turns keep their space from each other, and no text runs under the scroll bar's edge.
  const [above, below] = await page.locator('.turn-pair').evaluateAll(turns => turns.slice(0, 2).map(turn => turn.getBoundingClientRect().toJSON()));
  expect(below.top - above.bottom).toBe(24);
  expect(await scroll.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true);
});

test('the composer grows with a long question', async ({page}) => {
  await page.setViewportSize({width: 300, height: 480});
  await openSidebar(page, orders);
  const field = page.locator('#question');
  const height = () => field.evaluate(element => element.clientHeight);
  expect(await height()).toBe(36);
  await field.fill('Compare the revenue of each product in the north with the south, leave out returns, and tell me which one changed most');
  expect(await height()).toBeGreaterThan(60);
  expect(await field.evaluate(element => element.scrollHeight <= element.clientHeight)).toBe(true);
  await field.fill('line\n'.repeat(20));
  expect(await height()).toBe(120);                                 // then it scrolls
  await field.fill('');
  expect(await height()).toBe(36);
});

test('steps the person closed while a question runs stay closed when the next step comes', async ({page}) => {
  await openSidebar(page, orders);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').fill('total in France');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  const turn = 'runs/sheet-user/' + await page.evaluate(() => window.__server.pendingAsk.arg.turnId);
  await page.evaluate(path => window.__rtdb.child(path + '/calls', '0', {jobId: 'job-1', question: 'total in France'}), turn);
  await page.evaluate(view => window.__rtdb.child('runs/sheet-user/job-1/views', '0', view), views[0]);
  await expect(page.locator('#liveTurn .steplink')).toBeVisible();
  await page.locator('#liveTurn .reasoning-header').click();
  await expect(page.locator('#liveTurn .steplink')).toBeHidden();
  await page.evaluate(view => window.__rtdb.child('runs/sheet-user/job-1/views', '1', view), views[1]);
  await expect(page.locator('#liveTurn .steplink')).toHaveCount(2);
  await expect(page.locator('#liveTurn .steplink').first()).toBeHidden();
});

test('an answer that lists rows is a table, and its mark opens under it', async ({page}) => {
  const reply = '- Product: Lamp; Region: North; sum: 1,200\n- Product: Chair; Region: South; sum: Not recorded';
  const check = {state: 'warned', level: 'likely_wrong', confidence: 0.48, reason: 'I read this as “the sum of Units”, 48% sure.'};
  await openSidebar(page, orders);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').fill('units by product and region');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await page.evaluate(({conversation, reply, check, views}) => window.__server.pendingAsk.ok({reply, conversationId: conversation,
    history: [], traces: [{jobId: 'job-1', question: 'units by product and region', check, views}]}), {conversation, reply, check, views});
  await expect(page.locator('.turn-answer th')).toHaveText(['Product', 'Region', 'Sum']);
  await expect(page.locator('.turn-answer tbody tr')).toHaveText(['LampNorth1,200', 'ChairSouthNot recorded']);
  // Opening the mark leaves the answer where it was; the reason opened above it and pushed it down.
  const table = await page.locator('.turn-answer table').boundingBox();
  await page.locator('.checkmark').click();
  await expect(page.locator('.checkreason')).toBeVisible();
  expect((await page.locator('.turn-answer table').boundingBox()).y).toBe(table.y);
  expect((await page.locator('.checkbody').boundingBox()).y).toBeGreaterThanOrEqual(table.y + table.height);
});

test('a long column name does not cut the figures under it off at the edge', async ({page}) => {
  // The name stood on one line, so its column ran past the panel and 9.73 showed as 9.7 (the web app, 2026-12-30).
  const reply = ['Birch Ltd|9.73', 'Cedar Co|1.88', 'Elm GmbH|1,234,011.89 USD'].map(row => row.split('|'))
    .map(([customer, sum]) => '- Customer: ' + customer + '; total Method \u2192 Commission % of Amount: ' + sum).join('\n');
  await page.setViewportSize({width: 300, height: 480});
  await openSidebar(page, orders);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').fill('commission for each customer');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await answer(page, reply, views);
  await expect(page.locator('.turn-answer td.figure')).toHaveText(['9.73', '1.88', '1,234,011.89 USD']);
  const frame = page.locator('.answer-table');
  expect(await frame.evaluate(element => element.scrollWidth - element.clientWidth)).toBe(0);
  // A figure still stands on one line.
  expect(await page.locator('.turn-answer td.figure').evaluateAll(cells => cells.map(cell => {
    const text = document.createRange(); text.selectNodeContents(cell); return text.getClientRects().length; }))).toEqual([1, 1, 1]);
});

test('a stylesheet that never comes does not keep the sidebar closed', async ({page}) => {
  await openSidebar(page, orders);
  const shell = require('fs').readFileSync('sheets-addon/Sidebar.html', 'utf8').replace(/<link rel="stylesheet"[^>]*>/g, '')
    .replace('<?!= reasonBase ?>', JSON.stringify('https://chat.prereasoner.com/reason/'));
  await page.route(SIDEBAR_URL, route => route.fulfill({contentType: 'text/html; charset=utf-8', body: shell}));
  await page.route('https://chat.prereasoner.com/office/sheets/sidebar.css', () => {});
  await page.clock.install();
  await page.goto(SIDEBAR_URL, {waitUntil: 'commit'});
  await expect(async () => {
    await page.clock.runFor(1000);
    await expect(page.locator('#suggestions .starter-question')).toHaveCount(3, {timeout: 200});
  }).toPass({timeout: 15000});
});

test('the sidebar opens styled, under a published shell that loads no stylesheet', async ({page}) => {
  // The page's markup was put in place before its stylesheets had come: bare text and buttons, then a jump into the
  // layout (2026-12-24). The shell of a published script version loads none of them.
  await openSidebar(page, orders);
  const shell = require('fs').readFileSync('sheets-addon/Sidebar.html', 'utf8').replace(/<link rel="stylesheet"[^>]*>/g, '')
    .replace('<?!= reasonBase ?>', JSON.stringify('https://chat.prereasoner.com/reason/'));
  await page.route(SIDEBAR_URL, route => route.fulfill({contentType: 'text/html; charset=utf-8', body: shell}));
  await page.route('https://chat.prereasoner.com/**/*.css', async route => { await new Promise(done => setTimeout(done, 700)); await route.fallback(); });
  await page.addInitScript(() => {
    new MutationObserver(() => {
      if (!document.getElementById('scroll') || window.__first) return;
      window.__first = {composer: getComputedStyle(document.getElementById('composer')).display, sheets: document.styleSheets.length};
    }).observe(document, {childList: true, subtree: true});
  });
  await page.goto(SIDEBAR_URL);
  await page.locator('#question').fill('my draft');                 // typed in the shell, before the page
  await expect(page.locator('#suggestions .starter-question')).toHaveCount(3);
  expect(await page.evaluate(() => window.__first)).toEqual({composer: 'flex', sheets: 3});
  await expect(page.locator('#question')).toHaveValue('my draft');
  await expect(page.locator('#question')).toBeFocused();
});

test('an answer very likely wrong is shown at once and replaced in place by its background retry', async ({page}) => {
  const erred = {state: 'erred', level: 'very_likely_wrong', confidence: 0.31, reason: 'This answer is very likely wrong. I read this as “the count of country”, 31% sure.'};
  const retried = {state: 'retried', level: 'likely_correct', confidence: null, reason: 'Retried: Gemini 4 Neon wrote this query. Adds amount over every order.',
    retry: {sql: 'SELECT SUM("amount") FROM "Orders"'}};
  const asked = () => page.evaluate(() => window.__calls.filter(call => call.name === 'askPrereasoner').map(call => call.arg));
  // the stub records a call at once and holds it as pendingAsk 10 ms later: wait for it before answering it
  const pending = () => expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  const reply = async (text, check, question) => { await pending(); await page.evaluate(({conversation, text, check, question, views}) => {
    const waiting = window.__server.pendingAsk;
    window.__server.pendingAsk = null;
    waiting.ok({reply: text, conversationId: conversation,
      history: [{role: 'user', content: waiting.arg.question}, {role: 'assistant', content: text}],
      traces: [{jobId: 'job-1', question, check, views}]});
  }, {conversation, text, check, question, views}); };
  await openSidebar(page, orders);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await page.locator('#question').fill('total amount');
  await page.locator('#question').press('Enter');
  await expect.poll(() => page.evaluate(() => Boolean(window.__server.pendingAsk))).toBe(true);
  await reply('2', erred, 'total amount');
  // the answer and its mark at once; the retry is out, the icon loads, and the composer is open
  const first = page.locator('.turn-pair').first();
  await expect(first.locator('.turn-answer')).toContainText('2');
  await expect(first.locator('.turn-check')).toHaveClass(/check-very_likely_wrong check-retrying/);
  await expect(page.locator('#send')).toBeEnabled();
  await expect.poll(async () => (await asked()).length).toBe(2);
  const owed = (await asked())[1];
  expect(owed.retry).toBe(true);
  expect(owed.question).toBe('total amount');
  expect(owed.history).toEqual([]);
  expect(owed.turnId).toBeUndefined();
  // the retry comes back: its answer takes the turn's place, the mark keeps what the first answer was
  await reply('1,860', retried, 'total amount');
  await expect(first.locator('.turn-answer')).toContainText('1,860');
  await expect(first.locator('.turn-check')).toHaveClass(/check-likely_correct/);
  await expect(first.locator('.turn-check')).not.toHaveClass(/check-retrying/);
  await first.locator('.turn-check summary').click();
  await expect(first.locator('.checkfirst p')).toHaveText(['First answer: 2', /^This answer is very likely wrong\./]);
  await expect(first.locator('.checksql')).toContainText('SELECT SUM("amount") FROM "Orders"');
  await page.waitForTimeout(300);
  expect((await asked()).length).toBe(2);                    // the owed retry is asked once
  // what is saved and what the next question is asked with hold the retry's answer, and no retry still out
  const saved = (await calls(page, 'savePrereasonerSheetConversation')).pop().arg.state;
  expect(saved.turns[0].reply).toBe('1,860');
  expect('retrying' in saved.turns[0]).toBe(false);
  expect(saved.history[1]).toEqual({role: 'assistant', content: '1,860'});
  // the mark's Retry asks again in place, and the composer stays open for it
  await first.locator('.checkretry').click();
  await expect(first.locator('.turn-check')).toHaveClass(/check-retrying/);
  await expect(page.locator('#send')).toBeEnabled();
  await expect.poll(async () => (await asked()).length).toBe(3);
  expect((await asked())[2].retry).toBe(true);
  await pending();
  await page.evaluate(() => window.__server.pendingAsk.fail({name: 'ScriptError', message: 'Prereasoner is busy.'}));
  await expect(first.locator('.turn-check')).not.toHaveClass(/check-retrying/);
  await expect(first.locator('.turn-answer')).toContainText('1,860');
});

// A client that reads a live sheet asks on the store's copy only while it is the live sheet (the review, 2026-12-17). The
// web page uploaded the person's own edit over the conversation; the sidebar, whose live sheet did not change, still
// named the copy it had synced. The store refuses that copy (Code.js answers sourceChanged on the chat's 409), and the
// sidebar uploads its live sheet and asks on it: the answer reads the sheet the person is looking at.
test('a question after the web page uploaded its own edit is answered on the live sheet', async ({page}) => {
  await openSidebar(page, orders);
  await expect(page.locator('#newConversation')).toBeEnabled();
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(1);
  const asked = () => page.evaluate(() => window.__server.pendingAsk && window.__server.pendingAsk.arg);
  await page.locator('#question').fill('What are total sales?');
  await page.locator('#question').press('Enter');
  await expect.poll(async () => (await asked()) && (await asked()).sourceHash).toBe('a'.repeat(64));
  await answer(page, 'Total sales are **US$1,860**.', views);
  await expect(page.locator('.turn-answer').last()).toHaveText('Total sales are US$1,860.');
  // the web page's upload: the store now holds the page's edited copy, and the next sync answers its own hash
  await page.evaluate(() => { window.__server.syncHash = 'c'.repeat(64); });
  await page.locator('#question').fill('What are total sales in France?');
  await page.locator('#question').press('Enter');
  await expect.poll(async () => (await calls(page, 'askPrereasoner')).length).toBe(2);
  expect((await calls(page, 'askPrereasoner'))[1].arg.sourceHash).toBe('a'.repeat(64));   // the copy the sidebar synced
  await page.evaluate(() => window.__server.pendingAsk.ok({sourceChanged: true}));
  await expect.poll(async () => (await calls(page, 'syncPrereasonerConversation')).length).toBe(2);
  const [atOpen, again] = await calls(page, 'syncPrereasonerConversation');
  expect(again.arg.tables).toEqual(atOpen.arg.tables);       // the live sheet, read again and uploaded
  await expect.poll(async () => (await calls(page, 'askPrereasoner')).length).toBe(3);
  expect((await calls(page, 'askPrereasoner'))[2].arg.sourceHash).toBe('c'.repeat(64));   // asked on the live sheet
  await answer(page, 'Total sales in France are **US$1,240**.', views);
  await expect(page.locator('.turn-answer').last()).toHaveText('Total sales in France are US$1,240.');
});

// A turn sent again (the stored sheet replaced since, or the chat deleted elsewhere) is a trace of its own: the chat
// service ends the refused request's trace with an error, and a request sent again under its id finished from that
// trace, a late event of the request it replaced read as its own (the 2026-12-15 review). Every first refusal times
// every second outcome: answered, failed with its trace's late answer, failed with no trace.
for (const first of ['sheet replaced', 'chat deleted']) {
  for (const second of ['answered', 'late trace', 'no trace']) {
    test(`a turn sent again after ${first} listens to its own trace only: ${second}`, async ({page}) => {
      await openSidebar(page, orders);
      await expect(page.locator('#newConversation')).toBeEnabled();
      await page.locator('#question').fill('What are total sales in France?');
      await page.locator('#question').press('Enter');
      const waiting = () => page.evaluate(() => window.__server.pendingAsk && window.__server.pendingAsk.arg.turnId);
      await expect.poll(async () => (await calls(page, 'askPrereasoner')).length).toBe(1);
      const before = (await calls(page, 'askPrereasoner'))[0].arg.turnId;
      await expect.poll(waiting).toBe(before);
      const turn = id => 'runs/sheet-user/' + id;
      await page.evaluate(path => { window.__rtdb.value(path + '/status', 'running'); window.__rtdb.value(path + '/status', 'error'); }, turn(before));
      await page.evaluate(refusal => refusal === 'sheet replaced' ? window.__server.pendingAsk.ok({sourceChanged: true})
        : window.__server.pendingAsk.fail({name: 'ScriptError', message: 'Conversation not found'}), first);
      await expect.poll(async () => (await calls(page, 'askPrereasoner')).length).toBe(2);
      const after = (await calls(page, 'askPrereasoner'))[1].arg.turnId;
      expect(after).not.toBe(before);
      await expect.poll(waiting).toBe(after);
      // the request it replaced writes on: never this turn's
      await page.evaluate(path => { window.__rtdb.value(path + '/reply', 'a retired attempt'); window.__rtdb.value(path + '/status', 'done'); }, turn(before));
      if (second === 'answered') {
        await answer(page, 'Total sales in France are **US$1,240**.', views);
        await expect(page.locator('.turn-answer')).toHaveText('Total sales in France are US$1,240.');
      } else {
        if (second === 'late trace') {
          await page.evaluate(path => { window.__rtdb.value(path + '/status', 'running'); window.__rtdb.value(path + '/reply', 'late success');
            window.__rtdb.value(path + '/status', 'done'); }, turn(after));
        }
        await page.evaluate(() => window.__server.pendingAsk.fail({name: 'ScriptError', message: 'Exceeded maximum execution time'}));
        if (second === 'late trace') await expect(page.locator('.turn-answer')).toHaveText('late success');
        else await expect(page.locator('#thread')).toContainText('That took too long. Please try again.');
      }
      await expect(page.locator('#thread')).not.toContainText('a retired attempt');
    });
  }
}

test('previous conversations: each question once, when it was asked, and a link to its page beside the sheet', async ({page}) => {
  await page.setViewportSize({width: 360, height: 300});
  const long = 'Compare the sales of every product by country, by month and by salesperson, and say which of them fell the most';
  await openPrevious(page, {conversations: [
    {id: conversation, question: '<b>Total</b> in France? <!--<script>', ts: '2026-09-24T10:15:00Z'},
    {id: 'c_' + '1'.repeat(32), question: long, ts: null}, {id: 'not a conversation', question: 'Never shown'}]});
  const items = page.locator('.history-item');
  await expect(items).toHaveCount(2);
  await expect(items.first().locator('.history-question')).toHaveText('<b>Total</b> in France? <!--<script>');
  // The time stood as the server writes it, "2026-09-24T10:15:00Z" (2026-12-24).
  await expect(items.first().locator('.history-time')).toHaveText(/24/);
  await expect(page.locator('body')).not.toContainText(/\dT\d|GMT/);
  await expect(items.first()).toHaveAttribute('href', 'https://chat.prereasoner.com/reason/' + conversation);
  await expect(items.first()).toHaveAttribute('target', '_blank');
  await expect(items.last().locator('.history-question')).toHaveText(long);
  // Google's window names itself: the page said "Previous conversations" a second time under it.
  await expect(page.locator('body')).not.toContainText('Previous conversations');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
});

test('previous conversations: none yet, or why they could not be read', async ({page}) => {
  await openPrevious(page, {conversations: []});
  await expect(page.locator('#list')).toHaveText('Your previous conversations will appear here.');
  await page.unrouteAll();
  await openPrevious(page, {conversations: [], error: 'Exception: Prereasoner: request failed.'});
  await expect(page.locator('#list .answer.error')).toHaveText('Something went wrong. Please try again in a moment.');
});
