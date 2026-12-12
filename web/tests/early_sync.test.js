// The home page sends picked sheets to a conversation at once (syncPicked), so the engine prepares them while the
// question is typed, and Ask keeps that conversation only while its sheets are the ones sent (syncedConversation).
// Runs the page's own code (index.html, workbook-conversations.js) in a VM with fetch stubbed.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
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
  between(conversations, 'async function sheetsFingerprint', 'function uploadRecord'),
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
    fetch: async (url, init) => {
      const body = JSON.parse(init.body);
      sent.push({ url, body });
      return { ok: true, status: 200, json: async () => ({ conversation_id: body.id || `c_${String(sent.length).padStart(32, '0')}`, source_hash: `h${sent.length}` }) };
    },
  });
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

  // The page wires it: on a file pick, a chip's removal, and the picker's return once signed in; Ask keeps it.
  assert(html.includes('SHEETS=next; isSample=false; renderChips(); syncPicked();'));
  assert(html.includes('renderChips();syncPicked();});'));
  assert(html.includes('await RESTORED;syncPicked();'));
  assert(html.includes("if(synced)sessionStorage.setItem('pr_conversation_id',synced.conversation_id);"));

  // A user the home page opens signed in as is published as window.__uid, which syncPicked reads: the page restored
  // the user with auth.authStateReady() alone, only ensureSignedIn published one, and a returning user's picked file
  // was sent only at Ask (2026-12-12). firebase-init.js runs here with its Firebase modules stubbed.
  assert(html.includes('const user=await restoredUser();if(user){showSignedIn(user);await RESTORED;syncPicked();}'),
    'the home page restores its user through restoredUser before the early sync');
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
  console.log('early sync: passed');
})().catch(error => { console.error(error); process.exit(1); });
