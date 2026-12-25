const {test, expect} = require('./fixtures.js');
const {orders, book, reply, openChat, sent, trace, answers, follow} = require('./chat-page-harness.js');

// The sheets on the chat page (reason.html), typed in as a person types in them, and what of it reaches the engine: each
// defect the 2026-12-24 review of them traced. The edits a reload keeps and two tabs merge are release-flow.spec.js's.

// A worksheet as the importer writes it (lib/workbook-import.js): two blocks with a blank line between, the labels in
// them indented, a line over the header, and the row of the file each row is.
const report = () => ({name: 'Report', data: 'item,amount\nNorth,\nLamps,120\nTables,60\n,\nSouth,\nLamps,30', import: {
  sourceSheet: 'Report', sourceRange: 'A3:B9', headerRow: 3, dataRows: 5,
  columnBindings: [{name: 'item', column: 'A'}, {name: 'amount', column: 'B'}],
  sourceRows: {encoding: 'ranges', count: 5, ranges: [[0, 4, 3], [3, 8, 2]]},
  titles: [[2, [['A', 'Sales in $000']]]], indentLevels: [[1, 1, 2], [5, 1, 1]]}});
const long = (rows, columns = 2) => ({name: 'Long', data: [Array.from({length: columns}, (_, c) => 'c' + (c + 1)),
  ...Array.from({length: rows}, (_, r) => Array.from({length: columns}, (_, c) => (r + 1) * 10 + c))].map(cells => cells.join(',')).join('\n')});

const tab = (page, name) => page.locator('.wtab', {hasText: name});
const cell = (page, r, c) => page.locator(`#sheetcard td.wbc[data-r="${r}"][data-c="${c}"]`);
const active = page => page.locator('#sheetcard td.wbc.sel');
const headers = page => page.locator('#sheetcard thead th:not(.rn):not(.newcol)');
const stored = async page => (await (await page.request.get('/__state')).json()).source.tables;
const held = page => expect.poll(() => page.evaluate(() => heldInputEdits(convId()))).toBe(true);

// The chat open on `tables` with its first answer in, the sheet of `name` in view.
async function openSheet(page, tables, name = tables[0].name) {
  const chat = await openChat(page, {tables});
  (await sent(chat)).answer(reply('Your total is 180.'));
  await answers(page, 'Your total is 180.');
  await tab(page, name).click();
  await expect(cell(page, 0, 0)).toBeVisible();
  return chat;
}
// Asks again; -> the sheets the question was asked on.
async function askedOn(page, chat) {
  await follow(page, 'and in Paris?');
  await sent(chat, 2);
  return stored(page);
}

test('a row typed under an uploaded sheet goes with the next question', async ({page}) => {
  // The sheet's record still counted the file's rows: every question after it was refused.
  const chat = await openSheet(page, [report()]);
  await cell(page, 5, 0).click();
  await page.keyboard.type('Chairs');
  await page.keyboard.press('Tab');
  await page.keyboard.type('45');
  await page.keyboard.press('Enter');
  const [sheet] = await askedOn(page, chat);
  const {sourceRows, sourceRange, ...kept} = report().import;                          // its place on the file's sheet holds no more
  expect(sheet.import).toEqual({...kept, dataRows: 6});
  expect(sheet.data).toBe(report().data + '\nChairs,45');
});

test('a row deleted from an uploaded sheet goes with the next question, after a reload too', async ({page}) => {
  await openSheet(page, [report()]);
  await cell(page, 2, 0).hover();
  await cell(page, 2, 0).locator('xpath=..').locator('.rowdel').click();
  await expect(cell(page, 2, 0)).toHaveText('South');
  await held(page);
  await page.reload();
  await tab(page, 'Report').click();
  await expect(cell(page, 2, 0)).toHaveText('South');
  await page.getByRole('button', {name: 'Recalculate'}).click();
  await expect.poll(async () => (await stored(page))[0].data).not.toContain('Tables');
  const [sheet] = await stored(page);
  expect(sheet.import).toEqual({...report().import, dataRows: 4,
    sourceRows: {encoding: 'ranges', count: 4, ranges: [[0, 4, 2], [2, 8, 2]]}, indentLevels: [[1, 1, 1], [4, 1, 1]]});
  expect(sheet.data).toBe('item,amount\nNorth,\nLamps,120\n,\nSouth,\nLamps,30');
});

test('one cell typed changes that cell alone, in its sheet and in the others', async ({page}) => {
  // The blank line between a sheet's blocks went with the first cell typed, in every sheet of the chat, and the indents,
  // which count lines, moved to other rows.
  const tiers = {name: 'Tiers', data: 'tier,discount\n"Gold",10%\n\n  Silver,5%\n'};
  const chat = await openSheet(page, [report(), tiers]);
  await cell(page, 4, 1).click();
  await page.keyboard.type('35');
  await page.keyboard.press('Enter');
  const [sheet, other] = await askedOn(page, chat);
  expect(sheet).toEqual({...report(), name: 'report', display_name: 'Report', data: report().data.replace('Lamps,30', 'Lamps,35')});
  expect(other).toEqual({...tiers, name: 'tiers', display_name: 'Tiers'});
});

test('a paste that added columns is undone whole', async ({page}) => {
  // The rows went back and the added columns stayed.
  await openSheet(page, [report()]);
  await cell(page, 0, 1).click();
  await page.evaluate(() => { const clipboardData = new DataTransfer(); clipboardData.setData('text/plain', '1\t2\t3');
    document.activeElement.dispatchEvent(new ClipboardEvent('paste', {clipboardData, bubbles: true, cancelable: true})); });
  await expect(headers(page)).toHaveText(['item', 'amount', 'column 3', 'column 4']);
  await page.keyboard.press('Control+z');
  await expect(headers(page)).toHaveText(['item', 'amount']);
  await expect(cell(page, 0, 1)).toHaveText('');
});

test.describe('a sheet the engine stores under its own name ("Orders", as "orders")', () => {
  // The page looked for its sheet under the name it was given: only a sheet named in lower case was found again.
  const Orders = [{name: 'Orders', data: 'order_id,city,amount\n1,Paris,120\n2,Lyon,60'}];
  const another = (page, more) => page.request.post('/__state', {data: {serveStore: true,
    replaceSource: {tables: [{name: 'orders', data: 'order_id,city,amount\n1,Paris,120\n2,Lyon,95'}]}, ...more}});
  async function type(page, value) {
    await cell(page, 0, 2).click();
    await page.keyboard.type(value);
    await page.keyboard.press('Enter');
  }

  test('an edit made here is merged with another tab\'s', async ({page}) => {
    // The page took the stored sheet for one that had gone, and refused to send either.
    const chat = await openSheet(page, Orders);
    await another(page);
    await type(page, '5');
    const [sheet] = await askedOn(page, chat);
    expect(sheet.data).toBe('order_id,city,amount\n1,Paris,5\n2,Lyon,95');
    (await sent(chat, 2)).answer(reply('The Paris total is 5.', {question: 'and in Paris?', analysis: book(2), value: 5}));
    await answers(page, 'The Paris total is 5.');
    await expect(page.locator('.turn-note').last()).toContainText('amount, row 2: 60 → 95');
  });

  test('an edit not yet asked about is there when the chat is opened from the list', async ({page}) => {
    await openSheet(page, Orders);
    await type(page, '5');
    await held(page);
    await page.request.post('/__state', {data: {serveStore: true}});
    await page.getByRole('button', {name: 'Conversations', exact: true}).click();
    await Promise.all([page.waitForEvent('load'), page.locator('.convitem').first().click()]);
    await page.waitForFunction(() => typeof BOOK !== 'undefined' && BOOK.some(sheet => sheet.name === 'Orders'));   // the store's copy, under the sheet's own name
    await expect.poll(() => page.evaluate(() => BOOK.find(sheet => sheet.name === 'Orders').rows[0].join())).toBe('1,Paris,5');
  });

  test('a currency stated in the chat is shown on its column', async ({page}) => {
    const chat = await openChat(page, {tables: Orders});
    (await sent(chat)).answer(reply('Your total is 180.', {engine: {dataset_semantics: [{table: 'orders', column: 'amount', currency: 'EUR', currency_column: '__currency_for_amount',
      basis: {source: 'conversation', text: 'This is in euros.', attested: true}, supplied_by: 'conversation'}]}}));
    await answers(page, 'Your total is 180.');
    await tab(page, 'Orders').click();
    await expect(headers(page)).toHaveText(['order_id', 'city', /^amount\s*EUR$/]);
  });

  test('undo never puts an older sheet over another tab\'s edit', async ({page}) => {
    // Each step back held the whole sheet it was made on: the other tab's cell went with it, and the next question sent that.
    const chat = await openSheet(page, Orders);
    await type(page, '5');
    await askedOn(page, chat);
    (await sent(chat, 2)).answer(reply('The Paris total is 5.', {question: 'and in Paris?', analysis: book(2), value: 5}));
    await answers(page, 'The Paris total is 5.');
    await another(page);
    await follow(page, 'and in Lyon?');
    (await sent(chat, 3)).answer({error: "the conversation's sheets changed; upload them again", source_hash: 'another'}, 409);
    (await sent(chat, 4)).answer(reply('The Lyon total is 95.', {question: 'and in Lyon?', analysis: book(3), value: 95}));
    await answers(page, 'The Lyon total is 95.');
    await tab(page, 'orders').first().click();
    await expect(cell(page, 1, 2)).toHaveText('95');
    await cell(page, 0, 0).click();
    await page.keyboard.press('Control+z');
    await expect(cell(page, 1, 2)).toHaveText('95');
    await expect(cell(page, 0, 2)).toHaveText('120');
    expect(await page.evaluate(() => EDITED)).toBe(false);
  });
});

test('selecting the whole of a long sheet does not stop the page', async ({page}) => {
  // Each cell of the selection was looked for in the whole page: ten seconds at 2,000 rows.
  await openSheet(page, [long(4000, 12)]);
  await cell(page, 0, 0).click();
  const took = await page.evaluate(() => { const from = performance.now(); selectAll(); return performance.now() - from; });
  expect(took).toBeLessThan(1500);
  await expect(page.locator('#sheetcard td.wbc.insel')).toHaveCount(500 * 12);
});

test('the arrows stop at the last row drawn of a long sheet', async ({page}) => {
  // One further and the keyboard was lost: no cell was selected, and typing went nowhere.
  await openSheet(page, [long(600)]);
  await cell(page, 499, 0).click();
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('ArrowUp');
  await expect(active(page)).toHaveAttribute('data-r', '498');
});

test('a cell typed in while the answer arrives keeps what was typed, and the sheet its place', async ({page}) => {
  // Each step of the answer drew the sheet again: the text was gone, the keys went nowhere, the sheet was at its top.
  const chat = await openSheet(page, [long(300)]);
  await follow(page, 'and in Paris?');
  const asked = await sent(chat, 2);
  await tab(page, 'Long').click();
  await cell(page, 250, 1).click();
  const at = await page.locator('.sheetscroll').evaluate(scroller => scroller.scrollTop);
  expect(at).toBeGreaterThan(1000);
  await page.keyboard.type('12');
  await trace(page, asked.body.turnId, 'status', 'running');
  asked.answer(reply('The Paris total is 120.', {question: 'and in Paris?', analysis: book(2), value: 120}));
  await answers(page, 'The Paris total is 120.');
  await page.keyboard.type('34');
  await page.keyboard.press('Enter');
  await expect(cell(page, 250, 1)).toHaveText('1234');
  await expect(active(page)).toHaveAttribute('data-r', '251');
  expect(await page.locator('.sheetscroll').evaluate(scroller => scroller.scrollTop)).toBeGreaterThanOrEqual(at);
  await expect(tab(page, 'Result')).toBeVisible();                                      // the answer's sheets came meanwhile
});

test('the Enter that accepts a word being composed leaves the cell open', async ({page}) => {
  await openSheet(page, orders);
  await cell(page, 0, 1).dblclick();
  for (const composing of [{isComposing: true}, {keyCode: 229}]) {
    await page.evaluate(more => document.activeElement.dispatchEvent(Object.defineProperty(
      new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true, isComposing: !!more.isComposing}),
      'keyCode', {value: more.keyCode || 13})), composing);
    await expect(cell(page, 0, 1)).toHaveClass(/\bediting\b/);
  }
  await page.keyboard.press('Enter');
  await expect(page.locator('#sheetcard td.editing')).toHaveCount(0);
});

test('text copied from a step\'s source is that text as it reads, not the cell last clicked', async ({page, context}) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await openSheet(page, orders, 'Result');
  await cell(page, 0, 0).click();
  const source = page.locator('#sheetcard .vsql');
  if (!await source.isVisible()) await page.locator('.srcmain').click();
  await source.click();
  await source.evaluate(code => { const range = document.createRange(); range.selectNodeContents(code); getSelection().removeAllRanges(); getSelection().addRange(range); });
  await page.keyboard.press('Control+c');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('SELECT SUM(amount) AS total FROM orders');
});

test.describe('reference data', () => {
  const tiers = {name: 'city', columns: ['city', 'country'], rows: [['Paris', 'France'], ['Lyon', 'France']]};
  // The person's saved reference tables, as the service keeps them; `reads` answers each read of the list, the last for
  // every later one. -> what was saved.
  async function references(page, {reads = [200], generate} = {}) {
    const saves = [];
    let read = 0;
    await page.route(url => url.pathname === '/api/master', route => {
      if (route.request().method() === 'POST') { saves.push(route.request().postDataJSON()); return route.fulfill({json: {ok: true}}); }
      if (new URL(route.request().url()).searchParams.get('name')) return route.fulfill({json: tiers});
      const status = reads[Math.min(read++, reads.length - 1)];
      return route.fulfill(status === 200 ? {json: {tables: [{name: 'city'}]}} : {status, json: {error: 'internal server error'}});
    });
    await page.route('**/api/master/generate', generate || (route => route.abort()));
    return saves;
  }
  const more = async (page, action) => { await page.getByRole('button', {name: 'More actions'}).click(); await page.locator('#popmenu').getByRole('button', {name: action}).click(); };
  const toast = page => page.locator('#wbtoast');

  for (const [reads, words] of [[[500, 200], null], [[500], 'Your saved reference data could not be read just now, so this answer does not use “city”. Ask again in a moment.']])
    test(`one that could not be read is not written over${words ? ', and the answer says it went without' : ' once it can'}`, async ({page}) => {
      // The failed read counted as "nothing is saved": two cells begun here replaced the whole saved table.
      const saves = await references(page, {reads});
      const chat = await openSheet(page, orders);
      await page.evaluate(() => addMasterSheet('city', ['city', 'region'], [['Paris', 'IDF']], false, true));
      await follow(page, 'and in Paris?');
      await sent(chat, 2);
      expect(saves).toEqual([]);
      await (words ? expect(toast(page)).toHaveText(words) : expect(toast(page)).toHaveCount(0));
    });

  test('Autofill\'s box closes on Escape and on a click beside it', async ({page}) => {
    await references(page);
    await openSheet(page, orders, 'city');
    for (const leave of [() => page.keyboard.press('Escape'), () => page.mouse.click(5, 5)]) {
      await more(page, 'Autofill');
      await expect(page.locator('#genta')).toBeFocused();
      await leave();
      await expect(page.locator('#genmodal')).toHaveCount(0);
    }
  });

  test('Autofill that the service refuses says why at once', async ({page}) => {
    // The button read "Filling…" for three minutes, and no word came.
    await references(page, {generate: route => route.fulfill({status: 413, json: {error: 'a table to fill may hold 250 rows and 32 columns at most'}})});
    await openSheet(page, orders, 'city');
    await more(page, 'Autofill');
    await page.locator('#genmodal .genrun').click();
    await expect(toast(page)).toHaveText('“city” was not filled. A table to fill may hold 250 rows and 32 columns at most.');
    await expect(page.getByText('Filling…')).toHaveCount(0);
  });

  test('a file put in its place is read as one attached to a question', async ({page}) => {
    // A semicolon file came as one column, and Excel's plain CSV lost its accents.
    await references(page);
    await openSheet(page, orders, 'city');
    const chooser = page.waitForEvent('filechooser');
    await more(page, 'Upload');
    await (await chooser).setFiles({name: 'cities.csv', mimeType: 'text/csv', buffer: Buffer.from('city;région;part\nParis;Île-de-France;1,5\n', 'latin1')});
    await expect(headers(page)).toHaveText(['city', 'région', 'part']);
    await expect(cell(page, 0, 1)).toHaveText('Île-de-France');
    await expect(cell(page, 0, 2)).toHaveText('1.5');
    const wrong = page.waitForEvent('filechooser');
    await page.locator('.mactions').getByRole('button', {name: 'Upload'}).click();
    await (await wrong).setFiles({name: 'cities.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.7')});
    await expect(toast(page)).toContainText('“cities.pdf” was not read');
    await expect(cell(page, 0, 1)).toHaveText('Île-de-France');
  });

  test('a new column\'s name takes the paste, and stays while the answer arrives', async ({page}) => {
    // The paste went into the cell last clicked, and a step of the answer closed the name half typed.
    await references(page);
    const chat = await openSheet(page, orders);
    await follow(page, 'and in Paris?');
    const asked = await sent(chat, 2);
    await tab(page, 'city').click();
    await cell(page, 0, 1).click();
    await page.locator('#sheetcard th.newcol').click();
    const name = page.locator('.colnameedit');
    await expect(name).toBeFocused();
    const kept = await name.evaluate(input => { const clipboardData = new DataTransfer(); clipboardData.setData('text/plain', 'Region');
      return input.dispatchEvent(new ClipboardEvent('paste', {clipboardData, bubbles: true, cancelable: true})); });
    expect(kept).toBe(true);                                                             // the browser's own paste goes on, into the name
    await expect(cell(page, 0, 1)).toHaveText('France');
    await page.keyboard.type('Reg');
    asked.answer(reply('The Paris total is 120.', {question: 'and in Paris?', analysis: book(2), value: 120}));
    await answers(page, 'The Paris total is 120.');
    await page.keyboard.type('ion');
    await page.keyboard.press('Enter');
    await expect(headers(page)).toHaveText(['city', 'country', 'Region']);
    await cell(page, 0, 0).click();
    await page.keyboard.press('Control+z');
    await expect(headers(page)).toHaveText(['city', 'country']);
  });
});

test('the tab of the sheet in view stays in sight', async ({page}) => {
  const region = n => ({name: `Orders of the region ${n}`, data: 'city,amount\nParis,' + n});
  const chat = await openChat(page, {tables: Array.from({length: 8}, (_, n) => region(n + 1))});
  const result = tab(page, 'Result'), arrows = page.locator('.tabarrow');
  (await sent(chat)).answer(reply('Your total is 180.'));
  await answers(page, 'Your total is 180.');
  await expect(result).toHaveClass(/active/);
  await expect(result).toBeInViewport({ratio: 1});
  // the page's font, once it is in, draws every tab wider: the one in view was left past the end of the strip
  await page.addStyleTag({content: '.wtab{letter-spacing:1px}'});
  await page.evaluate(() => document.fonts.dispatchEvent(new Event('loadingdone')));
  await expect(result).toBeInViewport({ratio: 1});
  await page.setViewportSize({width: 1100, height: 700});
  await expect(result).toBeInViewport({ratio: 1});
  await expect(arrows.first()).toBeEnabled();
  // it is one surface with its sheet, over the strip's whole height; it was a white box in the middle of it
  const [strip, inView] = await Promise.all([page.locator('.tabsbar').boundingBox(), result.boundingBox()]);
  expect(Math.round(inView.height)).toBe(Math.round(strip.height));
});

test('with every sheet in sight the strip has no arrows', async ({page}) => {
  await openSheet(page, orders);
  for (const arrow of await page.locator('.tabarrow').all()) await expect(arrow).toBeHidden();
});
