// Dependency-free checks of an answer's mark as every client draws it (lib/turn-renderer.js).
// Owner, 2026-11-27: "never ever wait for neon to show engine's answer. Always show engine's answer immediately ... and
// show only icons for: Very likely correct, likely Correct, likely Wrong, Very likely Wrong. And the icon can change
// into retry loading for errors like Very likely Wrong". The mark is the engine's own (check.level), on screen with
// the answer: there is no state in which an answer waits for its mark. An answer very likely wrong is retried in the
// background: its icon loads, and the retry's answer takes its place in the turn and in the transcript.
const assert = require('assert');
const path = require('path');

require(path.join(__dirname, '..', 'public', 'lib', 'turn-renderer.js'));
const R = globalThis.PrereasonerTurnRenderer;

// Four levels, four icons, each with its reason on a click.
const levels = {
  very_likely_correct: ['answered', 'Very likely correct'],
  likely_correct: ['answered', 'Likely correct'],
  likely_wrong: ['warned', 'Likely wrong'],
  very_likely_wrong: ['erred', 'Very likely wrong']
};
const icons = new Set();
Object.keys(levels).forEach(level => {
  const html = R.renderCheck({state: levels[level][0], level, reason: 'I read this as "the total of Amount", 70% sure.'}, 'data-retry="0"');
  assert.match(html, new RegExp('<details class="turn-check check-' + level + '">'));
  assert.match(html, new RegExp('aria-label="' + levels[level][1] + '"'));
  assert.match(html, /I read this as &quot;the total of Amount&quot;, 70% sure\./);
  icons.add(/<summary[^>]*>([^<]+)<\/summary>/.exec(html)[1]);
  // the Retry is offered where the engine doubts its answer, never on one it stands behind
  assert.strictEqual(/checkretry/.test(html), level === 'likely_wrong' || level === 'very_likely_wrong', level);
});
assert.strictEqual(icons.size, 4, 'each level has its own icon');
assert.strictEqual(R.renderCheck(null, 'data-retry="0"'), '');
assert.strictEqual(R.renderCheck({state: 'checking'}, 'data-retry="0"'), '', 'no waiting state is drawn');

// A turn stored before the four levels holds its state alone.
assert.match(R.renderCheck({state: 'warned', reason: 'r'}, 'data-retry="0"'), /check-likely_wrong/);
assert.match(R.renderCheck({state: 'erred', reason: 'r'}, 'data-retry="0"'), /check-very_likely_wrong/);
assert.strictEqual(R.renderCheck({state: 'answered'}, 'data-retry="0"'), '', 'a stored answer with no level has no mark');

// An answer served very likely wrong is owed its retry; while the retry runs the icon loads and offers no Retry.
const erred = {state: 'erred', level: 'very_likely_wrong', confidence: 0.31,
  reason: 'This answer is very likely wrong. I read this as “the count of Region”, 31% sure.'};
assert.ok(R.owesRetry(erred));
assert.ok(!R.owesRetry({state: 'warned', level: 'likely_wrong'}), 'a likely-wrong answer stays the engine\'s');
assert.ok(!R.owesRetry({state: 'answered', level: 'likely_correct'}) && !R.owesRetry(null));
const loading = R.renderCheck(erred, 'data-retry="0"', true);
assert.match(loading, /check-very_likely_wrong check-retrying/);
assert.match(loading, /role="status"/);
assert.match(loading, /<span class="checkspin"><\/span>/);
assert.match(loading, /Very likely wrong\. Retrying/);
assert.ok(!/checkretry/.test(loading), 'a retry that is running offers no second one');

// The retry's answer takes the turn's place and keeps what the first answer was.
const turn = {reply: '42\n\n3 rows could not be matched.', check: erred};
const retriedCheck = {state: 'retried', level: 'likely_correct', confidence: null,
  reason: 'Retried: Gemini 4 Neon wrote this query. Adds Amount over the East rows.', retry: {sql: 'SELECT SUM("Amount") FROM "orders"'}};
const revised = R.revisedTurn(turn, {reply: '876.50', check: retriedCheck});
assert.strictEqual(revised.replaced, true);
assert.strictEqual(revised.reply, '876.50');
assert.deepStrictEqual(revised.check.first, {reply: '42', reason: erred.reason});
const shown = R.renderCheck(revised.check, 'data-retry="0"');
assert.match(shown, /check-likely_correct/);
assert.match(shown, /<p>First answer: 42<\/p><p>This answer is very likely wrong\./);
assert.match(shown, /SELECT SUM\(&quot;Amount&quot;\) FROM &quot;orders&quot;/);
assert.match(shown, /checkretry/, 'a retried answer can be retried again');
assert.ok(!R.owesRetry(revised.check));

// A first answer of several rows is kept with all of them and drawn as the thread draws it: cut to its first line, the
// two best products read "First answer: - Product: Lamp; total Revenue: 700" (the check inside Google Sheets,
// 2026-12-29). The notes under an answer stay out of it, and one long line is cut as before.
const rows = '- Product: Lamp; total Revenue: 700\n- Product: Coat; total Revenue: 510';
const listed = R.revisedTurn({reply: rows + '\n\nThe first 2 of 5 rows.', check: erred}, {reply: '68.95', check: retriedCheck});
assert.strictEqual(listed.check.first.reply, rows);
const listedHtml = R.renderCheck(listed.check, 'data-retry="0"');
assert.match(listedHtml, /<p>First answer: <\/p><div class="answer-table"><table>.*Lamp.*700.*Coat.*510.*<\/table><\/div><p>This answer is/);
assert.ok(!listedHtml.includes('- Product'), 'no raw list line is drawn');
const names = R.revisedTurn({reply: '- Coat\n- Lamp', check: erred}, {reply: 'Lamp', check: retriedCheck});
assert.match(R.renderCheck(names.check, null), /<p>First answer: <\/p><ul class="answer-list"><li>Coat<\/li><li>Lamp<\/li><\/ul>/);
assert.strictEqual(R.revisedTurn({reply: '- 5', check: erred}, {reply: '4', check: retriedCheck}).check.first.reply, '- 5');
assert.strictEqual(R.revisedTurn({reply: 'a'.repeat(200), check: erred}, {reply: '4', check: retriedCheck}).check.first.reply,
  'a'.repeat(157) + '...');

// The retry's word that the sheet cannot answer the question takes the turn's place, with no mark: its check says the
// retry ran and found the question unanswerable.
const cannot = {state: 'retried', level: null, answerable: false, reason: 'The sheet has no column of costs.'};
const unanswerable = R.revisedTurn(turn, {reply: 'The sheet has no column of costs.', check: cannot});
assert.deepStrictEqual(unanswerable, {replaced: true, withdrawn: true, reply: 'The sheet has no column of costs.', check: null});
assert.strictEqual(R.renderCheck(cannot, 'data-retry="0"'), '', 'a question back carries no mark');
assert.ok(!('withdrawn' in revised), 'a retry that answers withdraws nothing: its first answer stays under the mark');

// A reply with no check is not the retry's: it is the chat's sentence for a failed engine call. It never takes the
// answer's place (until 2026-11-28 it did, and the mark went with it).
const sentence = R.revisedTurn(turn, {reply: "Prereasoner couldn't answer that right now. Please ask again in a moment.", check: null});
assert.strictEqual(sentence.replaced, false);
assert.strictEqual(sentence.reply, turn.reply);
assert.strictEqual(sentence.check.level, 'very_likely_wrong');
assert.strictEqual(sentence.check.note, 'The retry did not finish.');

// A retry that did not answer leaves the turn's answer and its reason, with a note of why; it is not asked again by
// itself, and its failed query is not shown under an answer it did not give.
const failed = R.revisedTurn(turn, {reply: 'x', check: {state: 'erred', level: 'very_likely_wrong',
  reason: 'The retry could not write a query that runs on this sheet.', retry: {sql: 'SELECT nothing'}}});
assert.strictEqual(failed.replaced, false);
assert.strictEqual(failed.reply, turn.reply);
assert.strictEqual(failed.check.reason, erred.reason);
assert.strictEqual(failed.check.note, 'The retry could not write a query that runs on this sheet.');
assert.deepStrictEqual(failed.check.retry, {failed: true});
assert.ok(!R.owesRetry(failed.check));
const lost = R.revisedTurn(turn, null);
assert.strictEqual(lost.replaced, false);
assert.strictEqual(lost.check.note, 'The retry did not finish.');
assert.ok(!R.owesRetry(lost.check));
const lostHtml = R.renderCheck(lost.check, 'data-retry="0"');
assert.match(lostHtml, /checkretry/, 'the person can still retry it');
assert.match(lostHtml, /<p class="checknote">The retry did not finish\.<\/p>/);
assert.ok(!/checksql/.test(lostHtml));
// failing twice says so once
assert.strictEqual(R.revisedTurn({reply: turn.reply, check: lost.check}, null).check.note, 'The retry did not finish.');

// A second Retry on an answer a retry already gave: when it fails the answer keeps its own query and reason; when it
// answers, the first answer shown is still the engine's.
const again = R.revisedTurn({reply: revised.reply, check: revised.check}, null);
assert.strictEqual(again.replaced, false);
assert.deepStrictEqual(again.check.retry, retriedCheck.retry);
assert.strictEqual(again.check.reason, retriedCheck.reason);
assert.strictEqual(again.check.note, 'The retry did not finish.');
const twice = R.revisedTurn({reply: revised.reply, check: revised.check}, {reply: '900', check: retriedCheck});
assert.deepStrictEqual(twice.check.first, {reply: '42', reason: erred.reason});

// The transcript the assistant reads: the retry is asked with what came before the turn, and its answer replaces the
// turn's there.
const history = [
  {role: 'user', content: 'total amount'}, {role: 'assistant', content: '900'},
  {role: 'user', content: 'how many regions'}, {role: 'assistant', content: turn.reply},
  {role: 'user', content: 'and for East?'}, {role: 'assistant', content: '120'}
];
assert.deepStrictEqual(R.historyBefore(history, 'how many regions', turn.reply), history.slice(0, 2));
assert.deepStrictEqual(R.historyBefore(history, 'a question it never held', 'x'), history);
const after = R.revisedHistory(history, 'how many regions', turn.reply, '876.50');
assert.strictEqual(after[3].content, '876.50');
assert.strictEqual(after.length, 6);
assert.strictEqual(history[3].content, turn.reply, 'the transcript passed in is not changed');

// The turn's mark is its last engine call's.
const traces = [
  {jobId: 't_0', engine: {check: {state: 'answered', level: 'likely_correct'}}},
  {jobId: 't_1', engine: {check: erred}}
];
assert.strictEqual(R.turnCheck(traces).level, 'very_likely_wrong');
assert.strictEqual(R.turnCheck([{jobId: 't_0', engine: {}}]), null);

// A failed chat request ends its turn when its body names the chat service's own error, at any status: the service
// answers every failure so and ends the turn's live trace with the same error (its JSON 503 comes before any trace
// exists, and Excel then listened 240 s for a turn that never began). Any other failure is left to the trace while the
// trace shows the turn began: Firebase Hosting answers its own page at its 60 s cut while the turn runs on.
assert.strictEqual(R.endingFailure(413, {error: 'request too large'}), 'request too large');
assert.strictEqual(R.endingFailure(401, {error: 'sign in required'}), 'sign in required');
assert.strictEqual(R.endingFailure(503, {error: 'assistant processing is unavailable for this request'}),
  'assistant processing is unavailable for this request', "the chat service's 503, before the turn's trace exists");
assert.strictEqual(R.endingFailure(504, {error: 'chat request timed out'}), 'chat request timed out',
  'its own time limit: it ends the trace with the same error');
assert.strictEqual(R.endingFailure(504, null), null, "a gateway's page at its time limit");
assert.strictEqual(R.endingFailure(503, null), null, "Cloud Run's page with no instance");
assert.strictEqual(R.endingFailure(502, {}), null);
assert.strictEqual(R.endingFailure(504, {error: {code: 504, message: 'Gateway Timeout'}}), null, "a gateway's JSON is not the service's error");
assert.strictEqual(R.endingFailure(404, null), null, 'a 4xx without the service\'s own error');
assert.strictEqual(R.endingFailure(400, {error: ''}), null);
assert.strictEqual(R.endingFailure(200, {error: 'x'}), null, 'an answered request is no failure');
assert.ok(R.TRACE_START_MS > 0 && R.TRACE_START_MS <= 30000, 'a turn that never began is failed within seconds');

// T1: a chat's turns are the ones the server kept (engine/conversations.py TurnStore), each drawn as a client's
// snapshot saved it. The Chrome gate of 00542-sar found 6 of 24 chats one turn short: a page that went before its
// snapshot was saved lost the turn to every other tab and device (2026-12-15).
const key = R.newTurnKey();
assert.match(key, /^[A-Za-z0-9_-]{8,64}$/, 'a key the server accepts (request_validation.TURN_KEY)');
assert.notStrictEqual(R.newTurnKey(), key);
const kept = (seq, k, question, reply, extra) => Object.assign({key: k, seq, question, status: 'answered', reply,
  analysis: null, check: null, retry: null}, extra || {});
const k1 = 'a'.repeat(32), k2 = 'b'.repeat(32), k3 = 'c'.repeat(32);
const server = [kept(2, k2, 'only Paris', 'The Paris total is 120.'), kept(1, k1, 'total amount', 'Your total is 180.'),
  kept(3, k3, 'and Lyon?', 'something went wrong', {status: 'failed'})];
const web = {question: turn => turn.q, reply: turn => turn.reply};
// A snapshot holding every kept turn: each drawn as saved, in the server's order, nothing behind.
let saved = [{q: 'total amount', reply: 'Your total is 180.', key: k1, asks: 'drawn'},
  {q: 'only Paris', reply: 'The Paris total is 120.', key: k2}, {q: 'and Lyon?', reply: '', key: k3, failed: true}];
let merged = R.mergedTurns(saved, server, web);
assert.strictEqual(merged.behind, false);
assert.deepStrictEqual(merged.turns.map(turn => turn.saved), saved, 'every turn as its client drew it');
assert.deepStrictEqual(merged.turns.map(turn => turn.key), [k1, k2, k3], "in the server's order");
// What a turn's read-as line is drawn from: the readings its page saved; where it saved none, the same answer's as the
// server keeps them (a chat opened again in the sidebar drew its earlier answers without the line, 2026-12-25); another
// answer's never.
const reading = 'the total of Amount on "Sales (US)"', calls = [{jobId: 'j', question: 'total amount', read_as: reading}];
const withCalls = R.keptTurn(kept(1, k1, 'total amount', 'Your total is 180.', {calls}));
assert.deepStrictEqual(withCalls.calls, calls);
assert.deepStrictEqual(R.mergedReadings([], 'Your total is 180.', withCalls), [reading]);
assert.deepStrictEqual(R.mergedReadings(undefined, 'Your total is 180.', withCalls), [reading]);
assert.deepStrictEqual(R.mergedReadings(['as drawn'], 'Your total is 180.', withCalls), ['as drawn']);
assert.deepStrictEqual(R.mergedReadings([], 'Your total is 190.', withCalls), []);
assert.deepStrictEqual(R.mergedReadings([], 'Your total is 180.', R.keptTurn(kept(1, k1, 'total amount', 'Your total is 180.'))), []);
assert.deepStrictEqual(R.mergedReadings([], 'from before', null), []);
// A retry's answer in the turn's place is read as its own calls say.
assert.deepStrictEqual(R.keptTurn(kept(1, k1, 'q', 'a', {calls, retry: {reply: 'b', check: {state: 'retried',
  level: 'likely_correct'}, analysis: null, calls: [{jobId: 'r', read_as: 'by the retry'}]}})).calls, [{jobId: 'r', read_as: 'by the retry'}]);
// A snapshot one turn short (another tab asked it, or the page went first): the server's turn is in the chat.
merged = R.mergedTurns(saved.slice(0, 1), server, web);
assert.strictEqual(merged.behind, true);
assert.deepStrictEqual(merged.turns.map(turn => [turn.key, !!turn.saved, turn.kept && turn.kept.reply]),
  [[k1, true, 'Your total is 180.'], [k2, false, 'The Paris total is 120.'], [k3, false, 'something went wrong']]);
assert.deepStrictEqual(R.turnsHistory(merged.turns.map(turn => ({question: turn.kept.question, reply: turn.kept.reply,
  failed: turn.kept.status === 'failed'}))), [{role: 'user', content: 'total amount'},
  {role: 'assistant', content: 'Your total is 180.'}, {role: 'user', content: 'only Paris'},
  {role: 'assistant', content: 'The Paris total is 120.'}], 'a failed turn is not in the transcript the assistant reads');
// Turns saved before turns were kept come first, as saved; a turn the server never kept stays after the turn saved
// before it; a turn saved under another key (a linked analysis's view: its page made the key) with the same question
// and answer and the same workbook is that turn.
const linkedBook = {analysis_id: 'a_' + '7'.repeat(32), revision: 1};
saved = [{q: 'old', reply: 'from before'}, {q: 'total amount', reply: 'Your total is 180.', key: 'z'.repeat(32),
  analysis: linkedBook}, {q: 'not kept', reply: 'lost write', key: 'y'.repeat(32)}];
merged = R.mergedTurns(saved, server.slice(0, 2).map(turn => turn.key === k1 ? Object.assign({}, turn,
  {analysis: linkedBook}) : turn), web);
assert.deepStrictEqual(merged.turns.map(turn => (turn.saved ? turn.saved.q : '') + '|' + (turn.kept ? turn.kept.question : '')),
  ['old|', 'total amount|total amount', 'not kept|', '|only Paris']);
assert.strictEqual(merged.behind, true);
assert.strictEqual(merged.turns[1].saved.key, k1, "a linked view's turn is the server's, under the server's key: its " +
  'retry is kept beside it');
assert.strictEqual(saved[1].key, 'z'.repeat(32), "the snapshot's own turn is left as saved");
// A retry kept beside its turn: its answer takes the turn's place where the snapshot does not show it.
const retried = kept(1, k1, 'total amount', 'Your total is 170.', {check: {state: 'erred', level: 'very_likely_wrong',
  reason: 'r'}, retry: {reply: 'Your total is 180.', check: {state: 'retried', level: 'likely_correct'},
  analysis: {analysis_id: 'a_1', revision: 2}, calls: [{jobId: 'j', read_as: 'total of amount'}]}});
assert.deepStrictEqual(R.keptTurn(retried).analysis, {analysis_id: 'a_1', revision: 2});
assert.strictEqual(R.keptTurn(retried).check.first.reply, 'Your total is 170.');
merged = R.mergedTurns([{q: 'total amount', reply: 'Your total is 170.', key: k1}], [retried], web);
assert.strictEqual(merged.behind, true);
assert.strictEqual(merged.turns[0].saved, null, "the server's turn says more than the snapshot");
assert.strictEqual(merged.turns[0].kept.reply, 'Your total is 180.');
merged = R.mergedTurns([{q: 'total amount', reply: 'Your total is 180.', key: k1, analysis: R.keptTurn(retried).analysis,
  check: R.keptTurn(retried).check}], [retried], web);
assert.strictEqual(merged.behind, false, 'a snapshot that shows the retry is as the server keeps it');
const failedRetry = Object.assign({}, retried, {retry: {reply: 'no', check: {state: 'erred', reason: 'query failed'}}});
assert.strictEqual(R.keptTurn(failedRetry).reply, 'Your total is 170.', 'a retry that brought no answer leaves the turn');
assert.strictEqual(R.keptTurn(failedRetry).check.note, 'query failed');
// The snapshot's copy never hides what the server's says more (the outside review of 238f100d, 2026-12-16: a turn its
// page drew as failed, the connection lost, while the service settled it, showed the failure on every reload; T1 kept
// the turn for exactly that case). The server's turn is shown where the snapshot drew it as failed and the server
// settled it, where it holds a later revision of the snapshot's analysis, and where its retry's outcome (its answer,
// its mark, the workbook it opened) is not the snapshot's, the same words included.
const a1 = rev => ({analysis_id: 'a_1', revision: rev});
const settled = kept(1, k1, 'total amount', 'Your total is 180.', {analysis: a1(1), check: {state: 'decided', level: 'very_likely_correct'}});
merged = R.mergedTurns([{q: 'total amount', reply: 'Network error', key: k1, failed: true}], [settled], web);
assert.strictEqual(merged.turns[0].saved, null, "a snapshot's failed turn hides the server's settled answer");
assert.strictEqual(merged.behind, true);
merged = R.mergedTurns([{q: 'total amount', reply: 'Your total is 175.', key: k1, analysis: a1(1)}],
  [Object.assign({}, settled, {analysis: a1(2)})], web);
assert.strictEqual(merged.turns[0].saved, null, "the server's later revision of the analysis is the turn");
const confirmed = kept(1, k1, 'total amount', 'Your total is 180.', {analysis: a1(1), check: {state: 'erred',
  level: 'very_likely_wrong', reason: 'r'}, retry: {reply: 'Your total is 180.', check: {state: 'retried',
  level: 'likely_correct', reason: 'retried'}, analysis: a1(2), calls: []}});
merged = R.mergedTurns([{q: 'total amount', reply: 'Your total is 180.', key: k1, analysis: a1(1),
  check: confirmed.check}], [confirmed], web);
assert.strictEqual(merged.turns[0].saved, null, 'a retry that kept the words still brings its mark and workbook');
assert.strictEqual(merged.turns[0].kept.check.state, 'retried');
assert.deepStrictEqual(merged.turns[0].kept.analysis, a1(2));
merged = R.mergedTurns([{q: 'total amount', reply: 'Your total is 180.', key: k1, analysis: a1(1), check: confirmed.check}],
  [Object.assign({}, confirmed, {retry: {reply: 'no', check: {state: 'erred', reason: 'query failed'}}})], web);
assert.strictEqual(merged.turns[0].saved, null, "a failed retry's reason the snapshot does not show");
assert.strictEqual(merged.turns[0].kept.check.note, 'query failed');
// ... and the snapshot stays where it says as much or more: both failed; a retry its page drew whose outcome the server
// has not kept yet; a later revision of the analysis than the server's
merged = R.mergedTurns([{q: 'and Lyon?', reply: 'something went wrong', key: k3, failed: true}], [server[2]], web);
assert.strictEqual(merged.behind, false);
assert.ok(merged.turns[0].saved, 'a failed turn the server kept as failed');
const drawnRetry = {q: 'total amount', reply: 'Your total is 180.', key: k1, analysis: a1(2), check: {state: 'retried', level: 'likely_correct'}};
merged = R.mergedTurns([drawnRetry], [Object.assign({}, confirmed, {retry: null})], web);
assert.strictEqual(merged.turns[0].saved, drawnRetry, 'a retry drawn before the server kept it');
merged = R.mergedTurns([Object.assign({}, drawnRetry, {analysis: a1(5)})], [confirmed], web);
assert.strictEqual(merged.turns[0].saved.analysis.revision, 5, 'a later local revision than the server holds');

// The outside review of 89e23b0c (2026-12-16) reloaded four chats wrong on every client; each is the server's chat here.
// (1) The same words asked twice are two turns: a keyed snapshot turn the server holds under no key of its own is the
// server's turn of the same words only where it opened the same workbook (a linked view), never by its words alone.
const b1 = rev => ({analysis_id: 'a_' + '2'.repeat(32), revision: rev});
const asked = kept(1, k1, 'total amount', 'Your total is 180.', {analysis: a1(1)});
merged = R.mergedTurns([{q: 'total amount', reply: 'Your total is 180.', key: k2, analysis: b1(1)}], [asked], web);
assert.deepStrictEqual(merged.turns.map(turn => turn.key), [k2, k1], 'two turns in the same words stay two');
// A client that keeps no workbook with its turns (the add-ons' panel) makes a turn's key once, for its question, and sends
// it with every attempt, the request sent again after a 409 and the retry (side-panel.js ask, retryTurn): no path gives a
// turn a second key, so two keys are two turns.
merged = R.mergedTurns([{question: 'total amount', reply: 'Your total is 180.', key: k2}], [asked]);
assert.strictEqual(merged.turns.length, 2, 'a keyed turn with no workbook is never another key by its words');
// ... a linked view of a retried turn's answer (the workbook its retry opened) is that turn
merged = R.mergedTurns([{q: 'total amount', reply: 'Your total is 180.', key: 'z'.repeat(32), analysis: a1(2)}],
  [confirmed], web);
assert.deepStrictEqual(merged.turns.map(turn => turn.key), [k1], "the view of a retry's answer is its turn");
// ... and a snapshot turn from before turns had keys is matched by its words, under the server's key
merged = R.mergedTurns([{q: 'total amount', reply: 'Your total is 180.'}], [asked], web);
assert.strictEqual(merged.turns.length, 1);
assert.strictEqual(merged.turns[0].saved.key, k1, "an unkeyed turn retries under the server's key");
// (2) The turns' order is the server's (the order they settled), the transcript's too: a snapshot that saved them in
// another order (two tabs settling the other way) is behind, so its transcript is rebuilt from the merged turns.
const reordered = [{q: 'only Paris', reply: 'The Paris total is 120.', key: k2},
  {q: 'total amount', reply: 'Your total is 180.', key: k1}];
merged = R.mergedTurns(reordered, server.slice(0, 2), web);
assert.deepStrictEqual(merged.turns.map(turn => turn.key), [k1, k2]);
assert.strictEqual(merged.behind, true, 'a snapshot in another order than the chat is behind');
merged = R.mergedTurns(reordered.map(turn => ({question: turn.q, reply: turn.reply, key: turn.key})), server.slice(0, 2));
assert.strictEqual(merged.behind, true, "the add-ons' transcript follows the server's order too");
merged = R.mergedTurns(reordered.slice().reverse(), server.slice(0, 2), web);
assert.strictEqual(merged.behind, false, 'the same order is not behind');
// (3) A failed turn its retry answered is answered: drawn as the retry's answer and in the transcript.
const rescued = kept(1, k1, 'total amount', 'Network error', {status: 'failed', retry: {reply: 'Your total is 180.',
  check: {state: 'retried', level: 'likely_correct'}, analysis: a1(2), calls: []}});
assert.strictEqual(R.keptTurn(rescued).status, 'answered', 'a failed turn its retry answered');
assert.strictEqual(R.keptTurn(Object.assign({}, rescued, {retry: {reply: 'no', check: {state: 'erred',
  reason: 'query failed'}}})).status, 'failed', 'a retry that brought no answer leaves it failed');
merged = R.mergedTurns([{q: 'total amount', reply: 'Network error', key: k1, failed: true}], [rescued], web);
assert.strictEqual(merged.turns[0].saved, null);
assert.deepStrictEqual(R.turnsHistory([{question: 'total amount', reply: merged.turns[0].kept.reply,
  failed: merged.turns[0].kept.status === 'failed'}]).map(line => line.content), ['total amount', 'Your total is 180.']);
// (4) A snapshot turn that names no workbook where the server's answer opened one is behind: the page opens the
// workbook. A client that reads each turn's workbook says so (``analysis``); one that keeps none (Excel) does not.
const books = Object.assign({analysis: turn => turn.analysis}, web);
merged = R.mergedTurns([{q: 'total amount', reply: 'Your total is 180.', key: k1}], [settled], books);
assert.strictEqual(merged.turns[0].saved, null, "the server's turn names the workbook the snapshot lost");
assert.strictEqual(merged.behind, true);
merged = R.mergedTurns([{question: 'total amount', reply: 'Your total is 180.', key: k1}], [settled]);
assert.ok(merged.turns[0].saved, 'a client that keeps no workbook with its turns is not behind for it');
assert.strictEqual(merged.behind, false);
merged = R.mergedTurns([{q: 'total amount', reply: 'Your total is 180.', key: k1, analysis: a1(1)}], [settled], books);
assert.strictEqual(merged.behind, false, 'a snapshot that names the workbook is as the server keeps it');
merged = R.mergedTurns([Object.assign({}, drawnRetry, {analysis: null})], [Object.assign({}, confirmed, {retry: null})],
  books);
assert.strictEqual(merged.behind, false, 'a retry drawn before the server kept it stays, workbook or none');

// A retry's reply that says the server kept another outcome under the turn's key (the chat's ``kept``) brings the retry
// the server keeps: an answer takes the turn's place in view now, as on every reload; anything else is the client's own.
const newer = {reply: 'Your total is 190.', check: {state: 'retried', level: 'likely_correct'}, analysis: a1(4), calls: []};
assert.strictEqual(R.keptRetry({reply: '180', kept: {outcome: 'conflict', retry: newer}}), newer);
assert.strictEqual(R.keptRetry({reply: '180', kept: {outcome: 'kept'}}), null, 'a retry the server kept is the client\'s');
assert.strictEqual(R.keptRetry({reply: '180', kept: {outcome: 'conflict', retry: null}}), null,
  'a refused retry the server keeps no answer for stays as drawn');
assert.strictEqual(R.keptRetry({kept: {outcome: 'conflict', retry: {reply: 'no', check: {state: 'erred'}}}}), null,
  'a failed retry the server keeps never takes an answer\'s place');
assert.strictEqual(R.keptRetry({reply: '180'}), null);
assert.strictEqual(R.keptRetry(null), null);

// A request delivered twice (the Chrome gate of 417f2d07, 2026-12-17): the store refused the second run's reply beside
// the first run's kept answer. The question's reply names the turn kept (the chat's ``kept``: {outcome: 'conflict',
// turn}), and every client draws it now, as a reload does: its retry's answer in its place where the retry answered.
const firstRun = kept(12, k1, 'which country has the highest average amount in US dollars?',
  'city \u2192 country: United States; average amount \u2192 USD: 876.00',
  {analysis: {analysis_id: 'a_4ffc', revision: 1}, check: {state: 'answered', level: 'very_likely_correct'}});
const refusedRun = 'This request ID belongs to a different input. Start a new request.';
const askedAgain = firstRun.question;
assert.deepStrictEqual(R.keptAnswer({reply: refusedRun, kept: {outcome: 'conflict', retry: null, turn: firstRun}}, askedAgain),
  R.keptTurn(firstRun));
assert.strictEqual(R.keptAnswer({reply: refusedRun, kept: {outcome: 'conflict', turn: firstRun}}, askedAgain).reply, firstRun.reply);
// The kept turn is the asked question's only: another question kept under the key is not it (the review of 583a6911,
// case a8). The store compares the question as the server read it, trimmed: the asked question with spaces around it
// is the same, one spaced otherwise inside is another, as the store calls it.
assert.strictEqual(R.keptAnswer({reply: refusedRun, kept: {outcome: 'conflict', turn: Object.assign({}, firstRun,
  {question: 'Another question'})}}, askedAgain), null, "another question's turn under the key is not this question's");
assert.strictEqual(R.keptAnswer({reply: refusedRun, kept: {outcome: 'conflict', turn: firstRun}}, '  ' + askedAgain +
  '\n').reply, firstRun.reply, 'the same question with spaces around it');
assert.strictEqual(R.keptAnswer({reply: refusedRun, kept: {outcome: 'conflict', turn: firstRun}},
  askedAgain.replace(' ', '  ')), null, 'a question spaced otherwise inside is another to the store');
assert.strictEqual(R.keptAnswer({reply: refusedRun, kept: {outcome: 'conflict', turn: firstRun}}), null,
  'no question asked names no turn');
assert.strictEqual(R.keptAnswer({reply: refusedRun, kept: {outcome: 'conflict', turn: Object.assign({}, firstRun,
  {question: ''})}}, ''), null, 'an empty question is no question');
const firstRetried = Object.assign({}, firstRun, {retry: {reply: 'United States: 880.00', analysis: {analysis_id: 'a_4ffc',
  revision: 2}, check: {state: 'retried', level: 'likely_correct'}, calls: []}});
assert.strictEqual(R.keptAnswer({kept: {outcome: 'conflict', turn: firstRetried}}, askedAgain).reply, 'United States: 880.00');
// The eleventh outside review (2026-12-17): the store keeps a failed first attempt beside the retry that answered it,
// and a delayed delivery's reply named that turn; the page refused the failed attempt before reading its retry, and drew
// the delivery's own error where a reload draws the retry's 880. The kept turn is read as a reload reads it first.
const recovered = Object.assign({}, firstRetried, {status: 'failed', reply: 'Network error', analysis: null, check: null});
const refusedWith = turn => ({reply: 'United States: 881.00', kept: {outcome: 'conflict', turn}});
assert.deepStrictEqual(R.keptAnswer(refusedWith(recovered), askedAgain), R.keptTurn(recovered));
assert.strictEqual(R.keptAnswer(refusedWith(recovered), askedAgain).reply, 'United States: 880.00');
assert.strictEqual(R.keptAnswer(refusedWith(recovered), askedAgain).status, 'answered');
assert.strictEqual(R.keptAnswer(refusedWith(Object.assign({}, recovered, {reply: ''})), askedAgain).reply,
  'United States: 880.00', 'a failure kept with no words is answered by its retry all the same');
assert.strictEqual(R.keptAnswer(refusedWith(recovered), 'Different question'), null);
assert.strictEqual(R.keptAnswer(refusedWith(Object.assign({}, recovered, {retry: {reply: 'timed out',
  check: {state: 'erred'}}})), askedAgain), null, 'a failure whose retry failed is the reply\'s own failure');
assert.strictEqual(R.keptAnswer(refusedWith(Object.assign({}, recovered, {retry: {reply: 5,
  check: {state: 'retried'}}})), askedAgain), null, 'a retry with no words in its reply is no answer');
assert.strictEqual(R.keptAnswer(refusedWith(Object.assign({}, recovered, {retry: null})), askedAgain), null,
  'a kept failure with no retry is the reply\'s own failure');
assert.strictEqual(R.keptAnswer({reply: 'x', kept: {outcome: 'kept'}}, askedAgain), null, "a turn the server kept is the reply's");
assert.strictEqual(R.keptAnswer({reply: 'x', kept: {outcome: 'conflict', retry: newer, turn: null}}, askedAgain), null,
  "a retry's conflict is keptRetry's");
assert.strictEqual(R.keptAnswer({reply: 'x', kept: {outcome: 'conflict', turn: Object.assign({}, firstRun,
  {status: 'failed'})}}, askedAgain), null, 'a failure the server keeps never takes the reply\'s place');
assert.strictEqual(R.keptAnswer({reply: 'x'}, askedAgain), null);
assert.strictEqual(R.keptAnswer(null, askedAgain), null);
// Which run a reply is: one naming none of the calls its page followed live is another run's.
assert.strictEqual(R.anotherRun([{jobId: 't_bbbbbbbb_0'}], [{jobId: 't_aaaaaaaa_0'}]), true);
assert.strictEqual(R.anotherRun([{jobId: 't_aaaaaaaa_0'}, {jobId: 't_aaaaaaaa_1'}], [{jobId: 't_aaaaaaaa_0'}]), false,
  'a call the stream missed is the same run');
assert.strictEqual(R.anotherRun([{jobId: 't_bbbbbbbb_0'}], []), false, 'nothing followed live: the reply is the turn');
assert.strictEqual(R.anotherRun([], [{jobId: 't_aaaaaaaa_0'}]), false, 'a reply with no engine call names no run');
// A snapshot whose reply is not the server's answered turn's, on the same revision or none, stays as saved: its reply
// alone cannot tell a page that drew a refused run (R7F's customer-orders, saved before each run asked under jobIds of
// its own) from one whose newer answer was not kept (a recalculation after a sync whose write failed, on a client that
// keeps no workbook), an answer in another analysis, or the same words spaced otherwise (the review of 583a6911, M3,
// M4b, M7). A page that draws the kept answer saves it, so its reload matches.
const r7fSnapshot = {q: firstRun.question, reply: refusedRun, key: k1, analysis: firstRun.analysis, check: firstRun.check};
for (const [snapshot, fields] of [[r7fSnapshot, books], [r7fSnapshot, web],
  [Object.assign({}, r7fSnapshot, {reply: '880.00 (after the sync)', analysis: undefined}), web],
  [Object.assign({}, r7fSnapshot, {reply: '5', analysis: {analysis_id: 'a_other', revision: 1}}), books],
  [Object.assign({}, r7fSnapshot, {reply: firstRun.reply.replace(' ', '  ')}), books]]) {
  merged = R.mergedTurns([snapshot], [firstRun], fields);
  assert.strictEqual(merged.behind, false);
  assert.strictEqual(merged.turns[0].saved.reply, snapshot.reply);
}
// The kept answer as the page drew it and saved it: the snapshot matches the server.
merged = R.mergedTurns([Object.assign({}, r7fSnapshot, {reply: firstRun.reply})], [firstRun], books);
assert.strictEqual(merged.behind, false);

// Nothing kept (a chat from before turns were kept): the snapshot as saved.
merged = R.mergedTurns(saved, [], web);
assert.strictEqual(merged.behind, false);
assert.deepStrictEqual(merged.turns.map(turn => turn.saved), saved);

// A retried turn keeps its first answer tied to the workbook that answer opened: a retry of the same
// analysis writes a later revision, the turn then opening the retry's, and "First answer" named no workbook, so the
// first answer's own sheets were reachable from nowhere in the turn, live or on reload. Its revision is kept beside it,
// and a client that opens analyses draws it there.
const firstBook = {analysis_id: 'a_' + '1'.repeat(32), revision: 1, slug: 'total'};
const secondBook = Object.assign({}, firstBook, {revision: 2});
const live = R.revisedTurn({reply: turn.reply, check: erred, analysis: firstBook}, {reply: '876.50', check: retriedCheck});
assert.deepStrictEqual(live.check.first, {reply: '42', reason: erred.reason, analysis: firstBook});
const reloaded = R.keptTurn(kept(1, k1, 'total amount', turn.reply, {analysis: firstBook, check: erred,
  retry: {reply: '876.50', check: retriedCheck, analysis: secondBook}}));
assert.deepStrictEqual(reloaded.analysis, secondBook, "the turn opens the retry's workbook");
assert.deepStrictEqual(reloaded.check.first, live.check.first, 'a reload keeps the first answer as the live turn drew it');
const named = book => '<a data-book="' + book.analysis_id + '@' + book.revision + '">sheets</a>';
assert.match(R.renderCheck(reloaded.check, null, false, named),
  new RegExp('<p>First answer: 42</p><p>This answer is very likely wrong\\.[^<]*</p></div><p class="checkfirstbook"><a data-book="' +
    firstBook.analysis_id + '@1">'));
assert.ok(!/data-book/.test(R.renderCheck(reloaded.check)), 'a client that opens no analyses draws the first answer alone');
// A retry that found the sheet cannot answer withdraws the first reading: the turn opens no workbook, live or on
// reload. The owner's entry list (2026-12-22) kept a filter step of one row and a result of 1 in the workbook
// beside "The spreadsheet does not include a country column".
const withdrawn = R.keptTurn(kept(1, k1, 'customers from US', turn.reply, {analysis: firstBook, check: erred,
  retry: {reply: 'The sheet has no column of costs.', check: cannot, calls: []}}));
assert.strictEqual(withdrawn.analysis, null, 'the first reading\'s workbook is no answer\'s');
assert.strictEqual(withdrawn.reply, 'The sheet has no column of costs.');
assert.strictEqual(withdrawn.check, null);
// contrastive: a first answer that opened no workbook names none, and a second retry keeps the first answer's
assert.deepStrictEqual(R.revisedTurn(turn, {reply: '876.50', check: retriedCheck}).check.first, {reply: '42', reason: erred.reason});
const second = R.revisedTurn({reply: live.reply, check: live.check, analysis: secondBook}, {reply: '900', check: retriedCheck});
assert.deepStrictEqual(second.check.first, live.check.first);

console.log('turn check: ok');
