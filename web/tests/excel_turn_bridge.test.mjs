import assert from 'node:assert/strict';
import {finishFromTrace, streamResponse, traceStart} from '../public/office/excel/turn-bridge.js';

const result = streamResponse({
  status: 'done',
  reply: 'France total: $200.',
  conversation_id: 'c_0123456789abcdef0123456789abcdef',
  calls: {
    1: {jobId: 'turn_1', question: 'Calculate the total by country'},
    0: {jobId: 'turn_0', question: 'Inspect the workbook'}
  }
}, {
  turn_0: {status: 'done', views: {'0': {title: 'Source rows'}, '1': {title: 'Grouped rows'}}},
  turn_1: {status: 'done', result: {views: [{title: 'Total'}]}}
});

assert.equal(result.reply, 'France total: $200.');
assert.equal(result.conversation_id, 'c_0123456789abcdef0123456789abcdef');
assert.deepEqual(result.traces.map(trace => trace.jobId), ['turn_0', 'turn_1']);
assert.deepEqual(result.traces[0].engine.views.map(view => view.title), ['Source rows', 'Grouped rows']);
assert.deepEqual(result.traces[1].engine.views.map(view => view.title), ['Total']);

// A failed chat request, with the timers faked: the turn's answer from its live trace while the trace shows the turn
// began, else the failure, at once for the chat service's own error.
const fakeTimers = () => {
  const due = [];
  return {
    set: (fn, ms) => { const timer = {fn, ms}; due.push(timer); return timer; },
    clear: timer => { const at = due.indexOf(timer); if (at >= 0) due.splice(at, 1); },
    run: () => { for (const timer of due.splice(0)) timer.fn(); },
    pending: () => due.length
  };
};
const failure = (message, ends) => Object.assign(new Error(message), {ends});
const settled = promise => promise.then(value => ({value}), error => ({error}));

// The chat service's JSON 503, before any trace: the turn ends at once, the trace never waited on.
{
  let asked = false;
  const stream = {promise: new Promise(() => {}), begun: () => { asked = true; return Promise.resolve(true); }};
  const outcome = await settled(finishFromTrace(failure('assistant processing is unavailable for this request', true), stream, 10000));
  assert.equal(outcome.error.message, 'assistant processing is unavailable for this request');
  assert.equal(asked, false, 'the trace is not waited on');
}
// Hosting's HTML 504 at 60 s while the turn runs on: the trace began, and its late "done" answers the turn.
{
  const timers = fakeTimers();
  const start = traceStart(timers.set, timers.clear);
  let done;
  const stream = {promise: new Promise(resolve => { done = resolve; }), begun: ms => start.within(ms)};
  const answer = settled(finishFromTrace(failure('Request failed (504).', false), stream, 10000));
  start.see();                                       // the turn's first status, "running"
  assert.equal(timers.pending(), 0, 'the wait for the start ends when the start is seen');
  done({reply: 'Kidney, Liver, Heart', traces: []});
  assert.equal((await answer).value.reply, 'Kidney, Liver, Heart');
}
// Cloud Run's 503 with no instance: no trace ever begins, and the turn fails when the wait passes, not at 240 s.
{
  const timers = fakeTimers();
  const start = traceStart(timers.set, timers.clear);
  const stream = {promise: new Promise(() => {}), begun: ms => start.within(ms)};
  const answer = settled(finishFromTrace(failure('Request failed (503).', false), stream, 10000));
  await Promise.resolve();
  assert.equal(timers.pending(), 1);
  timers.run();
  assert.equal((await answer).error.message, 'Request failed (503).');
}
// A network failure after the trace began: the trace answers. A failure that is no transport's ends the turn.
{
  const start = traceStart();
  start.see();
  const stream = {promise: Promise.resolve({reply: '627', traces: []}), begun: ms => start.within(ms)};
  assert.equal((await finishFromTrace(new TypeError('Failed to fetch'), stream, 10000)).reply, '627');
  const bug = await settled(finishFromTrace(new Error('workbook is undefined'), stream, 10000));
  assert.equal(bug.error.message, 'workbook is undefined');
}
console.log('Excel streamed turn recovery: 11 checks passed');
