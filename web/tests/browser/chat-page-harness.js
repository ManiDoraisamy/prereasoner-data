const {expect} = require('./fixtures.js');

// The chat page (reason.html) opened as a person opens it, for the specs that drive it: a question's request waits for the
// test to answer it (`asked`), and its live trace is a stand-in Realtime Database the test writes, whose values outlive a
// reload as the service's do.
const conversation = 'c_0123456789abcdef0123456789abcdef';
const orders = [{name: 'orders', data: 'order_id,city,amount\n1,Paris,120\n2,Lyon,60'}];
const book = (n, name = 'total sales') => ({analysis_id: 'a_' + String(n).repeat(32), revision: 1, slug: name.replace(/ /g, '_'), display_name: name, action: 'create'});
const view = value => ({name: 'total', op: 'group_agg', label: 'total', sql: 'SELECT SUM(amount) AS total FROM orders', columns: ['total'], rows: [[value]], is_output: true});
// The chat service's reply to an answered question, and the turn the server keeps of it.
const reply = (words, {question = 'total amount', analysis = book(1), value = 180, check = null, engine = {}} = {}) => ({reply: words, conversation_id: conversation,
  history: [{role: 'user', content: question}, {role: 'assistant', content: words}],
  traces: [{jobId: 'job-' + analysis.analysis_id.slice(2, 4), question: 'the sum of ' + question, engine: {status: 'answered', views: [view(value)],
    answer: {columns: ['total'], rows: [[value]]}, analysis, check, execution: {actual: 'python', verified: false}, ...engine}}]});
const keptTurn = (key, question, words, more = {}) => ({key, seq: 1, question, status: 'answered', reply: words, analysis: null, check: null, retry: null, ...more});

const database = `
  const saved = () => JSON.parse(localStorage.getItem('__rtdb') || '{}'), watchers = new Set();
  const snapshot = (key, value) => ({key, val: () => value === undefined ? null : value});
  function deliver(watcher, all, only) {
    if (!watcher.children) { if (!only || only === watcher.path) watcher.cb(snapshot(watcher.path.split('/').pop(), all[watcher.path])); return; }
    Object.keys(all).filter(path => path.startsWith(watcher.path + '/') && (!only || only === path)).forEach(path => {
      const key = path.slice(watcher.path.length + 1);
      if (!key.includes('/') && !watcher.seen.has(key)) { watcher.seen.add(key); watcher.cb(snapshot(key, all[path])); }
    });
  }
  function watch(watcher) {
    watchers.add(watcher);
    setTimeout(() => { if (watchers.has(watcher)) deliver(watcher, saved()); }, 0);
    return () => watchers.delete(watcher);
  }
  window.__trace = (path, value) => { const all = saved(); all[path] = value; localStorage.setItem('__rtdb', JSON.stringify(all));
    [...watchers].forEach(watcher => deliver(watcher, all, path)); };
  export function getDatabase(){ return {}; }
  export function ref(_, path){ return {path}; }
  export function onValue(target, cb){ return watch({path: target.path, cb}); }
  export function onChildAdded(target, cb){ return watch({path: target.path, cb, children: true, seen: new Set()}); }
  export function off(){}`;
// Who is signed in, in every tab of the browser, as Firebase shares it: `localStorage.__account`, nobody where it is ''.
const auth = `
  const account = () => localStorage.getItem('__account') ?? 'local-dev';
  export function getAuth(){ return {get currentUser(){ return account() ? {uid: account(), displayName: 'Test User', email: 'test@example.com', providerData: []} : null; },
    authStateReady: async () => {}}; }
  export class GoogleAuthProvider { addScope(){} static credential(){ return {}; } }
  export class OAuthProvider { setCustomParameters(){} }
  export async function signOut(){} export async function signInWithRedirect(){} export async function signInAnonymously(){}
  export async function signInWithCredential(){} export async function getRedirectResult(){ return null; }
  export async function getIdToken(user){ return user.uid; }`;

// Moves the page's clock on until `shown` holds, a second of the real one between steps: a read of the server the page gives
// four seconds needs some.
const later = (page, shown) => expect(async () => { await page.clock.runFor(3000); await shown({timeout: 1000}); }).toPass({timeout: 20000});

// Opens the chat page on a question asked from the home page, or at `address`. -> {asked, turns, storage(), trace()}:
// `asked`, each question the page sent, {body, answer(json, status), lose(), gateway()}; `turns`, what the server keeps of
// the chat, null where it cannot be read.
async function openChat(page, {question = 'total amount', tables = orders, address = '/reason', turns = []} = {}) {
  const chat = {asked: [], turns, turnReads: 0};
  const serve = body => route => route.fulfill({contentType: 'text/javascript', body});
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-app.js', serve('export function initializeApp(){ return {}; }'));
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-auth.js', serve(auth));
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-database.js', serve(database));
  await page.route('**/config', route => route.fulfill({status: 404, body: ''}));            // sign-in is Google's, as on the site
  await page.addInitScript(({question, tables}) => {
    localStorage.setItem('pr_chat', '1');
    if (sessionStorage.getItem('__opened')) return;
    sessionStorage.setItem('__opened', '1');
    if (question) sessionStorage.setItem('pr_world_q', question);
    if (tables) sessionStorage.setItem('pr_world_tables', JSON.stringify(tables));
  }, {question, tables});
  await page.route('**/chat', route => {
    const end = response => route.fulfill(response).catch(() => {});            // a page reloaded meanwhile has left it
    chat.asked.push({body: route.request().postDataJSON(), answer: (json, status = 200) => end({status, json}),
      lose: () => route.abort('failed').catch(() => {}), gateway: () => end({status: 504, contentType: 'text/html', body: '<html>upstream request timeout</html>'})});
  });
  await page.route('**/api/conversation/turns?id=*', route => {
    chat.turnReads += 1;
    if (!chat.turns) return route.fulfill({status: 404, json: {error: 'conversation not found'}});
    return route.fulfill({json: {conversation_id: new URL(route.request().url()).searchParams.get('id'), turns: chat.turns}});
  });
  await page.goto(address);
  return chat;
}
const sent = async (chat, count = 1) => { await expect.poll(() => chat.asked.length).toBe(count); return chat.asked[count - 1]; };
const trace = (page, id, node, value) => page.evaluate(([path, value]) => window.__trace(path, value), [`runs/local-dev/${id}/${node}`, value]);
const turn = page => page.locator('.turn-pair').last();
const failure = page => turn(page).locator('.turn-failure .answer.error');
const button = (page, name) => page.locator('#thread').getByRole('button', {name, exact: true});
// Another person signs in, in another tab of this browser; '' for a sign-in that ran out, null once it is back.
const account = (page, uid) => page.evaluate(uid => uid === null ? localStorage.removeItem('__account') : localStorage.setItem('__account', uid), uid);
async function answers(page, words) {
  await expect(turn(page).locator('.turn-answer')).toContainText(words);
  await expect(page.locator('.turn-failure')).toHaveCount(0);
}
async function follow(page, question) {
  await page.locator('#chatq').fill(question);
  await page.locator('#chatq').press('Enter');
}

module.exports = {conversation, orders, book, view, reply, keptTurn, later, openChat, sent, trace, turn, failure, button, account, answers, follow};
