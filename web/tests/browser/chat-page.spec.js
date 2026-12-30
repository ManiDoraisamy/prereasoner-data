const {test, expect} = require('./fixtures.js');
const {conversation, orders, book, view, reply, keptTurn, later, openChat, sent, trace, turn, failure, button, account, answers, follow} = require('./chat-page-harness.js');

// The chat page (reason.html), driven as a person drives it, when something goes wrong: each defect the 2026-12-24 review
// of it traced. The answers, the workbook and the edits are release-flow.spec.js's.
const NOT_NOW = "Prereasoner couldn't answer that right now. Please ask again in a moment.";

test('a question the service refuses is a failure in words, and Try again asks it in its own place', async ({page}) => {
  // The refusal stood as the answer, a warning sign before it, saved as one, with no way to ask again.
  const chat = await openChat(page);
  const first = await sent(chat);
  first.answer({error: 'assistant processing is unavailable for this request'}, 503);
  await expect(failure(page)).toHaveText('Something went wrong. Please try again in a moment.');
  await expect(page.locator('.turn-answer')).toHaveCount(0);
  await button(page, 'Try again').click();
  const second = await sent(chat, 2);
  expect(second.body.message).toBe('total amount');
  expect(second.body.turnKey).toBe(first.body.turnKey);
  expect(second.body.turnId).not.toBe(first.body.turnId);
  second.answer(reply('Your total is 180.'));
  await answers(page, 'Your total is 180.');
  await expect(page.locator('.turn-pair')).toHaveCount(1);
});

for (const way of ['the reply', 'the live trace alone']) {
  test(`a question whose engine call failed is a failure, as the server keeps it: by ${way}`, async ({page}) => {
    const chat = await openChat(page);
    const first = await sent(chat);
    if (way === 'the reply') {
      first.answer({reply: NOT_NOW, conversation_id: conversation, history: [{role: 'user', content: 'total amount'}, {role: 'assistant', content: NOT_NOW}],
        traces: [{jobId: 'job-1', question: 'the total', engine: {status: 'error', error: 'internal server error'}}]});
    } else {
      await trace(page, first.body.turnId, 'status', 'running');
      await trace(page, first.body.turnId, 'calls/0', {jobId: 'job-1', question: 'the total'});
      first.gateway();
      await trace(page, 'job-1', 'status', 'error');
      await trace(page, first.body.turnId, 'reply', NOT_NOW);
      await trace(page, first.body.turnId, 'status', 'done');
    }
    await expect(failure(page)).toHaveText(NOT_NOW);
    await expect(page.locator('.turn-answer')).toHaveCount(0);
    await button(page, 'Try again').click();
    const second = await sent(chat, 2);
    expect(second.body.turnKey).toBe(first.body.turnKey);
    expect(second.body.history).toEqual([]);                                    // read without the failed one
  });
}

test('a question the same words cannot answer offers no Try again', async ({page}) => {
  // Its reason asks for other words; the button asked the same ones.
  const chat = await openChat(page);
  const words = "I couldn't find a way to answer that from your sheets. Try asking again with the column names as they appear in the sheet.";
  (await sent(chat)).answer({reply: words, conversation_id: conversation, history: [], traces: [{jobId: 'job-1', question: 'the total', engine: {status: 'error', error: 'planner: no valid AST candidate'}}]});
  await expect(failure(page)).toHaveText(words);
  await expect(button(page, 'Try again')).toHaveCount(0);
  await expect(page.locator('#chatq')).toHaveValue('total amount');                // to be reworded where it is typed
  await follow(page, 'total of amount');
  (await sent(chat, 2)).answer(reply('Your total is 180.', {question: 'total of amount'}));
  await expect(turn(page).locator('.turn-answer')).toContainText('Your total is 180.');
  await expect(page.locator('.turn-pair').first().locator('.turn-failure')).toHaveText(words);
});

test('a question past the services\' length is to be shortened where it is typed', async ({page}) => {
  // The Excel pane cut such a paste at the limit without a word, and the page offered to ask the same text again.
  const chat = await openChat(page);
  (await sent(chat)).answer({error: 'message is too long'}, 413);
  await expect(failure(page)).toHaveText('That question is too long. Shorten it, then ask again.');
  await expect(button(page, 'Try again')).toHaveCount(0);
  await expect(page.locator('#chatq')).toHaveValue('total amount');
});

test('a question that fails says so in words a person can act on', async ({page}) => {
  // "Failed to fetch", "sign in required" and "chat request budget exceeded" were shown as they came.
  const chat = await openChat(page);
  await page.evaluate(() => { window.PrereasonerTurnRenderer.TRACE_START_MS = 50; });
  (await sent(chat)).answer({error: 'chat request budget exceeded'}, 429);
  await expect(failure(page)).toHaveText('Too many requests at once. Please try again in a minute.');
  await button(page, 'Try again').click();
  (await sent(chat, 2)).lose();
  await expect(failure(page)).toHaveText('The assistant did not respond — please try again.');
  await account(page, '');                                                           // the sign-in ran out
  await button(page, 'Try again').click();
  await expect(failure(page)).toHaveText('Your sign-in has expired. Reload Prereasoner, then try again.');
  // Its Try again loads the page again, which signs in, and the question is asked at once.
  await account(page, null);
  await button(page, 'Try again').click();
  (await sent(chat, 3)).answer(reply('Your total is 180.'));
  await answers(page, 'Your total is 180.');
});

test('a question to be reworded leaves alone what is being typed', async ({page}) => {
  const chat = await openChat(page);
  const first = await sent(chat);
  await page.locator('#chatq').fill('and in Paris?');
  first.answer({reply: "I couldn't find a way to answer that from your sheets. Try asking again with the column names as they appear in the sheet.", conversation_id: conversation,
    history: [], traces: [{jobId: 'job-1', question: 'the total', engine: {status: 'error', error: 'planner: no valid AST candidate'}}]});
  await expect(failure(page)).toBeVisible();
  await expect(page.locator('#chatq')).toHaveValue('and in Paris?');
});

test('a chat left open when another person signs in asks nothing in their name, and shows them nothing', async ({page}) => {
  // A browser shares one sign-in between its tabs. The first person's next question, and their sheets, went to the
  // second one's account, and the tab reloaded still drew the first one's chat.
  const chat = await openChat(page);
  (await sent(chat)).answer(reply('Your total is 180.'));
  await answers(page, 'Your total is 180.');
  const stored = async () => { const {source, kept} = await (await page.request.get('/__state')).json(); return {source: source.version, kept: kept.length}; };
  const before = await stored();
  await account(page, 'somebody-else');
  await follow(page, 'and in Paris?');
  await expect(failure(page)).toHaveText('Another account has signed in since this page opened. Reload it, then try again.');
  expect(chat.asked).toHaveLength(1);
  expect(await stored()).toEqual(before);
  await button(page, 'Try again').click();
  await expect(page.locator('#thread')).toContainText('This chat was not found. It may have been deleted, or belong to another account.');
  await expect(page.locator('body')).not.toContainText('total amount');
  await expect(page.locator('body')).not.toContainText('180');
  expect(await page.evaluate(() => Object.values(sessionStorage).filter(value => /Paris|total amount/.test(value)))).toEqual([]);
  expect(chat.asked).toHaveLength(1);
});

test('a reload while a question runs waits for its answer and asks nothing again', async ({page}) => {
  // The page came back without the question: a first one was "needs recovery", a later one was gone.
  const chat = await openChat(page);
  const first = await sent(chat);
  await trace(page, first.body.turnId, 'status', 'running');
  await page.reload();
  await expect(turn(page).locator('.turn.user')).toHaveText('total amount');
  await expect(turn(page).locator('.statusline')).toHaveText('Waiting for the answer…');
  await trace(page, first.body.turnId, 'reply', 'Your total is 180.');
  chat.turns = [keptTurn(first.body.turnKey, 'total amount', 'Your total is 180.')];
  await trace(page, first.body.turnId, 'status', 'done');
  await answers(page, 'Your total is 180.');
  expect(chat.asked).toHaveLength(1);

  await follow(page, 'and in Paris?');
  const second = await sent(chat, 2);
  await trace(page, second.body.turnId, 'status', 'running');
  await page.reload();
  await expect(page.locator('.turn.user')).toHaveText(['total amount', 'and in Paris?']);
  await expect(turn(page).locator('.statusline')).toHaveText('Waiting for the answer…');
  chat.turns = chat.turns.concat(keptTurn(second.body.turnKey, 'and in Paris?', 'The Paris total is 120.', {seq: 2}));
  await trace(page, second.body.turnId, 'reply', 'The Paris total is 120.');
  await trace(page, second.body.turnId, 'status', 'done');
  await answers(page, 'The Paris total is 120.');
  await expect(page.locator('.turn.user')).toHaveText(['total amount', 'and in Paris?']);
  expect(chat.asked).toHaveLength(2);
  await page.reload();
  await expect(page.locator('.turn.user')).toHaveText(['total amount', 'and in Paris?']);
  await answers(page, 'The Paris total is 120.');
  expect(chat.asked).toHaveLength(2);
});

test('a reload after an answer came while the page was away draws it, and one after a failure draws the failure', async ({page}) => {
  const chat = await openChat(page);
  const first = await sent(chat);
  await trace(page, first.body.turnId, 'status', 'running');
  chat.turns = [keptTurn(first.body.turnKey, 'total amount', 'Your total is 180.')];
  await page.reload();
  await answers(page, 'Your total is 180.');
  expect(chat.asked).toHaveLength(1);
  await follow(page, 'and in Paris?');
  const second = await sent(chat, 2);
  second.answer({error: 'Prereasoner is busy; try again shortly', code: 'busy'}, 503);
  await expect(failure(page)).toHaveText('Prereasoner is busy right now. Please try again shortly.');
  await page.reload();
  await expect(page.locator('.turn.user')).toHaveText(['total amount', 'and in Paris?']);
  await expect(failure(page)).toHaveText('Prereasoner is busy right now. Please try again shortly.');
  await button(page, 'Try again').click();
  const third = await sent(chat, 3);
  expect(third.body.turnKey).toBe(second.body.turnKey);
  third.answer(reply('The Paris total is 120.', {question: 'and in Paris?', analysis: book(2), value: 120}));
  await answers(page, 'The Paris total is 120.');
  await expect(page.locator('.turn.user')).toHaveText(['total amount', 'and in Paris?']);
});

test('a reload before the question was sent asks it once', async ({page}) => {
  const chat = await openChat(page);
  (await sent(chat)).answer(reply('Your total is 180.'));
  await answers(page, 'Your total is 180.');
  await page.evaluate(() => { window.ensureToken = () => new Promise(() => {}); });     // the page goes while it waits to send
  await follow(page, 'and in Paris?');
  await expect(turn(page).locator('.statusline')).toHaveText('Understanding your question…');
  await page.reload();
  const second = await sent(chat, 2);
  expect(second.body.message).toBe('and in Paris?');
  second.answer(reply('The Paris total is 120.', {question: 'and in Paris?', analysis: book(2), value: 120}));
  await answers(page, 'The Paris total is 120.');
  await expect(page.locator('.turn.user')).toHaveText(['total amount', 'and in Paris?']);
  expect(chat.asked).toHaveLength(2);
});

test('a question that has gone quiet says so and can be asked again', async ({page}) => {
  // Once anything at all had come over the trace, the page waited for the rest without end or a word.
  await page.clock.install();
  const chat = await openChat(page);
  const first = await sent(chat);
  await trace(page, first.body.turnId, 'status', 'running');
  await page.clock.runFor(170000);
  await expect(button(page, 'Ask again')).toHaveCount(0);
  await page.clock.runFor(20000);
  await expect(turn(page).locator('.statusline')).toHaveText('This is taking longer than usual…');
  // A sign of life takes it back.
  await trace(page, first.body.turnId, 'calls/0', {jobId: 'job-1', question: 'the sum of amount'});
  await expect(button(page, 'Ask again')).toHaveCount(0);
  await page.clock.runFor(190000);
  await button(page, 'Ask again').click();
  const second = await sent(chat, 2);
  expect(second.body.turnKey).toBe(first.body.turnKey);
  second.answer(reply('Your total is 180.'));
  await answers(page, 'Your total is 180.');
  first.answer(reply('A late first answer.'));
  await page.waitForTimeout(100);
  await answers(page, 'Your total is 180.');
});

test('an answer whose end the live trace never showed is read from the server', async ({page}) => {
  await page.clock.install();
  const chat = await openChat(page);
  const first = await sent(chat);
  await trace(page, first.body.turnId, 'status', 'running');
  first.gateway();
  chat.turns = [keptTurn(first.body.turnKey, 'total amount', 'Your total is 180.')];
  await page.clock.runFor(58000);                                          // the page reads the kept turns once a minute
  await later(page, wait => expect(turn(page).locator('.turn-answer')).toContainText('Your total is 180.', wait));
  expect(chat.asked).toHaveLength(1);
});

test('an answer that comes after the page gave up on it takes the failure\'s place', async ({page}) => {
  // The answer was drawn on the turn and the failure stayed over it.
  const chat = await openChat(page);
  await page.evaluate(() => { window.PrereasonerTurnRenderer.TRACE_START_MS = 50; });
  const first = await sent(chat);
  first.lose();
  await expect(failure(page)).toHaveText('The assistant did not respond — please try again.');
  await trace(page, first.body.turnId, 'status', 'running');
  await trace(page, first.body.turnId, 'reply', 'Your total is 180.');
  await trace(page, first.body.turnId, 'status', 'done');
  await answers(page, 'Your total is 180.');
});

for (const at of ['the question', 'the upload']) {
  test(`a chat deleted elsewhere goes on as a new one, found at ${at}`, async ({page}) => {
    // Every later question failed with "conversation not found".
    const next = 'c_' + 'b'.repeat(32);
    let uploads = 0;
    const chat = await openChat(page);
    (await sent(chat)).answer(reply('Your total is 180.'));
    await answers(page, 'Your total is 180.');
    chat.turns = null;
    await page.route('**/api/conversation/state', route => route.fulfill({status: 404, json: {error: 'conversation not found'}}));
    await page.route('**/api/conversation/sync', route => {
      uploads += 1;
      return route.fulfill(uploads === 1 && at === 'the upload' ? {status: 404, json: {error: 'conversation not found'}}
        : {json: {conversation_id: next, changed: true, source_hash: 'b'.repeat(64)}});
    });
    if (at === 'the upload') await page.evaluate(() => sessionStorage.removeItem('pr_uploaded'));       // the page has to send its sheets
    await follow(page, 'and in Paris?');
    if (at === 'the question') (await sent(chat, 2)).answer({error: 'conversation not found', code: 'conversation_not_found'}, 404);
    const asked = await sent(chat, at === 'the question' ? 3 : 2);
    expect(asked.body.conversation_id).toBe(next);
    asked.answer({...reply('The Paris total is 120.', {question: 'and in Paris?', analysis: book(2), value: 120}), conversation_id: next});
    await answers(page, 'The Paris total is 120.');
    await expect(page.locator('.turn.user')).toHaveText(['total amount', 'and in Paris?']);
    await expect(page).toHaveURL(new RegExp('/reason/' + next));
  });
}

test('an answer whose tables could not be kept says so, and so does a chat that could not be saved', async ({page}) => {
  // Nothing said it: a reload showed the answer without its tables, or an older chat.
  let full = true;
  await page.route('**/api/conversation/state', route => full ? route.fulfill({status: 413, json: {error: 'conversation storage limit reached'}}) : route.fulfill({json: {saved: conversation}}));
  const chat = await openChat(page);
  (await sent(chat)).answer(reply('Your total is 180.', {engine: {warnings: ['freshness: exchange rates of 23 December', 'analysis workbook is too large; this answer is not saved.']}}));
  await expect(turn(page).locator('.turn-answer')).toContainText('Your total is 180.');
  const note = page.locator('.turn-failure');
  await expect(note).toHaveText(/Your saved chats are full, so this one is not saved\. Delete a chat you no longer need, then save again\.\s*Save again/);
  await expect(page.locator('#rail')).not.toContainText(/freshness|Download/);
  full = false;
  await button(page, 'Save again').click();
  await expect(note).toHaveCount(0);
  await expect(page.locator('.turn-note')).toHaveText('This answer’s tables are too large to save, so they will be gone after a reload.');
});

test('a chat not saved because the sign-in ran out says that, and one whose reply was cut off to check the connection', async ({page}) => {
  const saved = [];
  let whole = false;
  await page.route('**/api/conversation/state', route => { saved.push(1); return route.fulfill(whole ? {json: {saved: conversation}} : {contentType: 'application/json', body: '{"saved":'}); });
  const chat = await openChat(page), question = await sent(chat);
  await account(page, '');
  question.answer(reply('Your total is 180.'));
  const note = page.locator('.turn-failure');
  await expect(note).toHaveText(/This chat is not saved yet\. Your sign-in has expired\. Reload Prereasoner, then try again\.\s*Save again/);
  expect(saved).toEqual([]);
  await account(page, null);
  await button(page, 'Save again').click();
  await expect(note).toHaveText(/This chat is not saved yet\. Check your connection, then save again\.\s*Save again/);
  whole = true;
  await button(page, 'Save again').click();
  await expect(note).toHaveCount(0);
  expect(saved).toEqual([1, 1]);
});

test('a retry that outlives its request still brings its answer', async ({page}) => {
  // Hosting ends a request at 60 s: each longer retry was "The retry did not finish.", its answer kept on the server.
  await page.clock.install();
  const chat = await openChat(page);
  const first = await sent(chat);
  const erred = {state: 'erred', level: 'very_likely_wrong', confidence: 0.2, reason: 'This answer is very likely wrong.'};
  first.answer(reply('Your total is 2.', {value: 2, check: erred}));
  await expect(turn(page).locator('.turn-answer')).toContainText('Your total is 2.');
  const retry = await sent(chat, 2);
  expect(retry.body.retry).toBe(true);
  await page.clock.runFor(60000);
  retry.gateway();
  await expect(turn(page).locator('.check-retrying')).toHaveCount(1);
  chat.turns = [keptTurn(first.body.turnKey, 'total amount', 'Your total is 2.', {check: erred, retry: {reply: 'Your total is 180.', analysis: null,
    check: {state: 'retried', level: 'likely_correct', confidence: null, reason: 'Retried.', retry: {sql: 'SELECT SUM(amount) FROM orders'}}, calls: []}})];
  await later(page, wait => expect(turn(page).locator('.turn-answer')).toContainText('Your total is 180.', wait));
  await expect(turn(page).locator('.turn-check')).toHaveClass(/check-likely_correct/);
  expect(chat.asked).toHaveLength(2);
});

test('a question asked from an analysis link is in the chat after a reload', async ({page}) => {
  // The address still named the analysis, so the reload opened the link again without the question.
  const chat = await openChat(page);
  (await sent(chat)).answer(reply('Your total is 180.'));
  await answers(page, 'Your total is 180.');
  await page.route('**/api/analysis?*', route => route.fulfill({json: {analysis: book(1), question: 'total amount', turn: {question: 'total amount', reply: 'Your total is 180.'},
    response: {question: 'total amount', conversation_id: conversation, analysis: book(1), views: [view(180)], result: {columns: ['total'], rows: [[180]]}}}}));
  await page.goto(`/reason/${conversation}?analysis_id=${book(1).analysis_id}&revision=1`);
  await answers(page, 'Your total is 180.');
  await follow(page, 'and in Paris?');
  (await sent(chat, 2)).answer(reply('The Paris total is 120.', {question: 'and in Paris?', analysis: book(2), value: 120}));
  await answers(page, 'The Paris total is 120.');
  await page.reload();
  await expect(page.locator('.turn.user').last()).toHaveText('and in Paris?');
  await answers(page, 'The Paris total is 120.');
  expect(chat.asked).toHaveLength(2);
});

// The workbook at the left is one answer's. The page took it for the last answer's (Chrome, 2026-12-25).
const right = {state: 'served', level: 'very_likely_correct', confidence: 0.99, reason: 'Sure of it.'};
const doubt = {state: 'served', level: 'likely_wrong', confidence: 0.4, reason: 'Two readings are close.'};
const wrong = {state: 'erred', level: 'very_likely_wrong', confidence: 0.1, reason: 'This answer is very likely wrong.'};
const kept = (value, rows) => [{...view(rows), name: 'kept', op: 'filter', label: 'kept rows', is_output: false}, view(value)];
// Each answer: its question, its words, its workbook, the steps of that and its mark. Long words make each taller than the chat.
const more = ' ' + 'It adds up every order in the sheet. '.repeat(40);
const said = [
  {question: 'total amount', words: 'Your total is 180.' + more, analysis: book(1), views: [view(180)], value: 180, check: right},
  {question: 'and in Paris?', words: 'The Paris total is 120.' + more, analysis: book(2, 'Paris total'), views: kept(120, 1), value: 120, check: doubt},
  {question: 'and in Lyon?', words: 'The Lyon total is 60.' + more, analysis: book(3, 'Lyon total'), views: kept(60, 2), value: 60, check: wrong}];
const steps = (page, index) => page.locator('.turn-pair').nth(index).locator('.steplink');
// Every workbook the server keeps, -> the analyses read.
async function workbooks(page, broken = '') {
  const reads = [];
  await page.route('**/api/analysis?*', route => {
    const id = new URL(route.request().url()).searchParams.get('analysis_id'), one = said.find(item => item.analysis.analysis_id === id);
    reads.push(id);
    if (id === broken || !one) return route.fulfill({status: 404, json: {error: 'analysis not found'}});
    return route.fulfill({json: {conversation_id: conversation, analysis: one.analysis, question: one.question, turn: {question: one.question, reply: one.words},
      response: {question: one.question, conversation_id: conversation, analysis: one.analysis, views: one.views, check: one.check,
        read_as: 'the reading of ' + one.question, result: {columns: ['total'], rows: [[one.value]]}}}});
  });
  return reads;
}
async function ask(page, chat, count) {
  const one = said[count - 1];
  if (count > 1) await follow(page, one.question);
  (await sent(chat, count)).answer(reply(one.words, {question: one.question, analysis: one.analysis, value: one.value, check: one.check === wrong ? doubt : one.check,
    engine: {views: one.views}}));
  await answers(page, one.words.slice(0, 20));
}

test('an earlier answer\'s workbook, opened, lists its steps under that answer', async ({page}) => {
  // They were listed under the last answer, as that answer's own.
  await page.setViewportSize({width: 1366, height: 560});
  const chat = await openChat(page), reads = await workbooks(page);
  await ask(page, chat, 1);
  await ask(page, chat, 2);
  await turn(page).locator('.reasoning-header').click();
  await expect(steps(page, 1)).toHaveCount(2);
  await expect(steps(page, 0)).toHaveCount(0);

  const first = page.locator('.turn-analysis .analysislink');
  await first.scrollIntoViewIfNeeded();
  const at = async () => (await page.locator('.turn.user').first().boundingBox()).y, before = await at();
  await first.click();
  await expect(page.locator('.wb.result tbody')).toContainText('180');
  await expect(steps(page, 0)).toHaveCount(1);
  await expect(steps(page, 0)).toBeVisible();                                      // its name was pressed for them
  const header = page.locator('.turn-pair').first().locator('.reasoning-header');
  await header.click();
  await expect(steps(page, 0)).toBeHidden();
  await header.click();
  await expect(steps(page, 0)).toBeVisible();
  await expect(steps(page, 1)).toHaveCount(0);
  await expect(page.locator('.turn-check')).toHaveCount(2);
  expect(Math.abs(await at() - before)).toBeLessThanOrEqual(1);                    // the answer opened stays where it was

  await turn(page).locator('.turn-analysis .analysislink').click();
  await expect(page.locator('.wb.result tbody')).toContainText('120');
  await expect(steps(page, 1)).toHaveCount(2);
  await expect(steps(page, 0)).toHaveCount(0);
  expect(reads).toEqual([book(1).analysis_id, book(2).analysis_id]);
});

test('a turn that makes no workbook lists no steps, and the one on the screen stays its answer\'s', async ({page}) => {
  // After a reload the last workbook's steps were listed under it.
  const chat = await openChat(page);
  await ask(page, chat, 1);
  await follow(page, 'thank you');
  (await sent(chat, 2)).answer({reply: 'You are welcome.', conversation_id: conversation, history: [], traces: []});
  await answers(page, 'You are welcome.');
  for (const when of ['answered', 'reloaded']) {
    if (when === 'reloaded') { await page.reload(); await answers(page, 'You are welcome.'); }
    await expect(page.locator('.wb.result tbody'), when).toContainText('180');
    await expect(turn(page).locator('.turn-reasoning'), when).toHaveCount(0);
    await expect(steps(page, 0), when).toHaveCount(1);
  }
  // The next one's own sheets take the workbook, and its steps are its own.
  await follow(page, said[1].question);
  (await sent(chat, 3)).answer(reply(said[1].words, {question: said[1].question, analysis: said[1].analysis, value: 120, check: doubt, engine: {views: said[1].views}}));
  await answers(page, 'The Paris total is 120.');
  await expect(steps(page, 2)).toHaveCount(2);
  await expect(steps(page, 0)).toHaveCount(0);
});

for (const [index, which] of ['the first answer', 'an answer between', 'the last answer'].entries()) {
  test(`a link to ${which} of a chat opens the chat there, whole`, async ({page}) => {
    // "Open full analysis" showed that answer alone, without its mark or what it was read as.
    await page.setViewportSize({width: 1366, height: 560});
    const turns = said.map((one, seq) => keptTurn('turn-' + seq, one.question, one.words, {seq: seq + 1, analysis: one.analysis, check: one.check}));
    await page.route('**/api/conversation?id=*', route => route.fulfill({json: {conversation_id: conversation, question: 'total amount', tables: orders, state: null, turns}}));
    const reads = await workbooks(page), linked = page.locator('.turn-pair').nth(index);
    const chat = await openChat(page, {question: null, tables: null, turns, address: `/reason/${conversation}?analysis_id=${said[index].analysis.analysis_id}&revision=1`});
    await expect(page.locator('.wb.result tbody')).toContainText(String(said[index].value));
    await expect(page.locator('.turn.user')).toHaveText(said.map(one => one.question));
    await expect(page.locator('.turn-check')).toHaveCount(3);
    await expect(linked.locator('.turn-check')).toHaveClass(new RegExp('check-' + said[index].check.level));
    await expect(linked.locator('.cotask')).toHaveText('read as “the reading of ' + said[index].question + '”');
    await expect(linked.locator('.steplink')).toHaveCount(said[index].views.length);
    await expect(linked.locator('.steplink').first()).toBeVisible();
    await expect(page.locator('.steplink')).toHaveCount(said[index].views.length);
    const at = (await linked.boundingBox()).y - (await page.locator('#rail').boundingBox()).y;
    expect(Math.abs(at - 20)).toBeLessThanOrEqual(1);                              // where a chat's first turn stands
    expect(reads).toEqual([said[index].analysis.analysis_id]);
    expect(chat.asked).toEqual([]);                                                // nothing asked again, the wrong answer's retry included
  });
}

test('a workbook that does not open says so at its own answer', async ({page}) => {
  // The words stood under the last answer, out of sight of the name that was pressed.
  const chat = await openChat(page);
  await workbooks(page, book(1).analysis_id);
  await ask(page, chat, 1);
  await ask(page, chat, 2);
  await page.locator('.turn-analysis .analysislink').click();
  await expect(page.locator('.turn-pair').first().locator('.turn-note')).toHaveText('Could not open that workbook. Please try again.');
  await expect(turn(page).locator('.turn-note')).toHaveCount(0);
  await expect(page.locator('.wb.result tbody')).toContainText('120');
  await expect(steps(page, 1)).toHaveCount(2);
});

for (const outcome of ['answers', 'finds the sheet cannot answer']) {
  test(`a retry that ${outcome} leaves the workbook of another answer on the screen`, async ({page}) => {
    // The last answer's retry took over whatever was open at the left.
    const chat = await openChat(page), reads = await workbooks(page);
    await ask(page, chat, 1);
    await ask(page, chat, 2);
    await turn(page).locator('.turn-check summary').click();
    await turn(page).getByRole('button', {name: 'Retry'}).click();
    const retry = await sent(chat, 3);
    expect(retry.body.retry).toBe(true);
    await page.locator('.turn-analysis .analysislink').click();
    await expect(page.locator('.wb.result tbody')).toContainText('180');
    const refused = outcome !== 'answers', words = refused ? 'The sheet names no city.' : 'The Lyon total is 60.';
    retry.answer(reply(words, {question: said[1].question, analysis: said[2].analysis, value: 60,
      check: refused ? {state: 'retried', level: null, confidence: null, answerable: false, reason: words} : {state: 'retried', level: 'likely_correct', confidence: null, reason: 'Retried.'},
      engine: refused ? {analysis: null, views: []} : {}}));
    await expect(turn(page).locator('.turn-answer')).toContainText(words);
    await expect(page.locator('.wb.result tbody')).toContainText('180');
    await expect(steps(page, 0)).toHaveCount(1);
    await expect(steps(page, 1)).toHaveCount(0);
    expect(reads).toEqual([book(1).analysis_id]);
    if (refused) { await expect(turn(page).locator('.analysislink')).toHaveCount(0); return; }
    await turn(page).locator('.turn-analysis .analysislink').click();              // its name opens the retry's
    await expect(page.locator('.wb.result tbody')).toContainText('60');
    await expect(steps(page, 1)).toHaveCount(2);
    // The answer it replaced opens from the mark, still open. Its steps are no answer's in the chat.
    await turn(page).locator('.checkfirstbook .analysislink').click();
    await expect(page.locator('.wb.result tbody')).toContainText('120');
    await expect(page.locator('.steplink')).toHaveCount(0);
    await expect(turn(page).locator('.cotask')).toHaveText('read as “the sum of and in Paris?”');
  });
}

test('an earlier answer\'s workbook opens after a later question failed', async ({page}) => {
  // Its link did nothing until a question was answered.
  const chat = await openChat(page), reads = await workbooks(page);
  await ask(page, chat, 1);
  await ask(page, chat, 2);
  await follow(page, 'and in Lyon?');
  (await sent(chat, 3)).answer({error: 'chat request timed out'}, 504);
  await expect(failure(page)).toHaveText('That took too long. Please try again.');
  await expect(steps(page, 1)).toHaveCount(2);                                     // the workbook on the screen is still the last answer's
  await page.locator('.turn-analysis .analysislink').click();
  await expect.poll(() => reads).toEqual([book(1).analysis_id]);
  await expect(page.locator('.wb.result tbody')).toContainText('180');
  await expect(steps(page, 0)).toHaveCount(1);
  await expect(failure(page)).toHaveText('That took too long. Please try again.');
});

test('a press anywhere on the header of the steps opens and closes them', async ({page}) => {
  // The name is a button for its workbook. With that one on screen already a press on it did nothing: half of the header
  // was dead, and CI's wider letters put the middle of it there.
  const chat = await openChat(page), reads = await workbooks(page);
  const press = async () => { const at = await turn(page).locator('.reasoning-header .analysislink').boundingBox();
    await page.mouse.click(at.x + at.width / 2, at.y + at.height / 2); };
  const steps = turn(page).locator('.reasontree');
  (await sent(chat)).answer(reply('Your total is 180.'));
  await answers(page, 'Your total is 180.');
  await press();
  await expect(steps).toBeVisible();
  await press();
  await expect(steps).toBeHidden();
  expect(reads).toEqual([]);
});

test('the header of the steps shows as much of a long name as it has room for', async ({page}) => {
  // The name is a button, and one that did not fit whole was hidden whole: "Reasoning steps for ..." (2026-12-30).
  const chat = await openChat(page);
  (await sent(chat)).answer(reply('Your total is 180.', {analysis: book(1, 'amount stats by customer and method and month of payment')}));
  await answers(page, 'Your total is 180.');
  const box = async part => turn(page).locator('.reasoning-header ' + part).boundingBox();
  const title = await box('.reasoning-title'), name = await box('.analysislink'), words = await box('.analysisprefix');
  expect(name.x + name.width).toBeLessThanOrEqual(title.x + title.width);
  expect(name.width).toBeGreaterThan(150);
  expect(name.y).toBe(words.y);
});

test('a chat whose last question failed opens on the failure, and Try again asks it under its key', async ({page}) => {
  // It opened with the failure drawn as the answer.
  const failed = keptTurn('t_1', 'total amount', NOT_NOW, {status: 'failed'});
  await page.route('**/api/conversation?id=*', route => route.fulfill({json: {conversation_id: conversation, question: 'total amount', tables: orders,
    source_hash: 'a'.repeat(64), dataset_version: 1, turns: [failed], state: null, stale: false}}));
  const chat = await openChat(page, {question: '', tables: null, address: '/reason/' + conversation, turns: [failed]});
  await expect(failure(page)).toHaveText(NOT_NOW);
  await expect(page.locator('.turn-answer')).toHaveCount(0);
  await button(page, 'Try again').click();
  const asked = await sent(chat);
  expect(asked.body.message).toBe('total amount');
  expect(asked.body.turnKey).toBe('t_1');
  asked.answer(reply('Your total is 180.'));
  await answers(page, 'Your total is 180.');
});

test('sheets the browser dropped are read again from the chat', async ({page}) => {
  // The page said to attach them again, beside a chat whose sheets the server stores.
  const turns = [keptTurn('t_1', 'total amount', 'Your total is 180.')];
  let reads = 0;
  await page.route('**/api/conversation?id=*', route => { reads += 1; return route.fulfill({json: {conversation_id: conversation, question: 'total amount',
    tables: orders, source_hash: 'a'.repeat(64), dataset_version: 1, turns, state: null, stale: false}}); });
  await page.addInitScript(id => { if (sessionStorage.getItem('__dropped')) return; sessionStorage.setItem('__dropped', '1');
    sessionStorage.setItem('pr_world_tables:idb', 'gone:pr_world_tables'); sessionStorage.setItem('pr_conversation_id', id); }, conversation);
  const chat = await openChat(page, {tables: null, address: '/reason/' + conversation, turns});
  await answers(page, 'Your total is 180.');
  await expect(page.locator('#sheetcard')).toContainText('Paris');
  expect(reads).toBe(1);
  expect(chat.asked).toHaveLength(0);
});

test('the chat page with nothing to open goes to the home page', async ({page}) => {
  // It asked "top 3 cities by total amount" of two made-up tables, and saved that as the person's chat.
  const chat = await openChat(page, {question: '', tables: null});
  await expect(page.locator('#q')).toBeVisible();
  expect(new URL(page.url()).pathname).toBe('/');
  expect(chat.asked).toHaveLength(0);
});

test('an answer whose steps came broken keeps its words, and says what could not be loaded', async ({page}) => {
  const chat = await openChat(page);
  const first = await sent(chat);
  await trace(page, first.body.turnId, 'status', 'running');
  await trace(page, first.body.turnId, 'calls/0', {jobId: 'job-1', question: 'the sum of amount'});
  await trace(page, 'job-1', 'analysis', book(1));
  await trace(page, 'job-1', 'views/0', {...view(180), rows: {1: [7]}});
  first.gateway();
  await page.route('**/api/analysis?*', route => route.fulfill({status: 500, json: {error: 'internal server error'}}));
  await trace(page, first.body.turnId, 'reply', 'Your total is 180.');
  await trace(page, first.body.turnId, 'status', 'done');
  await answers(page, 'Your total is 180.');
  await expect(page.locator('.turn-note')).toHaveText('Some of this answer’s tables could not be loaded. Reload the page to open them.');
});

test('the Enter that accepts a word being composed sends nothing', async ({page}) => {
  const chat = await openChat(page);
  (await sent(chat)).answer(reply('Your total is 180.'));
  await answers(page, 'Your total is 180.');
  await page.locator('#chatq').fill('とうきょう');
  await page.locator('#chatq').evaluate(box => {
    box.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', isComposing: true, bubbles: true, cancelable: true}));
    box.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', keyCode: 229, bubbles: true, cancelable: true}));
  });
  await page.waitForTimeout(100);
  expect(chat.asked).toHaveLength(1);
  await expect(page.locator('#chatq')).toHaveValue('とうきょう');
});

test('the question box is on the screen of a phone, with the same space on three sides', async ({page}) => {
  // Under a workbook that took half the screen, its lower edge was cut off.
  await page.setViewportSize({width: 390, height: 600});
  const chat = await openChat(page);
  (await sent(chat)).answer(reply('Your total is 180. ' + 'It adds up every order in the sheet. '.repeat(40)));
  await answers(page, 'Your total is 180.');
  const box = await page.locator('.composer').boundingBox();
  expect([box.x, 390 - box.x - box.width, 600 - box.y - box.height].map(Math.round)).toEqual([16, 16, 16]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});

test('opening a sheet or a step leaves the chat where it is', async ({page}) => {
  // Each click threw the chat to its end.
  await page.setViewportSize({width: 1366, height: 500});
  const chat = await openChat(page);
  (await sent(chat)).answer(reply('Your total is 180. ' + 'It adds up every order in the sheet. '.repeat(60)));
  await answers(page, 'Your total is 180.');
  const at = () => page.locator('#rail').evaluate(rail => Math.round(rail.scrollTop));
  await page.locator('.reasoning-header').click();
  await page.locator('#rail').evaluate(rail => { rail.scrollTop = 20; });
  await page.locator('.wtab').first().click();
  expect(await at()).toBe(20);
  await page.locator('.steplink').first().click();
  expect(await at()).toBe(20);
});

test('the person\'s own columns carry no sign of reference data', async ({page}) => {
  const chat = await openChat(page);
  (await sent(chat)).answer(reply('Your total is 180.'));
  await answers(page, 'Your total is 180.');
  await page.locator('.wtab').first().click();
  await expect(page.locator('#sheetcard th').nth(1)).toHaveText(/order_id/);
  await expect(page.locator('#sheetcard')).not.toContainText('📚');
});

for (const way of ['the live trace', 'the reply alone']) {
  test(`what a question was read as stays with its answer after a reload, told by ${way}`, async ({page}) => {
    const chat = await openChat(page);
    const first = await sent(chat);
    if (way === 'the live trace') await trace(page, first.body.turnId, 'calls/0', {jobId: 'job-11', question: 'the sum of total amount'});
    first.answer(reply('Your total is 180.'));
    await answers(page, 'Your total is 180.');
    const read = turn(page).locator('.cotask');
    await expect(read).toHaveText('read as “the sum of total amount”');
    await expect(read).toBeVisible();                                             // over the closed steps, as in the add-ons
    await page.reload();
    await answers(page, 'Your total is 180.');
    await expect(read).toHaveText('read as “the sum of total amount”');
    await expect(read).toBeVisible();
  });
}
