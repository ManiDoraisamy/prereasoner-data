// The Excel pane's turn across its HTTP attempts (taskpane.js ask, turn-renderer.js turnAttempts), driven through the
// pane's own api, awaitStream and ask with a scripted chat service and live trace. The chat service ends a refused
// attempt's trace with an error (orchestrator/server.py, its StoredSourceError branch for a 409): one trace id and one
// listener shared by the attempts lost the second attempt's late answer to that error, and left a rejection unhandled
// (the 2026-12-15 review). The class: every first status (409, the service's own 503, a gateway's 504 and 429, a
// network failure) times every second outcome (after a 409, the second request's outcome; otherwise what the trace does
// after the failed request: its late answer, its error, or never beginning).
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import {fileURLToPath, pathToFileURL} from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const publicDir = path.join(here, '..', 'public');
const {finishFromTrace, traceStart, streamResponse} = await import(pathToFileURL(path.join(publicDir, 'office', 'excel', 'turn-bridge.js')));
const {requestBody} = await import(pathToFileURL(path.join(publicDir, 'office', 'excel', 'host.js')));   // the pane's imports
const source = fs.readFileSync(path.join(publicDir, 'office', 'excel', 'taskpane.js'), 'utf8');
const pane = ['async function api(', 'function awaitStream(', 'async function ask('].map(name => {
  const start = source.indexOf(name);
  assert.ok(start >= 0, `taskpane.js defines ${name}`);
  return source.slice(start, source.indexOf('\n}', start) + 2);
}).join('\n');
const rendererSource = fs.readFileSync(path.join(publicDir, 'lib', 'turn-renderer.js'), 'utf8');

const unhandled = [];
process.on('unhandledRejection', error => unhandled.push(String(error && error.message)));
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

// One HTTP request's outcome and what its trace does. ``trace``: 'http' (the answer is on the trace as the request
// returns), 'late' (the trace answers after the request failed), 'error' (the trace ends with an error after the
// request failed), 'none' (no trace: the turn never began), 'refused' (the service ends it at once, as for a 409).
const OUTCOMES = {
  200: {status: 200, trace: 'http'},
  409: {status: 409, trace: 'refused'},
  503: {status: 503, trace: 'none', body: {error: 'assistant processing is unavailable for this request'}},
  '504 late': {status: 504, trace: 'late'},
  '504 error': {status: 504, trace: 'error'},
  '504 none': {status: 504, trace: 'none'},
  '429 late': {status: 429, trace: 'late'},
  '429 error': {status: 429, trace: 'error'},
  '429 none': {status: 429, trace: 'none'},
  'network late': {status: 'network', trace: 'late'},
  'network error': {status: 'network', trace: 'error'},
  'network none': {status: 'network', trace: 'none'}
};

// The live workbook the pane reads before each question; the store's hash moves when it is uploaded.
const LIVE = [{name: 'Sales', data: 'region,amount\nFrance,1240\n'}];

async function turn(steps) {
  let id = 0, at = 0;
  const calls = [], listeners = new Map(), late = [], synced = [], bodies = [];
  const state = {restored: true, conversationId: 'cid', sourceHash: 'src', syncedFingerprint: 'ok', turns: [], history: []};
  const push = (tid, data) => { const listen = listeners.get(tid); if (listen) listen({val: () => data}); };
  const renderer = {};
  const context = {
    state, auth: {currentUser: {uid: 'user'}}, database: {}, ref: (_db, where) => where.split('/').pop(),
    onValue: (where, callback) => { listeners.set(where, callback); return () => listeners.delete(where); },
    crypto: {randomUUID: () => `t-${++id}`}, currentWorkbook: async () => ({tables: LIVE, name: 'Book'}),
    $: () => ({value: '', textContent: ''}), setBusy: () => {}, renderTurns: () => {}, refreshSuggestions: () => {},
    readActiveSheet: async () => 'Sales', fingerprint: async () => 'ok',
    syncWorkbook: async (_question, tables) => { synced.push(tables); state.sourceHash = 'new'; },
    token: async () => 'token', mapReasoning: () => [], persist: async () => {}, notice: () => {}, retryTurn: () => {},
    setTimeout, clearTimeout, traceStart, streamResponse, finishFromTrace, requestBody, renderer,
    fetch: async (_path, request) => {
      const step = OUTCOMES[steps[at++]];
      const tid = JSON.parse(request.body).turnId;
      calls.push(tid);
      bodies.push(JSON.parse(request.body));
      if (step.trace !== 'none') push(tid, {status: 'running'});
      if (step.trace === 'refused') push(tid, {status: 'error', error: 'the stored workbook was replaced'});
      if (step.trace === 'http') push(tid, {status: 'done', reply: 'http success'});
      if (step.trace === 'late') late.push(() => push(tid, {status: 'done', reply: 'late success'}));
      if (step.trace === 'error') late.push(() => push(tid, {status: 'error', error: 'late failure'}));
      if (step.status === 'network') throw new TypeError('Failed to fetch');
      const body = step.status === 200 ? {reply: 'http success'} : step.status === 409 ? {error: 'the stored workbook was replaced'} : step.body || null;
      return {ok: step.status === 200, status: step.status, json: async () => { if (!body) throw new SyntaxError('an HTML page'); return body; }};
    }
  };
  vm.createContext(context);
  vm.runInContext(rendererSource, context);
  Object.assign(renderer, context.PrereasonerTurnRenderer, {TRACE_START_MS: 40});
  vm.runInContext(pane, context);
  const asked = context.ask('how much?');
  await pause(5);
  // an event for an attempt the turn left: never the turn's
  for (const old of calls.slice(0, -1)) push(old, {status: 'done', reply: 'a retired attempt'});
  for (const event of late.splice(0)) event();
  await asked;
  await pause(60);
  return {state, calls, listening: listeners.size, synced, bodies};
}

let cases = 0;
// after a 409 the turn sends again, and the second request's outcome is any of these
const seconds = ['200', '409', '503', '504 late', '504 error', '504 none', '429 late', '429 error', '429 none', 'network late', 'network error', 'network none'];
for (const first of ['409', '503', '504', '429', 'network']) {
  // after any other failure the second outcome is what the turn's trace does: the service's own 503 ends the turn
  const thens = first === '409' ? seconds : ['late', 'error', 'none'];
  for (const then of thens) {
    const steps = first === '409' ? ['409', then] : first === '503' ? ['503'] : [`${first} ${then}`];
    const second = then;
    const last = OUTCOMES[steps.at(-1)];
    const {state, calls, listening} = await turn(steps);
    const label = `${first} then ${second} (${steps.join(', ')})`;
    const shown = state.turns.at(-1);
    assert.equal(state.turns.length, 1, `${label}: one turn`);
    assert.equal(new Set(calls).size, steps.length, `${label}: each HTTP attempt has its own trace id`);
    assert.deepEqual(unhandled.splice(0), [], `${label}: no rejection is left unhandled`);
    assert.equal(listening, 0, `${label}: every listener of the turn is stopped`);
    assert.notEqual(shown.reply, 'a retired attempt', `${label}: a retired attempt's trace never answers`);
    if (steps.length === 2 && steps[1] === '409') {
      assert.ok(shown.error && /keeps changing/.test(shown.reply), `${label}: ${shown.reply}`);
    } else if (last.trace === 'http') {
      assert.ok(!shown.error && shown.reply === 'http success', `${label}: ${shown.reply}`);
    } else if (last.trace === 'late' && last.status !== 503) {
      assert.ok(!shown.error && shown.reply === 'late success', `${label}: ${shown.reply}`);
    } else if (last.trace === 'error') {
      assert.ok(shown.error && shown.reply === 'late failure', `${label}: ${shown.reply}`);
    } else if (last.status === 503) {
      assert.ok(shown.error && shown.reply === 'assistant processing is unavailable for this request', `${label}: ${shown.reply}`);
    } else {
      assert.ok(shown.error && /Request failed|Failed to fetch/.test(shown.reply), `${label}: ${shown.reply}`);
    }
    cases++;
  }
}
// A client that reads a live workbook asks on the store's copy only while it is the live workbook (the review,
// 2026-12-17): the web page uploaded the person's own edit over the conversation, so the copy the pane synced is
// refused (409), and the pane uploads the workbook it reads and asks on it: the answer reads the live workbook.
{
  const {state, synced, bodies} = await turn(['409', '200']);
  assert.equal(bodies[0].source_hash, 'src', 'the first question names the copy the pane synced');
  assert.deepEqual(synced, [LIVE], 'after the refusal the pane uploads the live workbook, once');
  assert.equal(bodies[1].source_hash, 'new', 'and asks on it');
  assert.equal(state.turns.at(-1).reply, 'http success');
  cases++;
}
console.log(`excel turn attempts: ${cases} sequences passed`);
