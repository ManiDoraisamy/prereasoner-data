const {test, expect, uploadedJSON} = require('./fixtures.js');

// The home page (index.html), driven as a person drives it: each defect the 2026-12-24 review of it traced. Attaching a
// good file, the demos and the whole way to an answer are release-flow.spec.js's.
const conversation = 'c_0123456789abcdef0123456789abcdef';
const csv = (name, text) => ({name, mimeType: 'text/csv', buffer: Buffer.isBuffer(text) ? text : Buffer.from(text)});
// Not named as the demo's sheet is ("orders").
const sales = csv('sales.csv', 'order_id,city,amount\n1,Paris,120\n2,Lyon,60');
const tiers = csv('tiers.csv', 'tier,rate\nGold,5\nSilver,3');
const notes = csv('notes.pdf', '%PDF-1.7 nothing');
const DEMO = 'total amount in France in US dollars';

// The identity provider. Signing in leaves for its page, where `localStorage.__signed_in` says who comes back signed in:
// '1' for the person of these tests, anything else is another one.
const auth = `
  const uid = () => localStorage.getItem('__signed_in') === '1' ? 'someone' : localStorage.getItem('__signed_in');
  export function getAuth(){ return {get currentUser(){ return uid() ? {uid: uid(), displayName: 'Test User', email: 'test@example.com', providerData: []} : null; }, authStateReady: async () => {}}; }
  export class GoogleAuthProvider { addScope(){} setCustomParameters(){} static credential(){ return {}; } }
  export class OAuthProvider { setCustomParameters(){} }
  export async function signOut(){ localStorage.removeItem('__signed_in'); }
  export async function signInWithRedirect(){ location.href = 'https://accounts.google.com/signin'; await new Promise(() => {}); }
  export async function signInAnonymously(){} export async function signInWithCredential(){} export async function getRedirectResult(){ return null; }
  export async function getIdToken(){ return 'local-dev'; }`;
const database = `
  export function getDatabase(){ return {}; } export function ref(_, path){ return {path}; }
  export function onValue(){ return () => {}; } export function onChildAdded(){ return () => {}; } export function off(){}`;

// Opens the home page. `signedIn`: somebody is; `google`: what Google's sign-in code does, 'loads', 'blocked' or 'silent'.
async function openHome(page, {address = '/', signedIn = false, google = 'loads', question = null} = {}) {
  const serve = body => route => google === 'loads' ? route.fulfill({contentType: 'text/javascript', body})
    : google === 'blocked' ? route.abort('blockedbyclient') : undefined;
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-app.js', serve('export function initializeApp(){ return {}; }'));
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-auth.js', serve(auth));
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-database.js', serve(database));
  await page.route('https://accounts.google.com/**', route => route.fulfill({contentType: 'text/html', body: '<h1>Choose an account</h1>'}));
  await page.route('https://prereasoner.com/logo.png', route => route.fulfill({contentType: 'image/png', body: ''}));
  await page.route('**/config', route => route.fulfill({status: 404, body: ''}));                 // sign-in is Google's, as on the site
  if (signedIn) await page.addInitScript(() => { if (!sessionStorage.getItem('__seen')) { sessionStorage.setItem('__seen', '1'); localStorage.setItem('__signed_in', '1'); } });
  await page.goto(address, {waitUntil: google === 'silent' ? 'commit' : 'load'});                    // a page whose module never comes never loads
  if (google === 'loads') await expect(page.locator('#chips .nm').first()).toBeVisible();          // the demo, or what was restored
  if (question !== null) await box(page).fill(question);
}
const box = page => page.locator('#q');
const ask = page => page.getByRole('button', {name: 'Ask', exact: true});
const attached = page => page.locator('#chips .nm');
const pick = (page, ...files) => page.locator('#file').setInputFiles(files);
const said = page => page.locator('#err');
// The sheets the chat page was given, once the page has left for it.
async function handed(page) {
  await page.waitForURL(/\/reason/);
  return page.evaluate(async () => (await SHEET_HANDOFF.get(SS.TABLES)).map(sheet => ({name: sheet.name, data: sheet.data})));
}
// The chat page, standing still: what the home page handed it is what is tested here.
const still = page => page.route('**/reason', route => route.fulfill({contentType: 'text/html', body: '<!doctype html><script src="/lib/shared.js"></script>'}));

test('the Enter that confirms a composed word asks nothing', async ({page}) => {
  // Japanese, Chinese and Korean are typed through a composer whose Enter picks the word: it sent the half-typed question.
  await still(page);
  await openHome(page, {signedIn: true, question: '売上'});
  for (const composing of [{isComposing: true}, {keyCode: 229}])
    await box(page).evaluate((field, more) => field.dispatchEvent(Object.defineProperty(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true, ...more}),
      'keyCode', {value: more.keyCode || 13})), composing);
  await page.waitForTimeout(300);
  expect(new URL(page.url()).pathname).toBe('/');
  await box(page).press('Enter');
  await page.waitForURL(/\/reason/);
});

test('a refused file is named with its reason, and the good one beside it is attached and asked', async ({page}) => {
  // One refused file kept the good ones off the page and locked Ask until all of them were picked again.
  await still(page);
  await openHome(page, {signedIn: true});
  await pick(page, sales, notes);
  await expect(attached(page)).toHaveText(['sales']);
  await expect(said(page)).toHaveText('“notes.pdf” was not attached: it is not an Excel (.xlsx, .xls) or CSV file.');
  await box(page).fill('total amount');
  await ask(page).click();
  expect((await handed(page)).map(sheet => sheet.name)).toEqual(['sales']);
});

test('files picked while others are still being read join them', async ({page}) => {
  // The second lot threw the first one away.
  await openHome(page);
  await page.evaluate(() => {
    const read = XLSX_READER.readText;                            // a large file takes its time
    XLSX_READER.readText = file => new Promise(done => setTimeout(() => done(read(file)), file.name === 'sales.csv' ? 500 : 0));
    const arrayBuffer = Blob.prototype.arrayBuffer;
    Blob.prototype.arrayBuffer = function () { return new Promise(done => setTimeout(() => done(arrayBuffer.call(this)), this.name === 'sales.csv' ? 500 : 0)); };
  });
  await pick(page, sales);
  await pick(page, tiers);
  await expect(attached(page)).toHaveText(['sales', 'tiers']);
});

test('a file that is no table is refused, whatever its name says', async ({page}) => {
  // A PDF picked under "All files", or renamed, was attached as a table of its bytes.
  await openHome(page);
  const pdf = Buffer.concat([Buffer.from('%PDF-1.7\n'), Buffer.from(Array.from({length: 4000}, (_, at) => at * 7 % 256)), Buffer.from('\n1 0 obj\n<<>>\nendobj')]);
  await pick(page, csv('scan.pdf', pdf));
  await expect(said(page)).toHaveText('“scan.pdf” was not attached: it is not an Excel (.xlsx, .xls) or CSV file.');
  await pick(page, csv('scan.csv', pdf));
  await expect(said(page)).toHaveText('“scan.csv” was not attached: it is not an Excel (.xlsx, .xls) or CSV file.');
  await expect(attached(page)).toHaveCount(0);
});

for (const [what, text, reason] of [
  ['wider', Array.from({length: 1001}, (_, at) => 'c' + at).join(',') + '\n' + Array(1001).fill(1).join(','), 'a sheet may have at most 1,000 columns'],
  ['larger', Array(501).fill('a').map((name, at) => name + at).join(',') + '\n' + (Array(501).fill('1').join(',') + '\n').repeat(2000), 'the sheets of a question may hold at most 1,000,000 cells together']])
  test(`a CSV ${what} than a question reads is refused when it is picked, in words`, async ({page}) => {
    // It was attached, and refused only once its question had been asked in the chat.
    await openHome(page);
    await pick(page, csv('wide.csv', text));
    await expect(said(page)).toHaveText(`“wide.csv” was not attached: ${reason}.`);
    await expect(attached(page)).toHaveCount(0);
  });

test('the same file picked twice is attached once, and another file of its name is told apart', async ({page}) => {
  // Two sheets of one name could never be asked about: the service refused the question, and every retry of it.
  await still(page);
  await openHome(page, {signedIn: true});
  await pick(page, sales);
  await pick(page, sales);
  await expect(attached(page)).toHaveText(['sales']);
  await pick(page, csv('sales.csv', 'order_id,city,amount\n1,Paris,125\n2,Lyon,60'));
  await expect(attached(page)).toHaveText(['sales', 'sales (2)']);
  await box(page).fill('total amount');
  await ask(page).click();
  expect((await handed(page)).map(sheet => sheet.name)).toEqual(['sales', 'sales (2)']);
});

test('a file dropped anywhere on the page is attached, and never opens in its place', async ({page}) => {
  // Dropped beside the field, the file opened in the tab, and the question went with the page.
  await openHome(page, {question: 'total by city'});
  const dropped = () => page.locator('.sitefoot').evaluate((place, {name, text}) => {
    const files = new DataTransfer(); files.items.add(new File([text], name, {type: 'text/csv'}));
    const event = type => new DragEvent(type, {dataTransfer: files, bubbles: true, cancelable: true});
    return ['dragover', 'drop'].map(type => !place.dispatchEvent(event(type)));                    // prevented: the browser does not open it
  }, {name: 'sales.csv', text: sales.buffer.toString()});
  expect(await dropped()).toEqual([true, true]);
  await expect(attached(page)).toHaveText(['sales']);
  await expect(box(page)).toHaveValue('total by city');
});

test.describe('adding a Google Sheet', () => {
  const sheet = {name: 'leads', data: 'lead,city\nAda,Paris\nBo,Lyon', source: {kind: 'google-sheets', warnings: []}};
  // The Google Sheets page, which gives one sheet back, or nothing when it is left.
  const picker = (page, gives) => page.route('**/picker', route => route.fulfill({contentType: 'text/html', body: `<!doctype html><script src="/lib/shared.js"></script>
    <script>(async()=>{${gives ? `await SHEET_HANDOFF.put(SS.PENDING_SHEETS, ${JSON.stringify([sheet])});` : ''} location.replace('/');})()</script>`}));
  const add = async page => {
    await page.getByRole('button', {name: 'Add data'}).click();
    await page.getByRole('button', {name: 'Google Sheets'}).click();
    await page.waitForURL(url => url.pathname === '/');
    await page.waitForLoadState();
  };

  test('keeps the files attached before it, and the question', async ({page}) => {
    // The sheet took their place.
    await picker(page, true);
    await openHome(page, {signedIn: true});
    await pick(page, sales);
    await expect(attached(page)).toHaveText(['sales']);
    await box(page).fill('total by city');
    await add(page);
    await expect(attached(page)).toHaveText(['sales', 'leads']);
    await expect(box(page)).toHaveValue('total by city');
  });

  test('changes nothing when it is called off', async ({page}) => {
    // The demo came back in the place of the person's files.
    await picker(page, false);
    await openHome(page, {signedIn: true});
    await pick(page, sales);
    await expect(attached(page)).toHaveText(['sales']);
    await box(page).fill('total by city');
    await add(page);
    await expect(attached(page)).toHaveText(['sales']);
    await expect(box(page)).toHaveValue('total by city');
  });

  test('leaves the demo and its question behind', async ({page}) => {
    // The demo's question about France stood over the person's own sheet.
    await picker(page, true);
    await openHome(page, {signedIn: true});
    await expect(box(page)).toHaveValue(DEMO);
    await add(page);
    await expect(attached(page)).toHaveText(['leads']);
    await expect(box(page)).toHaveValue('');
  });
});

test('turning back at Google\'s page leaves the question and the files, and asks for no sign-in again', async ({page}) => {
  // The page kept that a question waited for a sign-in: every later visit in the tab went to Google's page at once.
  await openHome(page);
  await pick(page, sales);
  await expect(attached(page)).toHaveText(['sales']);
  await box(page).fill('total by city');
  await ask(page).click();
  await page.waitForURL(/accounts\.google\.com/);
  await page.goto('/');
  await expect(said(page)).toContainText('Google sign-in did not complete');
  await expect(attached(page)).toHaveText(['sales']);
  await expect(box(page)).toHaveValue('total by city');
  await page.goto('/privacy.html');
  await page.goto('/');
  await expect(page.getByRole('button', {name: 'Login'})).toBeEnabled();
  await page.waitForTimeout(500);
  expect(new URL(page.url()).pathname).toBe('/');
  await ask(page).click();                                         // the person's own click goes to Google's page
  await page.waitForURL(/accounts\.google\.com/);
});

test('a question asked before signing in goes on by itself once the person is back signed in', async ({page}) => {
  await still(page);
  await openHome(page);
  await pick(page, sales);
  await expect(attached(page)).toHaveText(['sales']);
  await box(page).fill('total by city');
  await ask(page).click();
  await page.waitForURL(/accounts\.google\.com/);
  await page.addInitScript(() => localStorage.setItem('__signed_in', '1'));
  await page.goto('/');
  expect(await handed(page)).toEqual([{name: 'sales', data: sales.buffer.toString()}]);
  expect(await page.evaluate(() => [sessionStorage.getItem(SS.Q), sessionStorage.getItem(SS.AUTH_ACTION)])).toEqual(['total by city', null]);
});

test('a question on a page opened before another person signed in is not asked as theirs, nor by a reload', async ({page}) => {
  // A browser shares one sign-in between its tabs: the question and the files went to the second person's account.
  await still(page);
  await openHome(page, {signedIn: true});
  await expect(page.locator('#accountwrap')).toBeVisible();
  await pick(page, sales);
  await expect(attached(page)).toHaveText(['sales']);
  await box(page).fill('total by city');
  await page.evaluate(() => localStorage.setItem('__signed_in', 'somebody-else'));
  await ask(page).click();
  await expect(said(page)).toHaveText('Another account has signed in since this page opened. Reload it, then try again.');
  await page.reload();
  await expect(attached(page)).toHaveText(['sales']);
  await expect(box(page)).toHaveValue('total by city');
  await page.waitForTimeout(500);
  expect(new URL(page.url()).pathname).toBe('/');                  // the person reads whose page it is, and presses Ask
  await ask(page).click();
  await page.waitForURL(/\/reason/);
});

test('the page shown again after Google\'s page is not still signing in', async ({page}) => {
  // The browser's Back shows the page as it was left: "Signing in…", its button dead.
  await openHome(page);
  await page.evaluate(() => { window.addEventListener('beforeunload', event => event.stopImmediatePropagation()); });
  await page.route('https://accounts.google.com/**', route => route.abort('aborted'));             // it was left: the page itself stays as it is
  await page.getByRole('button', {name: 'Login'}).click();
  await expect(page.locator('#loginbtn')).toHaveText('Signing in…');
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true})));
  await expect(page.locator('#loginbtn')).toHaveText('Login');
  await expect(page.locator('#loginbtn')).toBeEnabled();
});

for (const google of ['blocked', 'silent'])
  test(`Google's sign-in code ${google}: Login and Ask say why nothing happens`, async ({page}) => {
    // Both did nothing at all.
    await page.clock.install();
    await openHome(page, {google});
    await expect(attached(page)).toHaveText(['orders']);
    const why = 'Sign-in could not load. Check your connection, or whether an extension blocks it, then reload the page.';
    await page.getByRole('button', {name: 'Login'}).click();
    if (google === 'silent') { await expect(page.locator('#loginbtn')).toHaveText('Signing in…'); await page.clock.runFor(16000); }
    await expect(said(page)).toHaveText(why);
    await expect(page.locator('#loginbtn')).toHaveText('Login');
    await ask(page).click();
    if (google === 'silent') { await expect(page.locator('#asking')).toHaveText('Signing you in…'); await page.clock.runFor(16000); }
    await expect(said(page)).toHaveText(why);
    await expect(page.locator('#asking')).toBeEmpty();
    expect(new URL(page.url()).pathname).toBe('/');
  });

test('a browser that blocks storage is told so, at Login and at Ask', async ({page}) => {
  // Login was dead, and the page threw on every load.
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => Object.defineProperty(window, 'sessionStorage', {get() { throw new DOMException('The operation is insecure.', 'SecurityError'); }}));
  await openHome(page);
  const why = 'This browser blocks storage for this site, and signing in needs it. Allow it, then reload the page.';
  await page.getByRole('button', {name: 'Login'}).click();
  await expect(said(page)).toHaveText(why);
  await box(page).fill('total amount');
  await ask(page).click();
  await expect(said(page)).toHaveText(why);
  expect(errors).toEqual([]);
});

test('Ask says what it waits for while the sheets are still on their way', async ({page}) => {
  // Nothing on the page moved until they had arrived.
  await still(page);
  let arrive;
  await page.route('**/api/conversation/sync', async route => {
    await new Promise(done => { arrive = done; });
    await route.fulfill({json: {conversation_id: conversation, source_hash: 'a'.repeat(64), changed: true}});
  });
  await openHome(page, {signedIn: true});
  await expect(page.locator('#accountwrap')).toBeVisible();
  await pick(page, sales);
  await expect.poll(() => !!arrive).toBe(true);
  await box(page).fill('total amount');
  await ask(page).click();
  await expect(page.locator('#asking')).toHaveText('Sending your sheets…');
  await expect(ask(page)).toHaveAttribute('aria-busy', 'true');
  arrive();
  await handed(page);
  expect(await page.evaluate(() => sessionStorage.getItem('pr_conversation_id'))).toBe(conversation);
});

test('signed in, what is attached is sent as it changes, and the question goes to the chat it was sent to', async ({page}) => {
  await still(page);
  const uploads = [];
  await page.route('**/api/conversation/sync', route => {
    const body = uploadedJSON(route.request());
    uploads.push([body.id || '', ...body.tables.map(table => table.name)]);
    return route.fulfill({json: {conversation_id: conversation, source_hash: String(uploads.length).repeat(64), changed: true}});
  });
  await openHome(page, {signedIn: true});
  await expect(page.locator('#accountwrap')).toBeVisible();
  await pick(page, sales, tiers);
  await expect.poll(() => uploads).toEqual([['', 'sales', 'tiers']]);
  await page.getByRole('button', {name: 'Remove tiers', exact: true}).click();
  await expect.poll(() => uploads).toEqual([['', 'sales', 'tiers'], [conversation, 'sales']]);
  await box(page).fill('total amount');
  await ask(page).click();
  await handed(page);
  expect(uploads).toHaveLength(2);
  expect(await page.evaluate(() => sessionStorage.getItem('pr_conversation_id'))).toBe(conversation);
});

test('the sheets a person comes back with are sent at once', async ({page}) => {
  const uploads = [];
  await page.route('**/api/conversation/sync', route => {
    uploads.push(uploadedJSON(route.request()).tables.map(table => table.name));
    return route.fulfill({json: {conversation_id: conversation, source_hash: 'a'.repeat(64), changed: true}});
  });
  await page.addInitScript(() => {
    if (sessionStorage.getItem('__back')) return;
    sessionStorage.setItem('__back', '1');
    sessionStorage.setItem('pr_pending_sheets', JSON.stringify([{name: 'leads', data: 'lead,city\nAda,Paris', source: {kind: 'google-sheets'}}]));
  });
  await openHome(page, {signedIn: true});
  await expect(attached(page)).toHaveText(['leads']);
  await expect.poll(() => uploads).toEqual([['leads']]);
});

test('signing out takes the chat out of the tab', async ({page}) => {
  // The next question of the tab, asked by somebody else, was sent into the chat before it.
  await openHome(page, {signedIn: true});
  await page.evaluate(id => Object.entries({pr_conversation_id: id, pr_orch_history: '[{"role":"user","content":"total"}]', pr_conv_state: '{}', pr_world_q: 'total',
    pr_world_tables: '[{"name":"orders","data":"a\\n1"}]'}).forEach(([key, value]) => sessionStorage.setItem(key, value)), conversation);
  await page.getByRole('button', {name: 'Account'}).click();
  await page.locator('#signoutbtn').click();
  await expect(page.getByRole('button', {name: 'Login'})).toBeVisible();
  const kept = await page.evaluate(() => ['pr_conversation_id', 'pr_orch_history', 'pr_conv_state', 'pr_world_q', 'pr_world_tables'].filter(key => sessionStorage.getItem(key) !== null));
  expect(kept).toEqual([]);
});

test('signing out of the page for CSV files stays on it', async ({page}) => {
  await openHome(page, {signedIn: true, address: '/csv?use=sql'});
  await page.getByRole('button', {name: 'Account'}).click();
  await page.locator('#signoutbtn').click();
  await expect(page.getByRole('button', {name: 'Login'})).toBeVisible();
  expect(new URL(page.url()).pathname + new URL(page.url()).search).toBe('/csv?use=sql');
});

test('a sheet\'s rows and the examples are dialogs: named, closed by Escape, by their button and by a click beside them', async ({page}) => {
  await openHome(page);
  await pick(page, sales);
  await expect(attached(page)).toHaveText(['sales']);
  for (const [open, name] of [[attached(page), 'sales'], [page.getByRole('button', {name: 'More examples'}), 'Example questions']]) {
    const dialog = page.getByRole('dialog', {name});
    for (const close of [() => page.keyboard.press('Escape'), () => dialog.getByRole('button', {name: 'Close'}).click(), () => page.mouse.click(8, 300)]) {
      await open.click();
      await expect(dialog).toBeVisible();
      // The name kept clear of the button that closes it: "Example questions · pick one to load its dat…" ran under it.
      const [title, button] = [await dialog.getByRole('heading').boundingBox(), await dialog.getByRole('button', {name: 'Close'}).boundingBox()];
      expect(title.x + title.width).toBeLessThanOrEqual(button.x);
      await close();
      await expect(dialog).toBeHidden();
      await expect(open).toBeFocused();
    }
  }
});

test('an example question is listed once', async ({page}) => {
  // Three datasets ask one question: it stood in the list three times.
  await openHome(page);
  await page.getByRole('button', {name: 'More examples'}).click();
  const questions = page.locator('#exlist .xq');
  await expect(questions.first()).toBeVisible();
  const listed = await questions.allTextContents();
  expect(listed.length).toBeGreaterThan(5);
  expect(new Set(listed).size).toBe(listed.length);
});

test('the worksheets a workbook\'s import left out are named under the question', async ({page}) => {
  await openHome(page);
  await page.evaluate(() => {
    const read = XLSX_READER.readFile;
    XLSX_READER.readFile = async file => (await read(file)).map(sheet => ({...sheet, source: {kind: 'excel', warnings: [XLSX_READER.leftOutNote([{name: 'Wide', reason: 'more than 1,000 columns'}])]}}));
  });
  await pick(page, sales);
  await expect(page.locator('#upnote')).toHaveText('Worksheets left out: “Wide” (more than 1,000 columns).');
});

test.describe('the list of chats', () => {
  const chats = [{id: 'c_' + '1'.repeat(32), question: 'orders by city', ts: '2026-12-20T10:00:00Z'}, {id: 'c_' + '2'.repeat(32), question: 'sales by month', ts: '2026-12-19T10:00:00Z'}];
  const list = async page => {
    await page.route('**/api/conversations*', route => route.fulfill({json: {conversations: chats}}));
    await openHome(page, {signedIn: true});
    await page.getByRole('button', {name: 'Conversations'}).click();
    await expect(page.locator('.convitem')).toHaveCount(2);
  };
  const why = page => page.locator('.converror');

  test('a chat that does not open says so, and tries again', async ({page}) => {
    // The click did nothing at all.
    await list(page);
    let reads = 0;
    await page.route('**/api/conversation?*', route => { reads += 1; return reads === 1 ? route.fulfill({status: 500, json: {error: 'internal server error'}})
      : route.fulfill({json: {conversation_id: chats[0].id, question: 'orders by city', tables: [{name: 'orders', data: 'a\n1'}], source_hash: 'a'.repeat(64), turns: [], state: null, stale: false}}); });
    await still(page);
    await page.route('**/reason/**', route => route.fulfill({contentType: 'text/html', body: ''}));
    await page.locator('.convitem').first().getByText('orders by city').click();
    await expect(why(page)).toContainText('That chat did not open. Check your connection, then try again.');
    await why(page).getByRole('button', {name: 'Try again'}).click();
    await page.waitForURL(new RegExp('/reason/' + chats[0].id));
  });

  test('a chat deleted elsewhere says so and leaves the list', async ({page}) => {
    await list(page);
    await page.route('**/api/conversation?*', route => route.fulfill({status: 404, json: {error: 'conversation not found'}}));
    await page.locator('.convitem').first().getByText('orders by city').click();
    await expect(why(page)).toContainText('That chat is no longer here. It may have been deleted.');
    await expect(page.locator('.convitem')).toHaveCount(1);
  });

  test('deleting the chat this tab came from leaves the next question and its files where they are', async ({page}) => {
    // The page started anew: both were gone.
    await page.route('**/api/conversations*', route => route.fulfill({json: {conversations: chats}}));
    await page.route('**/api/conversation/delete', route => route.fulfill({json: {deleted: route.request().postDataJSON().id}}));
    await openHome(page, {signedIn: true});
    await pick(page, sales);
    await expect(attached(page)).toHaveText(['sales']);
    await page.evaluate(id => sessionStorage.setItem('pr_conversation_id', id), chats[0].id);
    await box(page).fill('total by city');
    await page.getByRole('button', {name: 'Conversations'}).click();
    page.on('dialog', dialog => dialog.accept());
    await page.locator('.convitem').first().getByRole('button').click();
    await expect.poll(() => page.evaluate(() => sessionStorage.getItem('pr_conversation_id'))).toBe(null);
    await expect(attached(page)).toHaveText(['sales']);
    await expect(box(page)).toHaveValue('total by city');
  });

  test('a chat is a link: reached by the keyboard, opened by Enter, and in a tab of its own', async ({page, context}) => {
    // It was a box that only a mouse could press.
    await list(page);
    const chat = page.getByRole('link', {name: /orders by city/});
    await expect(chat).toHaveAttribute('href', new RegExp('/reason/' + chats[0].id));
    const [tab] = await Promise.all([context.waitForEvent('page'), chat.click({modifiers: ['ControlOrMeta']})]);
    expect(new URL(page.url()).pathname).toBe('/');
    await tab.close();
    await page.route('**/api/conversation?*', route => route.fulfill({status: 404, json: {error: 'conversation not found'}}));
    await chat.press('Enter');
    await expect(why(page)).toContainText('That chat is no longer here.');
  });

  test('a lost connection is said in words, never in the browser\'s own', async ({page}) => {
    await page.route('**/api/conversations*', route => route.abort('failed'));
    await openHome(page, {signedIn: true});
    await page.getByRole('button', {name: 'Conversations'}).click();
    await expect(why(page)).toContainText('Prereasoner could not be reached. Check your connection, then try again.');
    await expect(why(page)).not.toContainText(/fetch/i);
  });
});

test.describe('the page that adds a Google Sheet', () => {
  // Google's own list of sheets, which gives `picks` ('picked' or 'cancelled') as soon as it is shown.
  const picker = picks => `
    window.gapi = {load: (_, then) => then()};
    window.google = {picker: {Action: {CANCELLED: 'cancelled', PICKED: 'picked'}, ViewId: {SPREADSHEETS: 1}, View: class {}, PickerBuilder: class {
      addView(){ return this; } setOAuthToken(){ return this; } setDeveloperKey(){ return this; } setAppId(){ return this; } setOrigin(){ return this; }
      setCallback(then){ this.then = then; return this; } build(){ return {setVisible: () => this.then({action: '${picks}', docs: [{id: 'the-sheet', name: 'Leads'}]})}; } }}};
    window.__gapiOnLoad();`;
  // Back from Google with its leave to read the picked sheet, unless `result` says what came of it instead.
  const signedIn = result => auth.replace('static credential(){ return {}; }', 'static credential(){ return {}; } static credentialFromResult(){ return {accessToken: "the-token"}; }')
    .replace('getRedirectResult(){ return null; }', `getRedirectResult(){ ${result || 'return {};'} }`);
  async function open(page, {list = route => route.fulfill({contentType: 'text/javascript', body: picker('picked')}), module = signedIn(), sheet = null, wait = 'load',
    google = route => route.fulfill({contentType: 'text/html', body: '<h1>Choose an account</h1>'})} = {}) {
    const serve = body => route => body === null ? route.abort('blockedbyclient') : route.fulfill({contentType: 'text/javascript', body});
    await page.route('https://www.gstatic.com/firebasejs/**/firebase-app.js', serve('export function initializeApp(){ return {}; }'));
    await page.route('https://www.gstatic.com/firebasejs/**/firebase-auth.js', serve(module));
    await page.route('https://www.gstatic.com/firebasejs/**/firebase-database.js', serve(database));
    await page.route('https://apis.google.com/js/api.js*', list);
    await page.route('https://www.googleapis.com/drive/v3/files/**', route => {
      const headers = {'access-control-allow-origin': '*', 'access-control-allow-headers': 'authorization'};
      return route.request().method() === 'OPTIONS' ? route.fulfill({status: 204, headers}) : route.fulfill({...sheet, headers});
    });
    await page.route('https://accounts.google.com/**', google);
    await page.goto('/picker', {waitUntil: wait});
  }
  const status = page => page.locator('#msg');
  const twoWaysOn = async page => { await expect(page.getByRole('button', {name: 'Choose a Google Sheet'})).toBeVisible(); await expect(page.getByRole('button', {name: 'Back'})).toBeVisible(); };

  for (const list of ['blocked', 'silent'])
    test(`says so when Google's list of sheets is ${list}`, async ({page}) => {
      // It waited for it for ever.
      await page.clock.install();
      await open(page, {list: list === 'blocked' ? route => route.abort('blockedbyclient') : () => {}, wait: 'commit'});
      if (list === 'silent') { await page.waitForTimeout(500); await page.clock.runFor(31000); }
      await expect(status(page)).toHaveText("Google's list of sheets could not load. Check your connection, or whether an extension blocks it, then try again.");
      await twoWaysOn(page);
    });

  test('says so when Google\'s sign-in code is blocked, and Back goes home', async ({page}) => {
    await open(page, {module: null});
    await expect(status(page)).toHaveText('Sign-in could not load. Check your connection, or whether an extension blocks it, then reload the page.');
    await twoWaysOn(page);
    await page.getByRole('button', {name: 'Back'}).click();
    await page.waitForURL(url => url.pathname === '/');
  });

  test('says in words what the sign-in service names for programs', async ({page}) => {
    // "Google sign-in failed: Firebase: Error (auth/network-request-failed)."
    await open(page, {module: signedIn('throw Object.assign(new Error("Firebase: Error (auth/network-request-failed)."), {code: "auth/network-request-failed"});')});
    await expect(status(page)).toHaveText('The sign-in could not be reached. Check your connection, then try again.');
    await twoWaysOn(page);
  });

  for (const [what, answer, words] of [
    ['is past Google\'s 10 MB', {status: 403, json: {error: {code: 403, message: 'This file is too large to be exported.', errors: [{domain: 'global', reason: 'exportSizeLimitExceeded', message: 'This file is too large to be exported.'}]}}},
      '“Leads” could not be read. It is over 10 MB, the most Google gives another app. Download it from Google Sheets as an Excel file, then attach that file.'],
    ['may not be downloaded', {status: 403, json: {error: {code: 403, errors: [{domain: 'global', reason: 'another'}]}}}, '“Leads” could not be read. Google did not allow it: its owner may have turned off downloading.'],
    ['Google cannot give just now', {status: 500, body: 'x'}, '“Leads” could not be read. Google could not give it just now. Try again in a moment.']])
    test(`says why a sheet that ${what} was not read`, async ({page}) => {
      // Every one of them was "Google export failed (HTTP 403). Check that downloading this Sheet is allowed."
      await open(page, {sheet: answer});
      await expect(status(page)).toHaveText(words);
      await twoWaysOn(page);
    });

  test('goes home when the list is closed', async ({page}) => {
    // It stood there with "No sheet selected." and two buttons to press.
    await open(page, {list: route => route.fulfill({contentType: 'text/javascript', body: picker('cancelled')}), wait: 'commit'});
    await page.waitForURL(url => url.pathname === '/', {timeout: 5000});
  });

  test('shown again by the browser\'s Back, is not still connecting', async ({page}) => {
    await open(page, {module: signedIn('await new Promise(() => {});'), wait: 'commit'});
    await expect(status(page)).toHaveText('Connecting to Google…');
    await page.waitForFunction(() => document.readyState !== 'loading');                      // its script has run
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true})));
    await expect(status(page)).toHaveText('Google sign-in did not complete. Please try again.');
    await twoWaysOn(page);
  });

  test('opened again after Google\'s page was left, goes to Google', async ({page}) => {
    // The next import said that its sign-in had not completed, before it had begun.
    let left = true;
    await open(page, {module: signedIn('return null;'), wait: 'commit', google: route => left ? route.abort('aborted') : route.fulfill({contentType: 'text/html', body: '<h1>Choose an account</h1>'})});
    await expect.poll(() => page.evaluate(() => sessionStorage.getItem('pr_sheets_pending'))).toBe('1');
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true})));
    await twoWaysOn(page);
    left = false;
    await page.goto('/picker', {waitUntil: 'commit'});
    await page.waitForURL(/accounts\.google\.com/);
  });
});

test('an address with nothing at it says so, and leads back', async ({page}) => {
  // Hosting's own page stood there: "Page Not Found", and why a developer might be reading it.
  await page.goto('/404.html');
  await expect(page.getByRole('heading', {level: 1})).toHaveText('Page not found');
  await expect(page.locator('body')).not.toContainText('Firebase');
  await page.getByRole('link', {name: 'Back to the app'}).click();
  await expect(page).toHaveURL(url => url.pathname === '/');
});

test.describe('while Google\'s list of fonts does not answer', () => {
  // The browser drew nothing, and ran no script, for as long as it waited for it: the pages were blank.
  for (const address of ['/', '/reason/c_0123456789abcdef0123456789abcdef', '/picker', '/privacy.html', '/404.html'])
    test(address + ' is drawn', async ({page}) => {
      await page.route(/^https:\/\/(fonts\.googleapis|www\.gstatic)\.com\//, () => {});   // nor its sign-in code: with it the page may leave for another
      await page.goto(address, {waitUntil: 'commit'});
      await expect.poll(() => page.evaluate(() => performance.getEntriesByName('first-contentful-paint').length), {timeout: 5000}).toBe(1);
    });
});
