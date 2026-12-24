// firebase-init.js — Firebase app init + auth + the live RTDB run subscription (ES module).
// Pages load it with <script type="module"> and it BRIDGES to the pages' classic inline
// scripts by publishing window.ensureToken / window.subscribeRun / window.__uid — the same
// contract the pages have always used. The config lives in lib/config.js (public identifiers).
import { initializeApp } from "https://www.gstatic.com/firebasejs/10.12.0/firebase-app.js";
import { getAuth, GoogleAuthProvider, OAuthProvider, signInWithRedirect, getRedirectResult, getIdToken, signInAnonymously, signInWithCredential, signOut } from "https://www.gstatic.com/firebasejs/10.12.0/firebase-auth.js";
import { getDatabase, ref, onValue as watchValue, onChildAdded as watchChild, off } from "https://www.gstatic.com/firebasejs/10.12.0/firebase-database.js";
import { firebaseConfig, AUTH_PROVIDER } from "./config.js";
import './result-wire.js';

function watch(watcher,target,cb,handler){
  return watcher(target,snapshot=>{
    try{
      const value=window.RESULT_WIRE.decode(snapshot.val());
      handler({key:snapshot.key,val:()=>value});
    }catch(error){
      console.warn('Live result could not be decoded',error.message);
      if(cb.onTransportError)cb.onTransportError('Live result is incomplete. Recovering the authoritative response…');
    }
  });
}

export const app = initializeApp(firebaseConfig);
export const auth = getAuth(app);
export const db = getDatabase(app);

// A fresh Firebase ID token for the signed-in user (the engine verifies it server-side;
// the per-user Postgres schema = the verified Google sub). Only for the account the page opened as (window.__uid): the
// tabs of a browser share one sign-in, and after another account had signed in in another tab, this one's next question
// went with that account's token, and its chat's sheets into that account (2026-12-24).
window.ensureToken = async () => {
  if (!auth.currentUser) throw new Error('Your sign-in has expired. Reload Prereasoner, then try again.');
  sameAccount();
  return getIdToken(auth.currentUser);
};
function sameAccount() {
  if (window.__uid && window.__uid !== auth.currentUser.uid) throw new Error('Another account has signed in since this page opened. Reload it, then try again.');
}

// Subscribe to the live reasoning trace the Cloud Run service streams to /runs/{uid}/{jobId}
// (decoupled from the 60s HTTP proxy timeout — a slow lazy Wikidata fill can exceed it).
// onChildAdded(resolve/views) fires once per slide/view as it completes; onValue tracks
// status/result/clarify/error. Returns an unsubscribe fn so the caller can detach on
// done / fallback. Reads are allowed only for uid === auth.uid (database.rules.json).
window.subscribeRun = (uid, jobId, cb) => {
  const onValue=(target,handler)=>watch(watchValue,target,cb,handler);
  const onChildAdded=(target,handler)=>watch(watchChild,target,cb,handler);
  const base = ref(db, `runs/${uid}/${jobId}`);
  const at = node => ref(db, `runs/${uid}/${jobId}/${node}`);   // one node under this run's trace path
  const convRef = at('conversation_id');
  const statusRef = at('status');
  const resolveRef = at('resolve');
  const viewsRef = at('views');
  const executionRef = at('execution');
  const analysisRef = at('analysis');
  const resultRef = at('result');
  const datasetSemanticsRef = at('dataset_semantics');
  const clarifyRef = at('clarify');
  const presentRef = at('present');
  const errorRef = at('error');
  const checkRef = at('check');                                   // the answer's mark (engine/tables.py answer_check)
  const questionRef = at('question');
  const mcolsRef = at('mcols');                                   // master-data GENERATE stream: header + one child per row
  const mrowsRef = at('mrows');
  const uConv = onValue(convRef, s => { const v = s.val(); if (v != null && cb.onConversation) cb.onConversation(v); });
  const uStatus = onValue(statusRef, s => { const v = s.val(); if (v != null && cb.onStatus) cb.onStatus(v); });
  const uResolve = onChildAdded(resolveRef, s => { if (cb.onResolve) cb.onResolve(s.key, s.val()); });
  const uView = onChildAdded(viewsRef, s => { if (cb.onView) cb.onView(s.key, s.val()); });
  const uExecution = onValue(executionRef, s => { const v = s.val(); if (v && cb.onExecution) cb.onExecution(v); });
  const uAnalysis = onValue(analysisRef, s => { const v = s.val(); if (v && cb.onAnalysis) cb.onAnalysis(v); });
  const uResult = onValue(resultRef, s => { const v = s.val(); if (v && cb.onResult) cb.onResult(v); });
  const uDatasetSemantics = onValue(datasetSemanticsRef, s => {
    const v = s.val(); if (cb.onDatasetSemantics) cb.onDatasetSemantics(Array.isArray(v) ? v : []);
  });
  const uQuestion = onValue(questionRef, s => { const v = s.val(); if (v != null && cb.onQuestion) cb.onQuestion(v); });
  const uClarify = onValue(clarifyRef, s => { const v = s.val(); if (v && cb.onClarify) cb.onClarify(v); });
  const uPresent = onValue(presentRef, s => { const v = s.val(); if (v && cb.onPresent) cb.onPresent(); });
  const uError = onValue(errorRef, s => { const v = s.val(); if (v != null && cb.onError) cb.onError(v); });
  const uCheck = onValue(checkRef, s => { const v = s.val(); if (v && cb.onCheck) cb.onCheck(v); });
  const uMcols = onValue(mcolsRef, s => { const v = s.val(); if (v && cb.onMasterCols) cb.onMasterCols(v); });
  const uMrow = onChildAdded(mrowsRef, s => { if (cb.onMasterRow) cb.onMasterRow(s.key, s.val()); });
  return () => { try { uConv(); uStatus(); uResolve(); uView(); uExecution(); uAnalysis(); uResult(); uDatasetSemantics(); uQuestion(); uClarify(); uPresent(); uError(); uCheck(); uMcols(); uMrow(); off(base); } catch(_){} };
};

// Subscribe to an ORCHESTRATED turn at /runs/{uid}/{turnId}: the Gemini front-door announces each engine
// call it makes (calls/{i} = {jobId, question}) so the browser can subscribe to that call's own live trace
// via subscribeRun, plus the final `reply` (Gemini's text) and terminal `status`. Same ownership rules as
// subscribeRun (reads gated to auth.uid). Returns an unsubscribe fn.
window.subscribeTurn = (uid, turnId, cb) => {
  const onValue=(target,handler)=>watch(watchValue,target,cb,handler);
  const onChildAdded=(target,handler)=>watch(watchChild,target,cb,handler);
  const base = ref(db, `runs/${uid}/${turnId}`);
  const at = node => ref(db, `runs/${uid}/${turnId}/${node}`);
  const uStatus = onValue(at('status'), s => { const v = s.val(); if (v != null && cb.onStatus) cb.onStatus(v); });
  const uCalls = onChildAdded(at('calls'), s => { if (cb.onCall) cb.onCall(s.key, s.val()); });
  const uReply = onValue(at('reply'), s => { const v = s.val(); if (v != null && cb.onReply) cb.onReply(v); });
  const uConv = onValue(at('conversation_id'), s => { const v = s.val(); if (v && cb.onConversation) cb.onConversation(v); });
  const uError = onValue(at('error'), s => { const v = s.val(); if (v != null && cb.onError) cb.onError(v); });
  return () => { try { uStatus(); uCalls(); uReply(); uConv(); uError(); off(base); } catch(_){} };
};

// Google sign-in as a same-tab REDIRECT (no button, no popup blockers): completes a pending
// redirect if we are returning from Google, otherwise starts one. Resolves to the uid when
// signed in (also published as window.__uid), or null when the page is about to navigate away.
// `asked`: the person pressed a button for it, so a sign-in they backed out of before is no reason to refuse this one.
export async function ensureSignedIn({asked=false}={}){
  // LOCAL DEV bypass (localhost only): sessionStorage.setItem('pr_test_auth','1') skips Google
  // sign-in and sends a dummy bearer token. Pair with AUTH_TEST_SUB on the engine, which then
  // skips token verification. When the flag is unset, ask the local dev server: the orchestrator
  // (localhost:8090) serves GET /config with authMode "test" when it proxies a local engine —
  // auto-bypass so the click-through from the home page just works. The Firebase Hosting
  // emulator has no /config (404) -> normal Google sign-in. No effect on any deployed origin.
  if (location.hostname === 'localhost' || location.hostname === '127.0.0.1') {
    let t = sessionStorage.getItem('pr_test_auth');
    if (t == null) {
      try {
        const c = await fetch('/config', { cache: 'no-store' }).then(r => r.ok ? r.json() : null);
        if (c && c.authMode === 'test') t = '1';
      } catch (_) {}
    }
    if (t) { window.ensureToken = async () => 'local-dev'; window.__uid = 'local-dev'; return 'local-dev'; }
  }
  // A Community deployment has only ANONYMOUS auth: its Hosting domain can never be a registered
  // Google redirect URI, and no public API can create the OAuth client the google.com provider
  // demands. The uid and ID token are real either way, so everything downstream is unchanged --
  // only how the user acquires them differs. No redirect, no pending flag, no loop breaker.
  if (AUTH_PROVIDER === 'anonymous') {
    await auth.authStateReady();
    if (!auth.currentUser) await signInAnonymously(auth);
    window.__uid = auth.currentUser.uid;
    return auth.currentUser.uid;
  }
  // A Prereasoner conversation link opened from an Excel session may explicitly request the
  // same Microsoft identity used by that add-in. This preserves owner-scoped conversation access
  // without matching accounts by email or merging unrelated Google/Microsoft identities.
  const selectedProvider = new URLSearchParams(location.search).get('auth') === 'microsoft'
    ? 'microsoft' : 'google';
  if (selectedProvider === 'microsoft' && auth.currentUser &&
      !auth.currentUser.providerData.some(item => item.providerId === 'microsoft.com')) {
    await signOut(auth);
  }
  let redirectErr = null;
  try { await getRedirectResult(auth); } catch (e) { redirectErr = e; }   // completes the sign-in when returning from Google
  await auth.authStateReady();
  if (!auth.currentUser) {
    // LOOP BREAKER: if we set the pending flag before redirecting and came back STILL signed
    // out, the redirect flow failed (cancelled, or the browser dropped the pending sign-in).
    // Never re-redirect in that state — throw so the page can show a retry UI instead of
    // bouncing the user to the Google account chooser forever.
    const pendingKey = `pr_auth_pending_${selectedProvider}`;
    if (!asked && sessionStorage.getItem(pendingKey)) {
      sessionStorage.removeItem(pendingKey);
      if (redirectErr) console.warn('Sign-in did not complete', redirectErr.code || redirectErr.message);
      throw new Error(`${selectedProvider === 'microsoft' ? 'Microsoft' : 'Google'} sign-in did not complete. Please try again.`);
    }
    sessionStorage.setItem(pendingKey, '1');
    const provider = selectedProvider === 'microsoft' ? new OAuthProvider('microsoft.com') : new GoogleAuthProvider();
    if (selectedProvider === 'microsoft') {
      provider.setCustomParameters({prompt: 'select_account'});
    }
    await signInWithRedirect(auth, provider); return null;  // -> identity provider -> back here
  }
  sessionStorage.removeItem(`pr_auth_pending_${selectedProvider}`);
  sameAccount();                                          // a home page open since before the other account signed in
  window.__uid = auth.currentUser.uid;
  return auth.currentUser.uid;
}

// The Google Sheets add-on's sidebar (sheets-addon/Sidebar.html) imports this module from
// chat.prereasoner.com for the live trace. It cannot show Google's sign-in page, so the add-on hands
// over the user's Google access token and this exchanges it for the same Firebase account a web
// sign-in reaches (the Google provider, the same uid). Always the host's account: a sidebar that
// still holds another account's session is signed in again.
export async function signInWithHostToken(accessToken){
  await auth.authStateReady();
  const result = await signInWithCredential(auth, GoogleAuthProvider.credential(null, accessToken));
  window.__uid = result.user.uid;
  return result.user.uid;
}

// The signed-in user's Firebase ID token: the Sheets sidebar uploads a sheet with it, straight to the API. None where the
// sidebar of a sheet open under another account has signed in since: the add-on's script then uploads, as its own account.
export async function hostIdToken(){
  await auth.authStateReady();
  const user = auth.currentUser;
  return user && user.uid === window.__uid ? getIdToken(user) : null;
}

// The user a page that opens signed in already is signed in as, published as window.__uid as ensureSignedIn publishes
// one; null when signed out. The home page restores it on load, and its early sync (syncPicked) sends a picked file
// only for a published user: before this, a returning user's file was sent only at Ask (2026-12-12).
export async function restoredUser(){
  await auth.authStateReady();
  if (auth.currentUser) window.__uid = auth.currentUser.uid;
  return auth.currentUser;
}

export async function signOutUser(){
  await signOut(auth);
  window.__uid = null;
}
