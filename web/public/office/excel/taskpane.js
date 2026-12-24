import {initializeApp} from 'https://www.gstatic.com/firebasejs/10.12.0/firebase-app.js';
import {getAuth, OAuthProvider, onAuthStateChanged, signInWithCredential, getIdToken} from 'https://www.gstatic.com/firebasejs/10.12.0/firebase-auth.js';
import {getDatabase, ref, onValue} from 'https://www.gstatic.com/firebasejs/10.12.0/firebase-database.js';
import {firebaseConfig} from '../../lib/config.js';
import {importWorkbook, onCellEdit, readActiveSheet, readWorkbook, readWorkbookSchema, requestBody, syncRequest, workbookKey} from './host.js';
import {credentialForDialog} from './auth-bridge.js';
import {explainMicrosoftAuthError} from './auth-errors.js';
import {finishFromTrace, streamResponse, traceStart} from './turn-bridge.js';

// The Excel task pane: the panel the Google Sheets sidebar shares (lib/side-panel.js), over the workbook Office.js reads
// (host.js), with the pane's own Microsoft sign-in and the list of earlier conversations the ribbon opens.
const app = initializeApp(firebaseConfig, 'prereasoner-excel');
const auth = getAuth(app);
const database = getDatabase(app);
const $ = id => document.getElementById(id);
const {turnUrl, historyHtml, create} = window.PrereasonerSidePanel;
const renderer = window.PrereasonerTurnRenderer;
const REASON_BASE = 'https://chat.prereasoner.com/reason/';

const panel = create({
  client: 'prereasoner-excel-addon', noun: 'workbook', file: 'workbook', errorText: renderer.failureText,
  url: chatUrl, suggest: schema => api('/chat/suggestions', schema),
  headers: readWorkbookSchema, read: readWorkbook, tables: importWorkbook,
  restore, upload, send, save, clear
});

function token() {
  if (!auth.currentUser) throw new Error('Sign in to Prereasoner to continue.');
  return getIdToken(auth.currentUser);
}

// ``body``: what a POST carries; without one, the path is read. ``answered``: HTTP statuses the caller handles itself;
// their body comes back with its ``status``. A failed request's error says whether it ends its turn (``ends``,
// renderer.endingFailure): the chat service's own error does; any other failure leaves a chat turn to its live trace
// while the trace shows it began (turn-bridge.js finishFromTrace).
async function api(path, body, answered = []) {
  // measured as sent, before it is sent; the workbook's upload alone may go gzip-compressed (host.js syncRequest)
  const posted = body === undefined ? null
    : path === '/api/conversation/sync' ? await syncRequest(body) : {body: requestBody(body), headers: {}};
  const headers = {Authorization: `Bearer ${await token()}`};
  const response = await fetch(path, posted
    ? {method: 'POST', headers: {'Content-Type': 'application/json', ...headers, ...posted.headers}, body: posted.body}
    : {headers});
  const data = await response.json().catch(() => null);
  if (answered.includes(response.status)) return {...data, status: response.status};
  if (!response.ok) {
    const failure = new Error(renderer.endingFailure(response.status, data) || data?.error || `Request failed (${response.status}).`);
    failure.ends = Boolean(renderer.endingFailure(response.status, data));
    throw failure;
  }
  return data || {};
}

// The page of a turn's chat, for the account this pane is signed in to: without `auth` it offers a Google sign-in, and a
// Microsoft account's chat is not found there. The list of earlier conversations said so and an answer's own links did
// not (2026-12-24).
function chatUrl(turn) {
  const microsoft = auth.currentUser?.providerData.some(provider => provider.providerId === 'microsoft.com');
  return turnUrl(REASON_BASE, turn, microsoft ? {auth: 'microsoft'} : {});
}

// This workbook's place at the service. One without an address (never saved) keeps the one it is given while the pane is
// open.
let place = null;
async function binding() {
  place = place || workbookKey();
  return {host: 'excel', spreadsheet_id: await place};
}

async function restore() {
  const kept = await api('/api/spreadsheet/conversation/restore', await binding());
  return {conversationId: kept.conversation_id, sourceHash: kept.source_hash, state: kept.state, turns: kept.turns};
}

async function upload(id, question, tables) {
  const stored = await api('/api/conversation/sync', {id: id || '', question, tables});
  return {conversationId: stored.conversation_id, sourceHash: stored.source_hash};
}

async function save(id, snapshot) {
  await api('/api/spreadsheet/conversation/state', {...await binding(), conversation_id: id, state: snapshot});
}

async function clear() {
  await api('/api/spreadsheet/conversation/clear', await binding());
}

// One request, on a live trace of its own with its own listener: the service ends a refused request's trace with an error,
// and a second request sharing its id and listener lost its own late answer to that error (the 2026-12-15 review: a 409,
// the resync, a gateway 504, the answer on the trace). A request that failed is finished by its trace (finishFromTrace).
async function send(request) {
  const turnId = renderer.newTurnKey(), stream = awaitStream(turnId, request.retry ? null : (run, runs) => {
    const {traces, reply} = streamResponse(run, runs);
    panel.follow(traces, reply);
  });
  stream.promise.catch(() => {});                         // a trace nobody waits for ends without a word
  let response;
  try {
    response = await api('/chat', {
      message: request.question, history: request.history, conversation_id: request.conversationId,
      source_hash: request.sourceHash, active_sheet: await readActiveSheet().catch(() => panel.state.active), turnId,
      ...(request.turnKey ? {turnKey: request.turnKey} : {}), ...(request.retry ? {retry: true} : {})
    }, [409]);
    if (response.status === 409) return {sourceChanged: true};   // the stored workbook was replaced since
  } catch (error) {
    response = await finishFromTrace(error, stream, renderer.TRACE_START_MS);
  } finally {
    stream.cancel();
  }
  return {reply: response.reply, conversationId: response.conversation_id, traces: response.traces || [], kept: response.kept};
}

// ``onLive(turn, engineRuns)``: called as the turn's trace changes, so the pane can show its steps and its reply as they
// come. {promise, cancel, begun(ms)}: the finished turn, the end of the listening, and whether the turn began.
function awaitStream(turnId, onLive) {
  const unsubs = [];
  const engineRuns = {};
  const watchedJobs = new Set();
  let latestTurn = {};
  let timer;
  const cancel = () => { clearTimeout(timer); unsubs.splice(0).forEach(stop => stop()); };
  const start = traceStart();                             // the turn's first status: it began (finishFromTrace)
  const promise = new Promise((resolve, reject) => {
    const fail = error => { cancel(); reject(error); };
    // The pane gave up on every turn four minutes after it was asked, one that still showed life too (2026-12-24).
    const heard = () => {
      clearTimeout(timer);
      timer = setTimeout(() => fail(new Error('The analysis is taking longer than expected. You can try again.')), renderer.TRACE_QUIET_MS);
    };
    // A trace holds its lists wrapped (engine/trace.py rtdb_encode), and an answer read from one that was not unwrapped
    // failed on its steps (2026-12-24). What cannot be read is left to the reply the request brings.
    const watch = (id, handle) => unsubs.push(onValue(ref(database, `runs/${auth.currentUser.uid}/${id}`), snapshot => {
      let value;
      try {
        value = window.RESULT_WIRE.decode(snapshot.val());
      } catch (error) {
        console.warn('Live result could not be decoded', error.message);
        return;
      }
      heard();
      handle(value || {});
    }, fail));
    const changed = () => {
      if (onLive) onLive(latestTurn, engineRuns);
      if (latestTurn.status !== 'done' || typeof latestTurn.reply !== 'string') return;
      if ([...watchedJobs].some(jobId => !engineRuns[jobId])) return;
      cancel();
      resolve(streamResponse(latestTurn, engineRuns));
    };
    watch(turnId, run => {
      latestTurn = run;
      if (run.status) start.see();
      const calls = run.calls && typeof run.calls === 'object' ? Object.values(run.calls) : [];
      for (const call of calls) {
        if (!call?.jobId || watchedJobs.has(call.jobId)) continue;
        watchedJobs.add(call.jobId);
        watch(call.jobId, job => { engineRuns[call.jobId] = job; changed(); });
      }
      changed();
      if (run.status === 'error') fail(new Error(run.error || 'The analysis could not be completed.'));
    });
    heard();
  });
  return {promise, cancel, begun: ms => start.within(ms)};
}

// The ribbon's "Previous conversations": each a link to its page, thirty at a time.
let older = '';
async function loadHistory() {
  const list = $('historyList'), more = $('loadMore'), first = !older;
  if (first) list.innerHTML = renderer.renderStatus('Loading your conversations…');
  else list.querySelector('.turn-failure')?.remove();
  more.disabled = true;                                   // pressed twice, it listed the next thirty twice (2026-12-24)
  try {
    const page = await api(`/api/conversations?limit=30${first ? '' : `&before=${encodeURIComponent(older)}`}`);
    const html = first || (page.conversations || []).length ? historyHtml(page.conversations, id => chatUrl({conversationId: id})) : '';
    if (first) list.innerHTML = html;
    else list.insertAdjacentHTML('beforeend', html);
    older = page.next_cursor || '';
    more.hidden = !older;
  } catch (error) {
    const failure = renderer.renderFailure(renderer.failureText(error), first ? {label: 'Try again', attrs: 'data-again'} : null);
    if (first) list.innerHTML = failure;
    else list.insertAdjacentHTML('beforeend', failure);
  } finally {
    more.disabled = false;
  }
}

// 'chat', 'history' or 'sign-in' (taskpane.css shows the parts of each).
function show(view) {
  document.body.dataset.view = view;
}

// What the sign-in is waiting for, or why it failed.
function saySignIn(message, failed = true) {
  const element = $('authStatus');
  element.textContent = message;
  element.hidden = !message;
  element.classList.toggle('auth-failed', failed);
}

let activeDialog = null;
async function acceptDialogMessage(event) {
  if (event.origin !== location.origin) return;
  let message;
  try { message = JSON.parse(event.message ?? event.data); } catch (_) { return; }
  if (message.kind !== 'pr-auth-result' || message.provider !== 'microsoft') return;
  try {
    const credential = credentialForDialog(message, {OAuthProvider});
    await signInWithCredential(auth, credential);          // onAuthStateChanged opens the pane
    activeDialog?.close();
    activeDialog = null;
  } catch (error) {
    const code = typeof error?.code === 'string' ? ` (Firebase error ${error.code})` : '';
    console.warn('Microsoft credential handoff failed', {code: error?.code || 'unknown'});
    show('sign-in');
    saySignIn(`${explainMicrosoftAuthError(error)}${code}`);
  }
}

function launchAuth() {
  saySignIn('');
  if (!window.Office?.context?.ui?.displayDialogAsync) {
    saySignIn('This Excel host does not support the sign-in dialog. Open the workbook in Excel for the web or desktop and try again.');
    return;
  }
  Office.context.ui.displayDialogAsync(`${location.origin}/office/excel/auth-dialog.html?provider=microsoft`, {
    height: 55, width: 35, displayInIframe: false
  }, result => {
    if (result.status !== Office.AsyncResultStatus.Succeeded) {
      const code = result.error?.code;
      if (code === 12007) {
        saySignIn('A Microsoft sign-in window is already open. Finish signing in there, then return to Excel.', false);
      } else if (code === 12011) {
        saySignIn('Your browser blocked the sign-in window. Allow pop-ups for Excel, then try again.');
      } else if (code === 12009) {
        saySignIn('The sign-in window was dismissed. Select Continue with Microsoft to try again.');
      } else {
        const reason = code ? ` (Office error ${code})` : '';
        saySignIn(`Microsoft sign-in could not open${reason}. Please try again.`);
      }
      return;
    }
    const dialog = result.value;
    activeDialog = dialog;
    dialog.addEventHandler(Office.EventType.DialogMessageReceived, acceptDialogMessage);
    dialog.addEventHandler(Office.EventType.DialogEventReceived, arg => {
      activeDialog = null;
      if (arg.error === 12006) saySignIn('Sign-in was closed before it finished.');
    });
    saySignIn('A separate Microsoft sign-in window is open. Complete sign-in there, then return to Excel.', false);
  });
}

async function init() {
  const history = new URLSearchParams(location.search).get('view') === 'history';
  let opened = false;
  panel.setBusy(true);                                     // nothing is asked before the account is known
  if (!history) $('question').focus();                     // the question box has the keys from the moment the pane opens
  onCellEdit(waits => panel.waiting(waits ? 'Finish editing the cell to go on…' : ''));
  window.addEventListener('message', acceptDialogMessage);
  $('signInMicrosoft').addEventListener('click', launchAuth);
  $('loadMore').addEventListener('click', loadHistory);
  $('historyList').addEventListener('click', event => {
    if (event.target.closest('[data-again]')) loadHistory();
  });
  const ask = () => {
    show('chat');
    panel.setBusy(false);
    panel.open();
    if (document.hasFocus()) $('question').focus();       // unless the person has gone back to the sheet
  };
  $('askQuestion').addEventListener('click', ask);
  await Office.onReady();
  onAuthStateChanged(auth, user => {
    if (!user) return show('sign-in');
    if (opened) return location.reload();                  // signed in again, perhaps to another account: its own chats
    opened = true;
    if (!history) return ask();
    show('history');
    loadHistory();
  });
}

init().catch(error => {
  console.error(error);
  $('thread').innerHTML = renderer.renderFailure('Prereasoner could not start. Close this pane and open it again.');
});
