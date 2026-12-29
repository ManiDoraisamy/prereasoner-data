const {test, expect} = require('./fixtures.js');
const {conversation, orders, book, reply, keptTurn, later, openChat, sent, turn, failure, button, answers, follow} = require('./chat-page-harness.js');

// The workbook page in a frame on another site (web/public/lib/embedded.js): /embed/<conversation id>#<page token>.
const token = (until = Date.now() / 1000 + 3600, mark = 'one') => 'pg_' + Buffer.from(JSON.stringify(['api:site', conversation, Math.floor(until)]))
  .toString('base64url') + '.' + mark;
const starters = ['How many orders are there?', 'What is the total amount?', 'Which city ordered most?'];
const cells = page => page.locator('#sheetcard td.cell, #sheetcard td:not(.rn)');

// Opens the page as a site's frame holds it. `store`: what the engine keeps of the chat, {hash, tables, status};
// `opening`: what its read waits for.
async function openPage(page, {hash = token(), turns = [], store = {}, framed = false, opening = null} = {}) {
  const seen = {signIn: 0, bearers: new Set(), refused: [], store: {hash: 'a'.repeat(64), tables: orders, status: 200, ...store}};
  const bearer = route => { seen.bearers.add((route.request().headers().authorization || '').replace('Bearer ', '')); };
  const kept = () => ({conversation_id: conversation, question: '', tables: seen.store.tables, state: null, source_hash: seen.store.hash, turns: seen.chat.turns, stale: false});
  await page.route('**/api/conversation?id=*', async route => { bearer(route); await opening;
    return route.fulfill(seen.store.status === 200 ? {json: kept()} : {status: seen.store.status, json: {error: 'conversation not found'}}); });
  await page.route('**/api/conversation/state', route => { bearer(route); return route.fulfill({json: {saved: conversation, stale: false}}); });
  await page.route('**/chat/suggestions', route => { bearer(route); seen.schema = route.request().postDataJSON();
    return route.fulfill({json: {source: 'gemini', questions: starters}}); });
  for (const closed of ['**/api/master**', '**/api/conversations**', '**/api/conversation/sync', '**/api/conversation/quota', '**/api/analyses**'])
    await page.route(closed, route => { seen.refused.push(route.request().url()); return route.fulfill({status: 401, json: {error: 'sign in required'}}); });
  const address = `/embed/${conversation}#${hash}`;
  if (framed) await page.route('**/host', route => route.fulfill({contentType: 'text/html', body: `<!doctype html><iframe id=chat src="${address}" style="width:1200px;height:700px"></iframe>`}));
  page.on('request', request => { if (/gstatic|firebase|account\.js/.test(request.url()) && !/fonts/.test(request.url())) seen.signIn += 1; });
  seen.chat = {turns};
  const chat = await openChat(page, {question: null, tables: null, address: framed ? '/host' : address, turns});
  seen.chat = chat;
  await page.unroute('**/api/conversation/turns?id=*');
  await page.route('**/api/conversation/turns?id=*', route => { bearer(route);
    return route.fulfill({json: {conversation_id: conversation, turns: chat.turns, source_hash: seen.store.hash, stale: false}}); });
  if (!opening && !framed) await expect(page.locator('#sheetcard')).toContainText(/Paris|chat/);     // open, or told why not
  return seen;
}

test('the page opens at its sheets, three questions to start from and the question box, with nobody signed in', async ({page}) => {
  const seen = await openPage(page);
  await expect(page.locator('#tabstrip .wtab')).toHaveText(['orders']);
  await expect(page.locator('#sheetcard')).toContainText('Paris');
  await expect(page.locator('.starter-question')).toHaveText(starters);
  expect(seen.schema).toEqual({sheets: [{name: 'orders', columns: ['order_id', 'city', 'amount']}], active_sheet: 'orders', scope: ['orders']});
  await expect(page.locator('.hdr')).toBeHidden();
  await expect(page.locator('#thread')).toBeEmpty();
  await expect(page.locator('#chatq')).toHaveAttribute('placeholder', 'Ask a question');
  // The site's sheets are its own: nothing here types into them, adds a row or offers a reference.
  await expect(page.locator('#sheetcard table.wb.readonly')).toBeVisible();
  await expect(page.locator('#sheetcard .newrow, #sheetcard .rowdel, #tabstrip .refsuggest')).toHaveCount(0);
  expect(seen.signIn).toBe(0);
  expect(seen.refused).toEqual([]);
  expect([...seen.bearers].every(value => value.startsWith('pg_'))).toBe(true);
});

test('a question is asked over the chat’s stored sheets, and its answer and steps are drawn', async ({page}) => {
  const seen = await openPage(page);
  await page.locator('.starter-question').nth(1).click();
  const asked = await sent(seen.chat);
  expect(asked.body).toMatchObject({message: starters[1], conversation_id: conversation, source_hash: seen.store.hash});
  expect(asked.body.tables).toBeUndefined();
  await expect(page.locator('.starter-question').first()).toBeHidden();
  await expect(page.locator('.turn-pair')).toHaveCount(1);
  await asked.answer(reply('The total is 180.', {question: starters[1]}));
  await answers(page, 'The total is 180.');
  await expect(page.locator('#tabstrip .wtab')).toHaveText(['orders', 'Result']);
  await expect(page.locator('#chatq')).toHaveAttribute('placeholder', 'Ask a follow-up');
  await follow(page, 'and in Lyon?');
  const second = await sent(seen.chat, 2);
  await expect(page.locator('.turn-pair')).toHaveCount(2);
  await second.answer(reply('60', {question: 'and in Lyon?', analysis: book(2), value: 60}));
  await answers(page, '60');
  expect(seen.refused).toEqual([]);
  expect(seen.signIn).toBe(0);
  await expect(page).toHaveURL(new RegExp(`/embed/${conversation}#pg_`));
});

test('what is typed while the page opens is kept, and a question sent by then is asked once the sheets are there', async ({page}) => {
  let open; const opening = new Promise(resolve => { open = resolve; });
  await page.addInitScript(() => { window.__opens = Number(sessionStorage.getItem('__opens') || 0) + 1; sessionStorage.setItem('__opens', window.__opens); });
  const seen = await openPage(page, {opening});
  await follow(page, 'total amount');
  await expect(page.locator('#chatq')).toHaveValue('total amount');
  expect(seen.chat.asked).toEqual([]);
  open();
  const asked = await sent(seen.chat);
  expect(asked.body).toMatchObject({message: 'total amount', source_hash: seen.store.hash});
  expect(await page.evaluate(() => window.__opens)).toBe(2);           // the sheets are opened by a reload
  await expect(page.locator('#chatq')).toHaveValue('');
  await asked.answer(reply('The total is 180.'));
  await answers(page, 'The total is 180.');
  await page.reload();
  await answers(page, 'The total is 180.');
  expect(seen.chat.asked).toHaveLength(1);
});

test('a question typed for a chat that did not open is not asked of the next chat in the tab, nor are words changed since', async ({page}) => {
  const seen = await openPage(page, {store: {status: 503}});
  await expect(failure(page)).toBeVisible();
  await follow(page, 'total amount');
  await page.locator('#chatq').fill('total am');
  seen.store.status = 200;
  await page.reload();
  await expect(page.locator('.starter-question')).toHaveCount(3);
  await expect(page.locator('#chatq')).toHaveValue('total am');
  seen.store.status = 503;
  await page.evaluate(() => sessionStorage.setItem('pr_early', JSON.stringify({cid: 'c_' + '1'.repeat(32), text: 'of another form', send: true})));
  await page.reload();
  seen.store.status = 200;
  await expect(page.locator('#sheetcard')).toContainText('Paris');
  await expect(page.locator('#chatq')).toHaveValue('');
  expect(seen.chat.asked).toEqual([]);
});

test('a question sent while the one before a reload still runs stays in the box and is not sent by a later reload', async ({page}) => {
  const seen = await openPage(page);
  await follow(page, 'total amount');
  const asked = await sent(seen.chat);
  await page.reload();
  await expect(turn(page)).toContainText('total amount');
  await follow(page, 'and in Lyon?');
  await expect(page.locator('#chatq')).toHaveValue('and in Lyon?');
  seen.chat.turns = [keptTurn(asked.body.turnKey, 'total amount', 'The total is 180.')];
  await expect(turn(page)).toContainText('The total is 180.', {timeout: 15000});
  await page.locator('#chatq').fill('half ty');
  await page.reload();
  await answers(page, 'The total is 180.');
  await page.waitForTimeout(500);
  expect(seen.chat.asked).toHaveLength(1);
});

test('words typed while the page opens and not sent stay in the box', async ({page}) => {
  let open; const opening = new Promise(resolve => { open = resolve; });
  const seen = await openPage(page, {opening});
  await page.locator('#chatq').fill('total am');
  open();
  await expect(page.locator('.starter-question')).toHaveCount(3);
  await expect(page.locator('#chatq')).toHaveValue('total am');
  expect(seen.chat.asked).toEqual([]);
});

test('an answer that outlasts its request is taken from the turns the server keeps', async ({page}) => {
  await page.clock.install();
  const seen = await openPage(page);
  await follow(page, 'total amount');
  const asked = await sent(seen.chat);
  await page.clock.runFor(60000);
  await asked.gateway();
  await page.clock.runFor(2000);
  await expect(failure(page)).toHaveCount(0);
  seen.chat.turns = [keptTurn(asked.body.turnKey, 'total amount', 'The total is 180.')];
  await later(page, options => expect(turn(page)).toContainText('The total is 180.', options));
});

test('a question that failed after its request was cut says so, and one asked again under its key waits for its own end', async ({page}) => {
  await page.clock.install();
  const seen = await openPage(page);
  await follow(page, 'total amount');
  const asked = await sent(seen.chat);
  await page.clock.runFor(60000);
  await asked.gateway();
  await page.clock.runFor(2000);
  seen.chat.turns = [keptTurn(asked.body.turnKey, 'total amount', 'Prereasoner is busy. Try again shortly.', {status: 'failed'})];
  await later(page, options => expect(failure(page)).toContainText('busy', options));
  await page.getByRole('button', {name: /again/i}).first().click();
  const again = await sent(seen.chat, 2);
  expect(again.body.turnKey).toBe(asked.body.turnKey);
  await page.clock.runFor(60000);
  await again.gateway();
  await page.clock.runFor(20000);
  await expect(failure(page)).toHaveCount(0);
  seen.chat.turns = [keptTurn(asked.body.turnKey, 'total amount', 'The total is 180.')];
  await later(page, options => expect(turn(page)).toContainText('The total is 180.', options));
});

test('a request the services refuse says so at once', async ({page}) => {
  const seen = await openPage(page);
  await follow(page, 'total amount');
  await (await sent(seen.chat)).answer({error: 'Prereasoner is busy. Try again shortly.'}, 503);
  await expect(failure(page)).toBeVisible();
  await follow(page, 'total amount');
  (await sent(seen.chat, 2)).lose();
  await expect(failure(page)).toBeVisible();
});

test('a new address with a new token shows the sheets the site has sent since, and the page stays as it is', async ({page}) => {
  const seen = await openPage(page);
  await follow(page, 'total amount');
  await (await sent(seen.chat)).answer(reply('The total is 180.'));
  await answers(page, 'The total is 180.');
  await page.evaluate(() => { window.__same = true; });
  seen.store.hash = 'b'.repeat(64);
  seen.store.tables = [{name: 'orders', data: 'order_id,city,amount\n1,Paris,120\n2,Lyon,60\n3,Nice,20'}];
  await page.evaluate(hash => { location.hash = hash; }, token(undefined, 'two'));
  await page.locator('#tabstrip .wtab').first().click();
  await expect(page.locator('#sheetcard')).toContainText('Nice');
  expect(await page.evaluate(() => window.__same)).toBe(true);
  await follow(page, 'how many orders');
  const asked = await sent(seen.chat, 2);
  expect(asked.body.source_hash).toBe('b'.repeat(64));
  expect([...seen.bearers].some(value => value.endsWith('.two'))).toBe(true);
});

test('sheets sent while a question is asked are shown after its answer', async ({page}) => {
  await page.clock.install();
  const seen = await openPage(page);
  await follow(page, 'total amount');
  const asked = await sent(seen.chat);
  seen.store.hash = 'b'.repeat(64);
  seen.store.tables = [{name: 'orders', data: 'order_id,city,amount\n1,Paris,120\n2,Lyon,60\n3,Nice,20'}];
  await page.evaluate(hash => { location.hash = hash; }, token(undefined, 'two'));
  await page.clock.runFor(4000);
  await asked.answer(reply('The total is 180.'));
  await answers(page, 'The total is 180.');
  await page.clock.runFor(4000);
  await page.locator('#tabstrip .wtab').first().click();
  await expect(page.locator('#sheetcard')).toContainText('Nice');
  await answers(page, 'The total is 180.');
});

test('sheets that changed under a question are read again and it is asked once more on them', async ({page}) => {
  const seen = await openPage(page);
  await expect(page.locator('.starter-question')).toHaveCount(3);
  seen.store.hash = 'c'.repeat(64);
  await follow(page, 'total amount');
  await (await sent(seen.chat)).answer({error: 'the conversation\'s sheets changed; upload them again'}, 409);
  const again = await sent(seen.chat, 2);
  expect(again.body.source_hash).toBe('c'.repeat(64));
  await again.answer(reply('The total is 180.'));
  await answers(page, 'The total is 180.');
  expect(seen.refused).toEqual([]);
});

test('a page whose token has ended, or that carries none, asks to be reloaded and signs nobody in', async ({page}) => {
  for (const hash of [token(Date.now() / 1000 - 10), '', 'pg_x']) {
    const seen = await openPage(page, {hash});
    await expect(failure(page)).toContainText('Reload the page');
    await expect(page.locator('#chatsend')).toBeDisabled();
    expect(seen.signIn).toBe(0);
    await page.goto('about:blank');
    await page.unrouteAll();
  }
});

test('a page whose token had ended opens when the site gives it a new one', async ({page}) => {
  await openPage(page, {hash: token(Date.now() / 1000 - 10)});
  await expect(failure(page)).toContainText('Reload the page');
  await page.evaluate(next => { location.hash = next; }, token(undefined, 'two'));
  await expect(page.locator('.starter-question')).toHaveCount(3);
  await expect(page.locator('#sheetcard')).toContainText('Paris');
});

test('a chat the engine no longer holds asks to be opened again', async ({page}) => {
  await openPage(page, {store: {status: 404}});
  await expect(failure(page)).toContainText('no longer here');
  await expect(button(page, 'New chat')).toHaveCount(0);
});

test('it works in a frame, and a chat opened again shows its turns', async ({page}) => {
  const turns = [keptTurn('turn-key-1', 'total amount', 'The total is 180.')];
  await openPage(page, {turns, framed: true});
  const frame = page.frameLocator('#chat');
  await expect(frame.locator('.turn-answer')).toContainText('The total is 180.');
  await expect(frame.locator('#sheetcard')).toContainText('Paris');
  await expect(frame.locator('.starter-question')).toHaveCount(0);
  await expect(frame.locator('#chatq')).toBeEnabled();
});
