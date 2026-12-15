function childValues(value) {
  if (Array.isArray(value)) return value.filter(Boolean);
  if (!value || typeof value !== 'object') return [];
  return Object.keys(value)
    .sort((left, right) => Number(left) - Number(right))
    .map(key => value[key])
    .filter(Boolean);
}

export function streamResponse(turn, engineRuns) {
  const calls = childValues(turn?.calls);
  const traces = calls.filter(call => call.jobId).map(call => {
    const run = engineRuns?.[call.jobId] || {};
    const views = run.views ?? run.result?.views ?? [];
    return {
      jobId: call.jobId,
      question: call.question || '',
      engine: {...run, views: childValues(views)}
    };
  });
  return {
    reply: typeof turn?.reply === 'string' ? turn.reply : '',
    conversation_id: turn?.conversation_id || null,
    traces
  };
}

// The turn's start as its live trace shows it: ``see()`` on the trace's first status, ``within(ms)`` true once the
// turn began, false when ``ms`` passes first. The timers are the caller's, so a test runs them.
export function traceStart(setTimer = setTimeout, clearTimer = clearTimeout) {
  let seen = false;
  const waiting = [];
  return {
    see() {
      if (seen) return;
      seen = true;
      for (const wait of waiting.splice(0)) { clearTimer(wait.timer); wait.resolve(true); }
    },
    within(ms) {
      if (seen) return Promise.resolve(true);
      return new Promise(resolve => {
        const wait = {resolve};
        wait.timer = setTimer(() => {
          const at = waiting.indexOf(wait);
          if (at >= 0) waiting.splice(at, 1);
          resolve(false);
        }, ms);
        waiting.push(wait);
      });
    }
  };
}

// A chat request that failed: its turn's answer from the live trace, or the failure. The chat service's own error
// ends the turn (``error.ends``: renderer.endingFailure); so does a failure that is no transport's (a bug of the
// pane's own) and one whose turn never began on the trace within ``ms`` (turn-renderer.js TRACE_START_MS). Otherwise
// the turn ran on after the request failed (Firebase Hosting ends a request at 60 s; a first question on a large
// workbook took 70 s and was shown as failed while its answer was stored), and the trace ends it with the answer or
// its error.
// ``stream``: {promise, begun(ms)} (awaitStream).
export async function finishFromTrace(error, stream, ms) {
  const transport = error.ends === false || error instanceof TypeError || /network|failed to fetch/i.test(error.message);
  if (error.ends || !transport) throw error;
  if (!(await stream.begun(ms))) throw error;
  return stream.promise;
}
