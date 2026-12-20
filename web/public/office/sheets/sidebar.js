(function () {
        var REASON_BASE = window.PrereasonerShell.reasonBase;
        var R = window.PrereasonerTurnRenderer;
        var threadEl = document.getElementById('thread');
        var scrollEl = document.getElementById('scroll');
        var toplineEl = document.getElementById('topline');
        var questionEl = document.getElementById('question');
        var sendEl = document.getElementById('send');
        var newEl = document.getElementById('newConversation');
        var syncEl = document.getElementById('syncStatus');
        // Starters show as soon as the headers are read, while the cells are still being read; a saved
        // chat that comes back replaces them. They waited for the whole read, ten minutes on a six-tab
        // workbook (2026-10-04).
        var suggestions = window.PrereasonerSuggestions.create({
          container: document.getElementById('suggestions'),
          request: function (schema) { return callServer('getPrereasonerSuggestions', schema); },
          ask: function (question) { submit(question); }
        });
        var workbookSchema = null;
        var metadataGeneration = 0;
        function refreshSuggestions() {
          var schema = window.PrereasonerSuggestions.merge(workbookSchema, state.tables);
          if (schema) suggestions.update(schema);
        }
        function readSuggestionMetadata() {
          var generation = ++metadataGeneration;
          callServer('getWorkbookSchema', {scope: state.scope}).then(function (schema) {
            if (generation !== metadataGeneration) return;
            workbookSchema = schema;
            if (state.loading && schema && Array.isArray(schema.scope) && schema.scope.length) {
              state.loading.tabs = schema.scope.length;
              if (!state.turns.length && !state.live) render();
            }
            refreshSuggestions();
          }).catch(function () {});
        }
        // A sheet whose read takes this long is not read again before every question: the question uses
        // the last read, and the header says how old it is (a click reads it again). A six-tab workbook
        // spent five minutes reading before each question (2026-10-04); a small sheet reads in a second
        // or two and is always read fresh.
        var READ_REUSE_MS = 15000;
        // `uploadOnce`: the add-on's script uploads a sheet once and asks by its hash (getSidebarContext says so).
        // `contextRead`: getSidebarContext has answered; until it does, nothing is known of the script or the sheet.
        // `sourceHash` names the conversation's stored copy of the sheet the sidebar last uploaded.
        // `leftOut`: the tabs the last read left out, each told once (`leftOutTold`, kept with the saved chat).
        var state = {conversationId: null, turns: [], history: [], revisions: [], tables: [], syncedFingerprint: '', ready: false,
          uploadOnce: false, contextRead: false, sourceHash: '', uploading: null, savedReadMs: 0,
          restored: false, sheetError: '', uid: null, signedIn: null, busy: false, live: null, scope: 'auto',
          loading: null, loaded: null, restoring: null, print: '', readMs: 0, syncedAt: 0, syncing: false,
          leftOut: [], leftOutTold: {}, leftOutNote: ''};
        // The chat service's answer for a conversation deleted elsewhere (orchestrator/server.py).
        var NOT_FOUND = /conversation not found/i;
        var SYNC_URL = new URL('/api/conversation/sync', REASON_BASE).href;

        // The sidebar deploys before a script version is published, so the script may not have a function yet. A failed
        // start-up once sent every question to one it no longer had, and "runner[name] is not a function" was the whole
        // reply on five real workbooks (2026-11-01).
        // A call that reads or sends the sheet carries the upload limits (upload-limits.js, the one definition), which
        // the script reads from it: Apps Script loads no file of the page's (sheets-addon/Code.js limits_).
        var LIMITED = ['getSidebarContext', 'getWorkbookSchema', 'getWorkbookPlan', 'getWorkbookTab',
          'syncPrereasonerConversation', 'askPrereasoner', 'savePrereasonerSheetConversation'];
        function callServer(name, arg) {
          return new Promise(function (resolve, reject) {
            var runner = google.script.run.withSuccessHandler(resolve).withFailureHandler(reject);
            if (LIMITED.indexOf(name) >= 0) arg = Object.assign({}, arg, {limits: window.UPLOAD_LIMITS});
            if (typeof runner[name] !== 'function') {
              reject(new Error('This copy of Prereasoner is out of date. Close and reopen the sidebar, and try again later if it still fails.'));
            } else if (arg === undefined) {
              runner[name]();
            } else {
              runner[name](arg);
            }
          });
        }

        // In a browser signed in to several Google accounts, Apps Script sends the sidebar's calls as the
        // browser's default account, not the account that opened the sheet. Google then refuses them with
        // one of these messages (all seen in the add-on's logs); none of them is about the sheet.
        var ACCOUNT_MISMATCH = /PERMISSION_DENIED|Authorization is required to perform that action|You do not have permission to access the requested document|No item with the given ID could be found/i;
        var ACCOUNT_MESSAGE = 'Google could not run Prereasoner for the account that opened this sheet. This happens when ' +
          'the browser is signed in to more than one Google account. Open the sheet in a window signed in only to the ' +
          'account that installed Prereasoner (an Incognito window works), then choose Extensions → Prereasoner → Ask a question.';

        // Apps Script hands the sidebar the script's error as "Exception: ..." or "Error: ...".
        function errorText(error) {
          var message = String((error && error.message) || error || 'Something went wrong.').replace(/^(?:Exception|Error):\s*/, '');
          return ACCOUNT_MISMATCH.test(message) ? ACCOUNT_MESSAGE : message;
        }

        // Sign-in for the live trace: the shared Firebase module arrives as a module script.
        var liveModule = new Promise(function (resolve) {
          if (window.__prereasonerLive) resolve(window.__prereasonerLive);
          else window.addEventListener('prereasoner-live', function () { resolve(window.__prereasonerLive); }, {once: true});
        });
        function signIn(token) {
          var timeout = new Promise(function (_, reject) {
            window.setTimeout(function () { reject(new Error('Live updates are unavailable.')); }, 15000);
          });
          return Promise.race([liveModule, timeout]).then(function (live) { return live.signIn(token); })
            .then(function (uid) { state.uid = uid; });
        }

        // The sheet through the web upload importer: the same header, date, duration, merge, total and
        // formula-error rule as an upload of the same cells, each sheet sent with the import record the importer made
        // for it (its title lines and indents), as the Excel pane and a file upload send it.
        function importGrids(workbook) {
          state.scope = workbook.scope || (state.scope === 'auto' ? 'all' : state.scope);
          var result = workbook.grids.length
            ? window.WORKBOOK_IMPORT.convert({grids: workbook.grids, leaveOut: true}, window.XLSX, window.UPLOAD_LIMITS)
            : {ok: true, sheets: [], leftOut: []};
          if (!result.ok) throw new Error(result.error);
          var leftOut = workbook.leftOut.concat(result.leftOut);
          if (!result.sheets.length) {
            throw new Error(leftOut.length ? leftOutText(leftOut) : 'There are no data rows in the selected sheets. Choose a populated tab.');
          }
          state.leftOut = leftOut;
          return result.sheets.map(function (sheet) {
            return {name: sheet.name, data: sheet.csv, import: sheet.import, source: {kind: 'google-sheets-addon',
              warnings: (sheet.import && sheet.import.warnings || []).map(function (warning) { return warning.slice(0,4096); }),
              scope: {mode: state.scope, included: result.sheets.map(function (s) { return s.name; }),
                available: workbook.availableTabs || result.sheets.map(function (s) { return s.name; })}}};
          });
        }

        // Which tabs a read left out and why, as the sidebar says it.
        function leftOutText(leftOut) {
          return 'Not read: ' + leftOut.map(function (tab) { return '“' + tab.name + '” (' + tab.reason + ')'; }).join(', ') + '.';
        }

        // The cells, several tabs at once, each in its own Apps Script execution: one execution read a six-tab
        // workbook in 1:50 (2026-10-30). A tab past the limits comes back as {name, leftOut: why}, and the plan names the
        // tabs one read cannot hold: neither takes the other tabs down.
        var READ_AT_ONCE = 4;
        function readTabs(plan) {
          var grids = [], next = 0;
          function reader() {
            if (next >= plan.tabs.length) return null;
            var index = next++;
            return callServer('getWorkbookTab', {name: plan.tabs[index]}).then(function (grid) {
              grids[index] = grid;
              return reader();
            });
          }
          var readers = [];
          for (var i = 0; i < READ_AT_ONCE; i++) readers.push(reader());
          return Promise.all(readers).then(function () {
            var leftOut = grids.filter(function (grid) { return grid.leftOut; }).map(function (grid) {
              return {name: grid.name, reason: grid.leftOut};
            });
            return {grids: grids.filter(function (grid) { return !grid.leftOut; }),
              leftOut: leftOut.concat(plan.leftOut || []), scope: plan.scope, availableTabs: plan.availableTabs};
          });
        }

        // A read of the sheet, made usable: imported, fingerprinted and timed. The header's sync time is
        // the moment the cells were read, which is the data the next question uses.
        async function takeWorkbook(workbook, startedAt) {
          var readMs = Date.now() - startedAt;
          await nextFrame();                 // let the status repaint before the import's busy work
          var importStarted = Date.now();
          var tables = importGrids(workbook);
          var print = await fingerprint(tables);
          state.tables = tables;
          state.print = print;
          state.readMs = readMs;
          state.syncedAt = startedAt + readMs;
          console.info('[prereasoner] sheet read ' + (readMs / 1000).toFixed(1) + ' s, prepared ' +
            ((Date.now() - importStarted) / 1000).toFixed(1) + ' s, ' + tables.length + ' tab(s)');
          return tables;
        }

        // What the script's context says of itself, once it has answered.
        function useContext(context) {
          state.contextRead = true;
          state.uploadOnce = !!context.uploadOnce;
          state.signedIn = signIn(context.token);
          state.signedIn.catch(function () {});
          return context;
        }

        // Read the sheet again (before a question, or on the header's click), shown as syncing. When the read that opened
        // the sidebar never got the script's context, it is asked for again: a sheet that can now be read is read, and one
        // that cannot says why.
        async function readSheet() {
          state.syncing = true;
          renderSync();
          try {
            var startedAt = Date.now();
            var plan = state.contextRead ? await callServer('getWorkbookPlan', {scope: state.scope})
              : useContext(await callServer('getSidebarContext'));
            return await takeWorkbook(await readTabs(plan), startedAt);
          } finally {
            state.syncing = false;
            renderSync();
          }
        }

        function nextFrame() {
          return new Promise(function (resolve) { window.setTimeout(resolve, 0); });
        }

        async function fingerprint(tables) {
          var text = JSON.stringify(tables.map(function (table) { return [table.name, table.data]; }));
          var hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
          return Array.prototype.map.call(new Uint8Array(hash), function (byte) {
            return byte.toString(16).padStart(2, '0');
          }).join('');
        }

        function sourceName() {
          return state.tables.length === 1 ? state.tables[0].name : 'your data';
        }

        function randomId() {
          var bytes = new Uint8Array(16);
          crypto.getRandomValues(bytes);
          return Array.prototype.map.call(bytes, function (byte) { return byte.toString(16).padStart(2, '0'); }).join('');
        }

        function analysisUrl(turn) {
          if (!turn.conversationId) return '';
          var url = REASON_BASE + encodeURIComponent(turn.conversationId);
          var analysis = turn.analysis, id = analysis && String(analysis.analysis_id || '');
          var revision = analysis && Number(analysis.revision);
          if (/^a_[0-9a-f]{32}$/.test(id) && Number.isInteger(revision) && revision >= 1 && revision <= 1000000) {
            url += '?analysis_id=' + encodeURIComponent(id) + '&revision=' + encodeURIComponent(revision);
          }
          return url;
        }

        // The web rail's reasoning panel (lib/turn-renderer.js): the same steps, sentences and backend badges.
        function reasoningHtml(turn, live) {
          var steps = turn.steps || [];
          if (!steps.length) return '';
          var url = live ? '' : analysisUrl(turn);
          var tree = R.renderReasoningTree(steps, {renderStep: function (step, index) {
            return R.renderStepLink(step, index, url ? {href: url, title: 'Open this reasoning in Prereasoner'} : {});
          }});
          var name = turn.analysis ? R.analysisName(turn.analysis) : '';
          return R.renderReasoningPanel({
            title: name ? 'Reasoning steps for ' + name : 'Reasoning steps',
            bodyHtml: tree, analysisUrl: url, open: !!live, className: live ? 'live-reasoning' : ''
          });
        }

        // What the engine read, when it differs from what was typed (a follow-up made whole, or a question
        // Gemini reworded so the search could read it): the line the live "Reading as" status becomes.
        // It was appended to the answer as "Gemini reworded the question as: ..." (2026-10-04).
        // `index`: the turn's place in state.turns, which the mark's Retry names (a delegated click on the thread).
        function turnHtml(turn, index) {
          if (turn.error) return failedHtml(turn);
          var reading = R.renderAsks(turn.asks || [], turn.question);
          return R.renderTurn({question: turn.question, assistantHtml: (reading ? '<div class="turn-reading">' + reading + '</div>' : '') +
            R.renderAssistantTurn({reasoningHtml: reasoningHtml(turn, false), reply: turn.reply || 'No answer was returned.',
              checkHtml: R.renderCheck ? R.renderCheck(turn.check, 'data-retry="' + index + '"', turn.retrying) : '',
              afterHtml: R.renderResultLink(turn.reply, analysisUrl(turn))})});
        }

        // Time since `since`, once it is long enough to reassure ("· 1:42"), filled in by `tick`.
        function elapsedHtml(since) {
          return '<span class="elapsed" data-since="' + Number(since) + '"></span>';
        }

        // What the sidebar is doing while it reads the sheet, from the first moment. A six-tab workbook left
        // the sidebar blank for ten minutes, and the user took it for broken (2026-10-04).
        function loadingHtml(loading) {
          var text = loading.stage === 'reading'
            ? (loading.tabs ? 'Reading ' + loading.tabs + (loading.tabs === 1 ? ' tab…' : ' tabs…') : 'Reading your spreadsheet…')
            : loading.stage === 'preparing' ? 'Preparing your sheets…' : 'Restoring your conversation…';
          return '<div class="loading" role="status"><div class="statusline"><span class="spin"></span>' +
            '<span>' + R.escapeHtml(text) + '</span>' + elapsedHtml(loading.startedAt) + '</div>' +
            '<div class="loading-hint" data-after="' + (loading.startedAt + 20000) + '" hidden>' +
            'Large spreadsheets take a few minutes to read.</div></div>';
        }

        function ago(ms) {
          var minutes = Math.floor(ms / 60000);
          if (minutes < 1) return 'just now';
          if (minutes < 60) return minutes + (minutes === 1 ? ' min ago' : ' mins ago');
          var hours = Math.floor(minutes / 60);
          if (hours < 24) return hours + (hours === 1 ? ' hour ago' : ' hours ago');
          var days = Math.floor(hours / 24);
          return days + (days === 1 ? ' day ago' : ' days ago');
        }

        // The header's right side: whether the sheet is being read, or how old the read the next question
        // uses is. A click reads the sheet again.
        function renderSync() {
          var text = state.syncing ? 'Syncing…' : state.syncedAt ? 'Synced ' + ago(Date.now() - state.syncedAt) : '';
          syncEl.textContent = text;
          syncEl.hidden = !text;
          syncEl.dataset.state = state.syncing ? 'syncing' : 'synced';
          syncEl.title = state.syncing ? 'Reading the spreadsheet' : 'Sync now';
          syncEl.disabled = state.syncing || state.busy || !!state.loading;
        }

        function tick() {
          var now = Date.now();
          Array.prototype.forEach.call(document.querySelectorAll('[data-since]'), function (element) {
            var seconds = Math.max(0, Math.floor((now - Number(element.dataset.since)) / 1000));
            element.textContent = seconds >= 5
              ? ' · ' + Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0') : '';
          });
          Array.prototype.forEach.call(document.querySelectorAll('[data-after]'), function (element) {
            element.hidden = now < Number(element.dataset.after);
          });
        }

        function liveHtml(live) {
          return R.renderTurn({question: live.question, assistantHtml: '<div class="turn-content">' +
            '<div class="statusline"><span class="spin"></span>' + R.escapeHtml(live.status) +
            elapsedHtml(live.startedAt) + '</div>' +
            reasoningHtml(live, true) +
            // The reply is the engine's answer, and its mark is on screen with it (no Retry on a turn still running).
            (live.reply ? '<div class="turn-answer convmsg answer">' + (R.renderCheck ? R.renderCheck(live.check) : '') +
              R.renderMarkdown(live.reply) + '</div>' : '') +
            '</div>'});
        }

        function failedHtml(failed) {
          var error = '<div class="turn-content"><div class="answer error" role="alert">' + R.escapeHtml(failed.error) + '</div></div>';
          return failed.question ? R.renderTurn({question: failed.question, assistantHtml: error}) : error;
        }

        function scrollToEnd() {
          window.requestAnimationFrame(function () { scrollEl.scrollTop = scrollEl.scrollHeight; });
        }

        // The tabs the last read left out, told once in the status of the sheet being read, until the next question. It
        // waits for the saved chat, which says what was told before.
        function leftOutStatus() {
          if (!state.restoring) {
            var fresh = state.leftOut.filter(function (tab) { return !state.leftOutTold[tab.name]; });
            if (fresh.length) {
              fresh.forEach(function (tab) { state.leftOutTold[tab.name] = true; });
              state.leftOutNote = leftOutText(fresh) + ' The other tabs are read.';
            }
          }
          return state.leftOutNote && !state.sheetError
            ? '<div class="loading" role="status"><div class="statusline">' + R.escapeHtml(state.leftOutNote) + '</div></div>' : '';
        }

        // An empty sidebar is the composer and three starter questions, under the reading status while the
        // sheet is read. A chat adds the header: New chat, and the sheet's sync time.
        function render() {
          var html = state.turns.map(function (turn, index) {
            return '<div data-turn="' + index + '">' + turnHtml(turn, index) + '</div>';
          }).join('');
          if (state.live) html += '<div id="liveTurn">' + liveHtml(state.live) + '</div>';
          var empty = !html;
          if (empty && state.sheetError) html = '<div class="empty sheet-error">' + R.escapeHtml(state.sheetError) + '</div>';
          else if (empty && state.loading) html = loadingHtml(state.loading);
          threadEl.innerHTML = html + leftOutStatus();
          toplineEl.hidden = !state.turns.length;
          renderSync();
          suggestions.setActive(!state.turns.length && !state.live && !state.sheetError);
          tick();
          scrollToEnd();
        }

        // A failed question stays in the thread, with the reason in place of an answer (``key``: its turn's, when it
        // was asked).
        function keepFailed(question, error, key) {
          var failed = {question: question, error: errorText(error)};
          if (key) failed.key = key;
          state.turns = state.turns.concat([failed]).slice(-24);
        }

        // A chat deleted elsewhere: the next question starts a new one, and the turns on screen and the
        // history the assistant reads stay.
        function forgetConversation() {
          state.conversationId = null;
          state.syncedFingerprint = '';
          state.sourceHash = '';
        }

        // A turn whose retry started or came back repaints alone: the thread keeps its place and its open panels.
        function renderTurn(turn) {
          var index = state.turns.indexOf(turn), element = threadEl.querySelector('[data-turn="' + index + '"]');
          if (index < 0 || !element) return render();
          element.innerHTML = turnHtml(turn, index);
          tick();
        }

        // The answers retries put in a turn's place: a transcript the server built from an older one (a question
        // asked while the retry was out) takes them again.
        function revisedTranscript(history) {
          return state.revisions.reduce(function (list, revision) {
            return R.revisedHistory(list, revision.question, revision.was, revision.now);
          }, history);
        }

        // Retry (engine/retry.py: Gemini 4 Neon writes the query): the turn's question asked again with retry, in the
        // background. The turn's icon loads, the composer stays open, and the retry's answer takes the turn's place in
        // view (owner, 2026-11-27: "never ever wait for neon to show engine's answer ... the icon can change into
        // retry loading"). It runs at once for an answer served very likely wrong, and on a click of the mark's Retry.
        async function retryTurn(turn) {
          if (!turn || turn.retrying || turn.error || !turn.question || !R.revisedTurn) return;
          var was = {reply: turn.reply, check: turn.check}, conversation = state.conversationId, retried = null;
          turn.retrying = true;
          renderTurn(turn);
          try {
            var history = R.historyBefore(state.history, turn.question, turn.reply);
            var request = state.uploadOnce
              ? {question: turn.question, conversationId: conversation, sourceHash: state.sourceHash, history: history, retry: true}
              : {question: turn.question, tables: state.tables, conversationId: conversation, history: history, retry: true};
            if (turn.key) request.turnKey = turn.key;      // the server keeps the retry's answer beside the turn's
            var response = await callServer('askPrereasoner', request);
            response = window.RESULT_WIRE ? window.RESULT_WIRE.decode(response) : response;
            // The server keeps a newer retry's answer (another tab's): the turn's, as every reload shows it.
            var newer = R.keptRetry ? R.keptRetry(response) : null;
            if (newer) {
              retried = {reply: newer.reply, check: newer.check, analysis: newer.analysis || null, steps: [],
                asks: (newer.calls || []).map(function (call) { return call.read_as || call.question || ''; })};
            } else if (response && response.reply && response.traces) retried = finishedTurn(turn.question, response);
          } catch (_) {}
          turn.retrying = false;
          if (state.conversationId !== conversation || state.turns.indexOf(turn) < 0) return;   // a new chat by now
          var now = R.revisedTurn(was, retried);
          turn.check = now.check;
          if (now.replaced) {
            turn.reply = now.reply;
            turn.asks = retried.asks;
            turn.analysis = retried.analysis;
            turn.steps = retried.steps;
            state.revisions.push({question: turn.question, was: was.reply, now: now.reply});
            state.history = revisedTranscript(state.history).slice(-24);
          }
          renderTurn(turn);
          callServer('savePrereasonerSheetConversation', {conversationId: state.conversationId, state: snapshot()})
            .catch(function () {});
        }

        // A live event repaints only the running turn, so earlier turns keep their open panels.
        function renderLive() {
          var element = document.getElementById('liveTurn');
          if (!element || !state.live) return render();
          element.innerHTML = liveHtml(state.live);
          tick();
          scrollToEnd();
        }

        function setBusy(busy) {
          state.busy = busy;
          // Reading and answering must never lock the user's draft, and a question asked while the sheet
          // is still being read waits for that read.
          questionEl.disabled = false;
          sendEl.disabled = busy;
          newEl.disabled = busy || !state.ready;
          sendEl.setAttribute('aria-busy', busy ? 'true' : 'false');   // the send icon becomes a spinner
          renderSync();
        }

        // Follow the turn as it runs: the calls the assistant makes, each call's steps as they finish,
        // and the reply as it is written (lib/firebase-init.js subscribeTurn/subscribeRun).
        function startLive(live) {
          if (!state.uid || !window.subscribeTurn || !window.subscribeRun) return function () {};
          var jobs = {}, subscriptions = [];
          function refreshSteps() {
            var views = [];
            Object.keys(jobs).forEach(function (jobId) {
              var job = jobs[jobId];
              Object.keys(job.views).sort(function (a, b) { return Number(a) - Number(b); }).forEach(function (key) {
                views.push(Object.assign({}, job.views[key], {execution: job.views[key].execution || job.execution}));
              });
            });
            live.steps = R.stepsFromViews(views, {sourceName: sourceName()});
            renderLive();
          }
          subscriptions.push(window.subscribeTurn(state.uid, live.turnId, {
            onStatus: function (status) { if (status === 'done') live.done = true; },
            onCall: function (_, call) {
              if (!call || !call.jobId || jobs[call.jobId]) return;
              jobs[call.jobId] = {views: {}, execution: null};
              live.asks.push(String(call.question || ''));
              live.status = 'Reading as: “' + call.question + '”…';
              renderLive();
              subscriptions.push(window.subscribeRun(state.uid, call.jobId, {
                onView: function (key, view) {
                  if (!view || jobs[call.jobId].views[key]) return;
                  jobs[call.jobId].views[key] = view;
                  live.status = R.stepStatus(view);
                  refreshSteps();
                },
                onExecution: function (execution) { jobs[call.jobId].execution = execution; refreshSteps(); },
                onAnalysis: function (analysis) { if (analysis) { live.analysis = analysis; renderLive(); } },
                onCheck: function (check) { live.check = check; renderLive(); },   // the last call's mark is the turn's
                onTransportError: function (message) { live.status = message; renderLive(); }
              }));
            },
            onReply: function (text) { live.reply = String(text || ''); renderLive(); },
            onConversation: function (id) { if (id) live.conversationId = String(id); }
          }));
          return function () {
            subscriptions.forEach(function (stop) { try { stop(); } catch (_) {} });
          };
        }

        function finishedTurn(question, response) {
          var views = [], asks = [], analysis = null;
          (response.traces || []).forEach(function (trace) {
            if (trace.read_as || trace.question) asks.push(trace.read_as || trace.question);
            if (trace.analysis) analysis = trace.analysis;
            (trace.views || []).forEach(function (view) {
              views.push(Object.assign({}, view, {execution: view.execution || trace.execution}));
            });
          });
          return {question: question, reply: response.reply || 'No answer was returned.', asks: asks, analysis: analysis,
            steps: R.stepsFromViews(views, {sourceName: sourceName()}), conversationId: state.conversationId,
            check: R.turnCheck ? R.turnCheck((response.traces || []).map(function (trace) { return {engine: trace}; })) : null};
        }

        function snapshot() {
          var turns = state.turns.slice(-24).map(function (turn) {    // a retry still out is not a saved turn's state
            var kept = Object.assign({}, turn);
            delete kept.retrying;
            return kept;
          });
          return {client: 'google-sheets-addon', version: 2, turns: turns,
            history: state.history.slice(-24), syncedFingerprint: state.syncedFingerprint,
            syncedSourceHash: state.sourceHash, readMs: state.readMs || state.savedReadMs,
            leftOutTold: Object.keys(state.leftOutTold)};
        }

        // Saved sidebars: version 2 keeps the shared rail's steps; version 1 (before the shared rail)
        // kept its own step labels, shown as the step sentences.
        function restoredTurns(saved) {
          if (!saved || saved.client !== 'google-sheets-addon' || !Array.isArray(saved.turns)) return [];
          return saved.turns.map(function (turn) {
            if (saved.version === 2) return Object.assign({}, turn, {conversationId: state.conversationId});
            return {question: turn.question, reply: turn.reply, analysis: turn.analysis || null, asks: [],
              conversationId: state.conversationId, steps: (turn.reasoning || []).map(function (step, index) {
                return Object.assign({}, step, {index: index, description: step.label || ''});
              })};
          });
        }

        // The sheet's saved chat. A chat deleted elsewhere comes back empty. A failed read is tried again
        // with the next question, which fails rather than start a new chat over one it could not read:
        // treating a passing outage as an expired chat wiped saved conversations (2026-10-04). A script
        // that uploads a sheet once restores without the cells (`tables` null); an older one needs them.
        async function restore(tables, strict) {
          try {
            var restored = await callServer('restorePrereasonerSheetConversation', tables ? {tables: tables} : undefined);
            state.conversationId = restored.conversationId || null;
            state.turns = restoredTurns(restored.state);
            state.history = restored.state && Array.isArray(restored.state.history) ? restored.state.history.slice(-24) : [];
            // The chat's turns are the ones the server kept (engine/conversations.py TurnStore), each drawn as this
            // sidebar saved it: a turn asked in another sidebar, or one that settled after this one closed, is in it.
            if (R.mergedTurns && Array.isArray(restored.turns) && restored.turns.length) {
              var merged = R.mergedTurns(state.turns, restored.turns,
                {analysis: function (turn) { return turn.analysis; }});   // this sidebar keeps each turn's workbook
              state.turns = merged.turns.map(function (entry) {
                var kept = entry.kept;
                if (entry.saved) return entry.saved;
                if (kept.status === 'failed') return {question: kept.question, error: kept.reply, key: kept.key};
                return {question: kept.question, reply: kept.reply, analysis: kept.analysis, check: kept.check,
                  key: kept.key, steps: [], conversationId: state.conversationId,
                  asks: (kept.calls || []).map(function (call) { return call.read_as || call.question || ''; })};
              });
              if (merged.behind) {
                state.history = R.turnsHistory(state.turns.map(function (turn) {
                  return {question: turn.question, reply: turn.reply, failed: !!turn.error};
                })).slice(-24);
              }
            }
            state.turns = state.turns.slice(-24);
            state.syncedFingerprint = (restored.state && restored.state.syncedFingerprint) || '';
            state.savedReadMs = (restored.state && restored.state.readMs) || 0;
            ((restored.state && restored.state.leftOutTold) || []).forEach(function (name) { state.leftOutTold[name] = true; });
            // The stored sheet is the one this sidebar last uploaded only while the conversation still stores the
            // hash saved with that upload; otherwise the next question uploads the sheet again. Only a script that
            // uploads once restores without the cells, before the sidebar knows which script it runs.
            var savedHash = restored.state && restored.state.syncedSourceHash;
            state.sourceHash = !tables && state.conversationId && restored.sourceHash &&
              restored.sourceHash === savedHash ? restored.sourceHash : '';
            state.restored = true;
          } catch (error) {
            if (strict) throw error;
          }
        }

        // Upload once (2026-10-02): the sheet goes to the conversation before its first question and whenever
        // it changed; the first upload starts the conversation. A question then names it by hash: an eight-tab
        // workbook sent 9 MB of cells with every question (2026-10-05).
        async function syncSheet(question, tables, print) {
          var synced;
          try {
            synced = await uploadSheet(state.conversationId, question, tables);
          } catch (error) {
            if (!state.conversationId || !NOT_FOUND.test(errorText(error))) throw error;
            forgetConversation();                  // deleted elsewhere: the sheet starts a new chat
            synced = await uploadSheet(null, question, tables);
          }
          state.conversationId = synced.conversationId || state.conversationId;
          state.sourceHash = synced.sourceHash || '';
          state.syncedFingerprint = print;
        }

        // Straight to the API with the sidebar's sign-in: through google.script.run and Apps Script, 9 MB took 45 s
        // on its way to an engine that stored it in 1.3 s (2026-10-30). A sidebar whose sign-in failed (a browser
        // that blocks the frame's storage) has no token, and the script uploads for it (Code.js fetchJson_ measures
        // that body). The body is measured as it is posted, in UTF-8 bytes as the service measures it, gzip-compressed
        // where the browser compresses (upload-limits.js syncBody: syncBytes expanded, requestBytes as sent), and
        // refused here, in words, before it is sent: a sheet's CSV can double once escaped (the eleventh outside
        // review, 2026-12-17: 16.0 MB of CSV holding backslashes went out as 32.0 MB, refused by the service after the upload).
        async function uploadSheet(conversationId, question, tables) {
          var token = null;
          if (state.signedIn && window.__prereasonerLive && window.__prereasonerLive.idToken) {
            token = await state.signedIn.then(window.__prereasonerLive.idToken).catch(function () { return null; });
          }
          if (!token) {
            return callServer('syncPrereasonerConversation',
              {conversationId: conversationId, question: question, tables: tables});
          }
          var posted = await window.syncBody(JSON.stringify({id: conversationId || '', question: question, tables: tables.map(function (table) {
            return {name: table.name, data: table.data, source: table.source};
          })}), function (limit) {
            return new Error('The spreadsheet is larger than one upload holds (' + limit / 1048576 +
              ' MB); remove a tab or some of its rows.');
          });
          var response = await fetch(SYNC_URL, {method: 'POST',
            headers: Object.assign({'Content-Type': 'application/json', Authorization: 'Bearer ' + token}, posted.headers),
            body: posted.body});
          var body = await response.json().catch(function () { return {}; });
          if (!response.ok) throw new Error(body.error || 'Prereasoner could not sync this spreadsheet.');
          return {changed: !!body.changed, conversationId: body.conversation_id || conversationId,
            sourceHash: body.source_hash || ''};
        }

        // The sheet goes to its chat as soon as it is read, and the engine prepares it there (engine/prepared.py),
        // so a question finds it ready: it was sent with the first question, which waited a minute for the
        // preparation that started (2026-10-30). The chat is kept for this sheet, so opening it again sends nothing
        // unless it changed; it stays out of the conversations list until a question names it. A failure here is
        // tried again, and reported, by the next question.
        function uploadAtOpen() {
          if (!state.uploadOnce || !state.restored || !state.tables.length || state.busy) return;
          if (state.conversationId && state.sourceHash && state.print === state.syncedFingerprint) return;
          state.uploading = syncSheet('', state.tables, state.print).then(function () {
            return callServer('savePrereasonerSheetConversation', {conversationId: state.conversationId, state: snapshot()});
          }).catch(function () {}).then(function () { state.uploading = null; });
        }

        // `asked`: a starter question, asked without taking the draft out of the composer.
        async function submit(asked) {
          var question = (asked || questionEl.value).trim();
          if (!question || state.busy) return;
          if (!asked) questionEl.value = '';
          setBusy(true);
          var live = {question: question, turnId: randomId(), turnKey: R.newTurnKey(), startedAt: Date.now(), steps: [], asks: [], reply: '',
            status: state.loading ? 'Waiting for the sheet to finish reading…' : 'Reading the sheet…'};
          state.live = live;
          state.leftOutNote = '';
          render();
          var stopLive = function () {};
          try {
            if (state.restoring) await state.restoring;     // the chat asked for when the sidebar opened
            var tables = null, print = state.syncedFingerprint;
            // A sheet that took long to read, whose chat already stores it, does not wait for the read that opened
            // the sidebar: the question runs on the stored copy, whose age the header shows, and a sheet the read
            // finds changed is uploaded for the next one. Only a script that uploads once restores that copy's hash.
            if (state.loaded && state.conversationId && state.sourceHash && state.savedReadMs >= READ_REUSE_MS) {
              state.uploadOnce = true;
            } else {
              if (state.loaded) await state.loaded;          // the read that opened the sidebar
              // A sheet that reads quickly is read again, so an edit since then is in the answer; a slow one
              // uses its last read, whose age the header shows.
              tables = state.tables.length && state.readMs >= READ_REUSE_MS ? state.tables : null;
              if (!tables) {
                live.status = 'Reading the sheet…';
                renderLive();
                tables = await readSheet();
              }
              print = state.print;
              state.sheetError = '';
              if (state.uploading) {                         // sent when the sidebar opened
                live.status = 'Sending the sheet…';
                renderLive();
                await state.uploading;
              }
              if (!state.restored) await restore(state.uploadOnce ? null : tables, true);
              if (state.uploadOnce) {
                if (!state.conversationId || !state.sourceHash || print !== state.syncedFingerprint) {
                  live.status = state.conversationId ? 'Syncing the changed sheet…' : 'Sending the sheet…';
                  renderLive();
                  await syncSheet(question, tables, print);
                }
              } else if (state.conversationId && state.syncedFingerprint && print !== state.syncedFingerprint) {
                live.status = 'Syncing the changed sheet…';
                renderLive();
                try {
                  await callServer('syncPrereasonerConversation', {conversationId: state.conversationId, tables: tables});
                } catch (error) {
                  if (!NOT_FOUND.test(errorText(error))) throw error;
                  forgetConversation();
                }
              }
            }
            // The sheet itself, when the question ran on the stored copy and has to upload it after all.
            var readTables = async function () {
              if (tables) return;
              if (state.loaded) await state.loaded;
              tables = state.tables;
              print = state.print;
            };
            live.status = 'Understanding your question…';
            renderLive();
            if (state.signedIn) await Promise.race([state.signedIn.catch(function () {}),
              new Promise(function (resolve) { window.setTimeout(resolve, 5000); })]);
            stopLive = startLive(live);
            var ask = function () {
              return callServer('askPrereasoner', state.uploadOnce
                ? {question: question, conversationId: state.conversationId, sourceHash: state.sourceHash,
                   history: state.history, turnId: live.turnId, turnKey: live.turnKey}
                : {question: question, tables: tables, conversationId: state.conversationId,
                   history: state.history, turnId: live.turnId, turnKey: live.turnKey});
            };
            // Each request of the turn is a trace of its own, with its own listener: the chat service ends a refused
            // request's trace with an error, and a request sent again under its id finished from that trace (the
            // 2026-12-15 review). A request sent again takes a new id and listens afresh.
            var askAgain = function () {
              stopLive();
              live.turnId = randomId();
              live.done = false;
              live.reply = '';
              stopLive = startLive(live);
              return ask();
            };
            // A request that failed: its own live trace's answer when the trace finished the turn, else the failure.
            var fromTrace = function (error) {
              if (live.done && live.reply) return {reply: live.reply, conversationId: live.conversationId, history: [], traces: null};
              throw error;
            };
            var response;
            try {
              response = await ask();
              if (response && response.sourceChanged) {      // replaced since (another sidebar): upload it again, once
                await readTables();
                await syncSheet(question, tables, print);
                response = await askAgain();
                if (response && response.sourceChanged) throw new Error('The sheet keeps changing. Ask again in a moment.');
              }
            } catch (error) {
              if (state.conversationId && NOT_FOUND.test(errorText(error))) {
                forgetConversation();
                if (state.uploadOnce) {                       // a new chat stores the sheet first
                  await readTables();
                  await syncSheet(question, tables, print);
                }
                try { response = await askAgain(); } catch (again) { response = fromTrace(again); }
              } else {
                response = fromTrace(error);
              }
            }
            response = window.RESULT_WIRE ? window.RESULT_WIRE.decode(response) : response;
            state.conversationId = response.conversationId || live.conversationId || state.conversationId;
            var turn = response.traces ? finishedTurn(question, response)
              : {question: question, reply: live.reply, asks: live.asks, analysis: live.analysis || null, steps: live.steps,
                 conversationId: state.conversationId, check: live.check || null};
            // The server keeps another answer under this turn's key (a request delivered twice, its second run
            // refused): the turn is the kept answer, as every reload shows it (turn-renderer.js keptAnswer). Its steps
            // are not this reply's, and the live ones mix both runs: none are drawn.
            var kept = R.keptAnswer ? R.keptAnswer(response, question) : null;
            if (kept) {
              turn = {question: question, reply: kept.reply, asks: [], analysis: kept.analysis || null, steps: [],
                conversationId: state.conversationId, check: kept.check || null};
            }
            turn.key = live.turnKey;
            state.turns = state.turns.concat([turn]).slice(-24);
            var history = response.history;
            if (kept && history && history.length && history[history.length - 1].role === 'assistant') {
              history = history.slice(0, -1).concat([{role: 'assistant', content: kept.reply}]);   // the turn's own answer
            }
            state.history = history && history.length ? revisedTranscript(history).slice(-24)
              : state.history.concat([{role: 'user', content: question}, {role: 'assistant', content: turn.reply}]).slice(-24);
            state.syncedFingerprint = print;
            state.live = null;
            render();
            // Kept for this sheet only once the turn belongs to a conversation. A failed save loses
            // nothing on screen; the next answer saves the whole sidebar again.
            if (state.conversationId) {
              callServer('savePrereasonerSheetConversation', {conversationId: state.conversationId, state: snapshot()})
                .catch(function () {});
            }
            // An answer very likely wrong: its retry starts now, in the background; the composer is open.
            if (R.owesRetry && R.owesRetry(turn.check)) retryTurn(turn);
          } catch (error) {
            state.live = null;
            keepFailed(question, error, live.turnKey);
            if (!questionEl.value.trim()) questionEl.value = question;
            render();
          } finally {
            stopLive();
            setBusy(false);
            questionEl.focus();
          }
        }

        document.getElementById('composer').addEventListener('submit', function (event) {
          event.preventDefault();
          submit();
        });
        threadEl.addEventListener('click', function (event) {   // an answer mark's Retry: the turn's question, retried in place
          var button = event.target.closest('[data-retry]');
          if (button) retryTurn(state.turns[Number(button.getAttribute('data-retry'))]);
        });
        questionEl.addEventListener('keydown', function (event) {
          if (!state.busy && event.key === 'Enter' && !event.altKey && !event.shiftKey && !event.ctrlKey && !event.metaKey) {
            event.preventDefault();
            submit();
          }
        });
        newEl.addEventListener('click', async function () {
          if (state.busy) return;
          setBusy(true);
          try {
            if (state.uploading) await state.uploading;
            await callServer('clearPrereasonerSheetConversation');
            state.conversationId = null;
            state.turns = [];
            state.history = [];
            state.revisions = [];
            state.syncedFingerprint = '';
            state.sourceHash = '';
            render();
          } catch (error) {
            keepFailed('', error);
            render();
          } finally {
            setBusy(false);
          }
          uploadAtOpen();                    // the new chat stores the sheet before its first question
        });

        syncEl.addEventListener('click', async function () {
          if (state.busy || state.syncing || state.loading) return;
          try {
            await readSheet();
            state.sheetError = '';
            uploadAtOpen();                  // a sheet the click finds changed is ready for the next question
          } catch (error) {
            keepFailed('', error);
          }
          render();
        });

        // Opening: the reading status at once, this sheet's saved chat as soon as it comes back, the starters
        // as soon as the headers are read, and the cells and the sign-in after them. A saved chat waited for
        // the whole read, a minute and a half on a six-tab workbook (2026-10-07); it now shows at once, the
        // read going on as the header's "Syncing…". A script published before upload once refuses a restore
        // without the cells, and restores after the read as before.
        setBusy(false);
        state.loading = {stage: 'reading', startedAt: Date.now(), tabs: 0};
        state.syncing = true;
        render();
        window.setInterval(function () { tick(); renderSync(); }, 1000);
        state.restoring = restore(null).then(function () {
          state.restoring = null;
          if (!state.restored) return;
          state.ready = true;                // a new chat needs no cells
          render();
          setBusy(state.busy);
        });
        readSuggestionMetadata();            // headers only: starts before the full read
        var contextStarted = Date.now();
        state.loaded = callServer('getSidebarContext').then(async function (context) {
          useContext(context);
          try {
            var workbook = await readTabs(context);
            state.loading.stage = 'preparing';
            render();
            await takeWorkbook(workbook, contextStarted);
          } catch (error) {
            state.sheetError = errorText(error);
            return;
          }
          // Independent of restore/answers. A slow or unavailable suggestion never blocks typing.
          refreshSuggestions();
          if (state.restoring) await state.restoring;
          if (state.uploadOnce) return uploadAtOpen();   // its chat was asked for when the sidebar opened
          if (state.restored) return;
          state.loading.stage = 'restoring';
          render();
          await restore(state.tables);
        }).catch(function (error) {
          state.sheetError = errorText(error);
        }).then(function () {
          state.loading = null;
          state.loaded = null;
          state.syncing = false;
          state.ready = true;
          render();
          setBusy(state.busy);               // a question asked while reading is still being answered
          if (!state.busy) questionEl.focus();
        });
      })();
