import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const root = new URL('../public/office/excel/', import.meta.url);
const [html, pane, auth, bridge, css, sharedCss, webPage, sheetsSidebar] = await Promise.all([
  readFile(new URL('taskpane.html', root), 'utf8'),
  readFile(new URL('taskpane.js', root), 'utf8'),
  readFile(new URL('auth-dialog.js', root), 'utf8'),
  readFile(new URL('auth-bridge.js', root), 'utf8'),
  readFile(new URL('taskpane.css', root), 'utf8'),
  readFile(new URL('../../lib/conversation.css', root), 'utf8'),
  readFile(new URL('../../reason.html', root), 'utf8'),
  Promise.all(['../sheets/sidebar.html','../sheets/sidebar.js'].map(file=>readFile(new URL(file,root),'utf8'))).then(parts=>parts.join('\n'))
]);

assert.match(html, /id="authPanel"/);
assert.doesNotMatch(html, /<dialog|Continue with Google|signInGoogle/);
assert.doesNotMatch(pane, /GoogleAuthProvider|signInGoogle|authDialog/);
assert.doesNotMatch(auth, /GoogleAuthProvider|select_account/);
assert.doesNotMatch(bridge, /GoogleAuthProvider|google/);
assert.match(auth, /signInWithRedirect\(auth, provider\)/);
assert.match(auth, /getRedirectResult\(auth\)/);
assert.match(pane, /12007[\s\S]*sign-in window is already open/);
assert.match(css, /\.auth-panel/);
assert.match(html, /lib\/conversation\.css/);
assert.match(html, /class="topline-actions"/);
assert.match(pane, /renderer\.stepsFromViews/);
assert.match(pane, /renderer\.renderStepLink/);
// A long answer links to all its rows in both add-ons, under the answer rather than in the collapsed panel.
assert.match(pane, /afterHtml: renderer\.renderResultLink\(turn\.reply, analysisUrl\)/);
assert.match(sheetsSidebar, /afterHtml: R\.renderResultLink\(turn\.reply, analysisUrl\(turn\)\)/);
assert.match(pane, /event\.key === 'Enter' && !event\.altKey && !event\.shiftKey/);
assert.match(sheetsSidebar, /event\.key === 'Enter' && !event\.altKey && !event\.shiftKey/);
assert.match(sharedCss, /\.turn-answer\.answer/);
assert.match(webPage, /lib\/conversation\.css/);
assert.match(sheetsSidebar, /lib\/conversation\.css/);
// The owner's rule (CLAUDE.md, privacy experience): the add-on surfaces carry no privacy link, notice or
// text. The install consent screen and the listing link /privacy; an in-sidebar notice hurt onboarding.
const shown = text => text.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '').replace(/<!--[\s\S]*?-->/g, '');
const addonSources = await Promise.all(['../sheets/sidebar.html', '../sheets/sidebar.js', '../sheets/boot.js',
  '../sheets/previous.html', '../sheets/previous.js', 'taskpane.html', 'taskpane.js', '../../lib/sidebar-suggestions.js',
  '../../../../sheets-addon/Sidebar.html', '../../../../sheets-addon/Previous.html']
  .map(file => readFile(new URL(file, root), 'utf8').then(text => [file, text])));
for (const [file, text] of addonSources) {
  assert.doesNotMatch(shown(text), /privacy/i, file + ' must carry no privacy link, notice or text');
}
// Upload once (2026-10-02): the workbook goes to the conversation when it changes, and a question names it.
assert.match(pane, /api\('\/api\/conversation\/sync', \{id: state\.conversationId \|\| '', question, tables\}\)/);
// Each attempt its own trace id, and every attempt of the turn its one key, which the server keeps the turn under (T1).
assert.match(pane, /api\('\/chat', \{\s*message: question, history: baseHistory,\s*conversation_id: state\.conversationId, source_hash: state\.sourceHash, active_sheet: activeSheet, turnId: attempts\.next\(\),\s*turnKey\s*\}, \[409\]\)/);
assert.match(pane, /const turnKey = renderer\.newTurnKey\(\);/);
// An answer's mark (the engine's check, one of four levels) is on screen with the answer. Its Retry runs in place, in
// the background (owner, 2026-11-27): the turn's question asked again with retry:true and what came before the turn,
// the composer never busy for it, at once for an answer served very likely wrong and on a click of the mark's Retry.
assert.match(pane, /check: renderer\.turnCheck \? renderer\.turnCheck\(response\.traces\) : null/);
assert.match(pane, /renderer\.renderCheck\(turn\.check, `data-retry="\$\{index\}"`, turn\.retrying\)/);
assert.match(pane, /if \(renderer\.owesRetry && renderer\.owesRetry\(answered\.check\)\) retryTurn\(answered\);/);
assert.match(pane, /if \(button && auth\.currentUser\) retryTurn\(state\.turns\[Number\(button\.dataset\.retry\)\]\);/);
const retry = /async function retryTurn\(turn\) \{[\s\S]*?\n\}\n/.exec(pane)[0];
assert.match(retry, /message: turn\.question, history: renderer\.historyBefore\(state\.history, turn\.question, turn\.reply\),/);
assert.match(retry, /retry: true,\s*turnId, \.\.\.\(turn\.key \? \{turnKey: turn\.key\} : \{\}\)/);   // the retry's answer is kept beside its turn
// A request that fails without the chat service's own error finishes from the live trace while the trace shows the
// turn began (turn-bridge.js finishFromTrace, renderer.TRACE_START_MS), the question's and the retry's alike.
assert.match(pane, /failure\.ends = Boolean\(renderer\.endingFailure\(response\.status, data\)\)/);
assert.match(pane, /response = await finishFromTrace\(error, attempts\.stream\(\), renderer\.TRACE_START_MS\);/);
// every way out of a question ends its last attempt's stream (excel_turn_attempts.test.mjs drives each)
assert.match(pane, /\} finally \{\s*if \(attempts\) attempts\.end\(\);/);
assert.match(retry, /response = await finishFromTrace\(error, stream, renderer\.TRACE_START_MS\);/);
// a retry's reply that says the server keeps a newer retry's answer for the turn shows that answer now
// (turn-renderer.js keptRetry; the outside review of 89e23b0c, 2026-12-16)
assert.match(retry, /const kept = renderer\.keptRetry && renderer\.keptRetry\(response\);[^\n]*\n\s*if \(kept\) retried = \{reply: kept\.reply, check: kept\.check, reasoning: \[\]\};/);
assert.match(pane, /if \(run\.status\) start\.see\(\);/);
assert.match(pane, /return \{promise, cancel, begun: ms => start\.within\(ms\)\};/);
// A retry that comes back while another question is being answered saves the conversation without that question's
// placeholder and its unanswered message: until 2026-11-28 a failure after such a save restored a permanent
// "Working on your question…" turn.
assert.match(pane, /const turns = state\.turns\.filter\(turn => !turn\.pending\)\.slice\(-24\)\.map\(\(\{retrying, \.\.\.turn\}\) => turn\);/);
assert.match(pane, /if \(asking && history\.length && history\[history\.length - 1\]\.role === 'user'\) history\.pop\(\);/);
assert.doesNotMatch(pane, /api\('\/chat', \{[^}]*tables/);
// A question whose turn the server keeps another answer of (a request delivered twice: the Chrome gate of 417f2d07,
// 2026-12-17) settles as the kept answer, as every reload shows it (turn-renderer.js keptAnswer).
assert.match(pane, /const kept = renderer\.keptAnswer && renderer\.keptAnswer\(response, question\);\n\s*state\.turns\[state\.turns\.length - 1\] = kept\n\s*\? \{question, reply: kept\.reply, reasoning: \[\], conversationId: state\.conversationId, key: turnKey, check: kept\.check\}/);
assert.match(pane, /state\.history\.push\(\{role: 'assistant', content: kept \? kept\.reply : \(response\.reply \|\| ''\)\}\);/);
console.log('Excel and shared conversation UI: 32 checks passed');
