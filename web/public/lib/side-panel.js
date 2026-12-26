// The panel the Google Sheets sidebar and the Excel task pane share: the chat with the question being answered, the sheet
// read, stored in its chat and asked about, what the panel says meanwhile, the header, the starters and the question box.
// Each panel reads its own sheet and reaches the services its own way (office/sheets/sidebar.js, office/excel/taskpane.js);
// turn-renderer.js draws a turn and side-panel.css is the look. An empty panel is the composer and three starter questions,
// over the reading status while the sheet is read; a chat, from its first question on, adds the header: New chat, and the
// sheet's sync time.
(function (root) {
  'use strict';
  var R = root.PrereasonerTurnRenderer;
  var KEPT = 24;                                          // the turns, and the messages, a saved panel holds
  // A sheet whose read takes this long is not read again before every question: the question uses the last read, and the
  // header says how old it is (a click reads it again). A six-tab workbook spent five minutes reading before each question
  // (2026-10-04); a small sheet reads in a second or two and is always read fresh.
  var READ_REUSE_MS = 15000;
  // The chat service's answer for a conversation deleted elsewhere (orchestrator/server.py).
  var NOT_FOUND = /conversation not found/i;

  // Which tabs a read left out and why.
  function leftOutText(leftOut) {
    return 'Not read: ' + leftOut.map(function (tab) { return '“' + tab.name + '” (' + tab.reason + ')'; }).join(', ') + '.';
  }

  // The page of a turn's full analysis: its chat's, opened on the workbook the answer came from. ``query``: what the
  // host's own sign-in needs of that page.
  function turnUrl(base, turn, query) {
    if (!turn.conversationId) return '';
    var analysis = turn.analysis || {}, id = String(analysis.analysis_id || ''), revision = Number(analysis.revision);
    var named = /^a_[0-9a-f]{32}$/.test(id) && Number.isInteger(revision) && revision >= 1 && revision <= 1000000;
    var search = Object.assign({}, query, named ? {analysis_id: id, revision: revision} : {});
    var text = new URLSearchParams(search).toString();
    return base + encodeURIComponent(turn.conversationId) + (text ? '?' + text : '');
  }

  // Saved chats as links to their pages, each its question and when it was last asked, or what will stand here while there
  // is none. ``urlOf(id)``: a chat's page.
  function historyHtml(conversations, urlOf) {
    var listed = (conversations || []).filter(function (conversation) {
      return conversation && /^c_[0-9a-f]{32}$/i.test(String(conversation.id || ''));
    });
    if (!listed.length) return '<p class="history-empty">Your previous conversations will appear here.</p>';
    return listed.map(function (conversation) {
      var when = R.shortTime(conversation.ts);
      return '<a class="history-item" href="' + R.escapeAttribute(urlOf(String(conversation.id))) + '" target="_blank" rel="noopener noreferrer">' +
        '<span class="history-question">' + R.escapeHtml(conversation.question || 'Untitled chat') + '</span>' +
        (when ? '<span class="history-time">' + R.escapeHtml(when) + '</span>' : '') + '</a>';
    }).join('');
  }

  // What the engine read, call by call, as a turn's read-as line says it.
  function readings(calls) {
    return calls.map(function (call) { return String(call.read_as || call.question || ''); });
  }

  // The steps of a turn's engine calls, in the order they ran.
  function stepsOf(calls, sourceName) {
    var views = [];
    calls.forEach(function (call) {
      (call.views || []).forEach(function (view) {
        if (view) views.push(Object.assign({}, view, {execution: view.execution || call.execution}));
      });
    });
    return R.stepsFromViews(views, {sourceName: sourceName});
  }

  function analysisOf(calls) {
    return calls.reduce(function (found, call) { return call.analysis || found; }, null);
  }

  // A reply's engine calls: the chat service's traces hold each call's response under ``engine``, and the add-on's script
  // sends the parts a panel draws (sheets-addon/Code.js traceSummary_).
  function callsOf(traces) {
    return (traces || []).map(function (trace) {
      var engine = trace.engine;
      return engine ? Object.assign({}, engine, {question: trace.question || engine.question, read_as: trace.read_as || engine.read_as})
        : trace;
    });
  }

  // Whether these calls ended in one that failed (turn-renderer.js endedInFailure).
  function failedIn(calls) {
    return R.endedInFailure(calls.map(function (call) { return {engine: call}; }));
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

  // Time since `since`, once it is long enough to reassure ("· 1:42"), filled in by `tick`.
  function elapsed(since) {
    return '<span class="elapsed" data-since="' + Number(since) + '"></span>';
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

  // ``host``: what each panel does its own way.
  //   client             the panel's name in the chat it saves
  //   noun, file         what the panel calls the thing it reads, in short and in full: 'sheet' and 'spreadsheet'
  //   url(turn)          the page of a turn's full analysis, '' when it has none
  //   suggest(schema)    the service's starter questions for the sheet's headers
  //   headers()          the sheet's headers alone, ahead of its cells: {sheets, active_sheet, scope}
  //   read()             the sheet's cells, and tables(cells) the tables made of them, with the tabs left out ({name,
  //                      reason}) and the tab in view: {tables, leftOut, active}
  //   restore()          the chat saved for this sheet: {conversationId, sourceHash, state, turns}
  //   upload(id, question, tables)   stores the sheet in that chat, or in a new one: {conversationId, sourceHash}
  //   send(request)      asks ``request`` ({question, conversationId, sourceHash, history, turnKey, retry}) and follows it
  //                      (``follow``; a retry is not followed): {reply, conversationId, history, traces, kept}, no traces
  //                      where the live trace alone answered, or {sourceChanged} when the chat stores another copy
  //   save(id, snapshot), clear()   keeps the chat for this sheet; starts a new one at the service
  //   errorText(error)   a failure in words
  // Returns {state, open, render, setBusy, say, follow, waiting}: ``open`` reads the sheet and its saved chat, ``say`` puts
  // a line in the running question's status, and ``waiting`` says what the panel waits for the person to do.
  function create(host) {
    var element = function (id) { return document.getElementById(id); };
    var threadEl = element('thread'), scrollEl = element('scroll'), toplineEl = element('topline'), syncEl = element('syncStatus');
    var newEl = element('newConversation'), questionEl = element('question'), sendEl = element('send');
    var thread = R.createThread(threadEl, scrollEl);
    // `conversationId`: the sheet's chat, which stores the sheet the panel last uploaded: `sourceHash` names that copy, and
    // `storedPrint` is the fingerprint of the tables it was made from. `tables`, `print`, `readMs`: the last read, its
    // fingerprint and how long it took (`savedReadMs`: the one the saved chat remembers); `headers`, `active`: the sheet's
    // headers and the tab in view.
    // `live`: the question being answered. `loading`: the read that opened the panel ({stage, startedAt, tabs}), `loaded`
    // its promise. `restoring`: the saved chat still being fetched; `restored`: it is here.
    // `syncing`, `uploading`: the sheet being read, being sent. `waiting`: what the panel waits for the person to do.
    // `waited`: the read now running, or the last one, had to wait for that. `reading`: the read a click on the sync status
    // started. `leftOut`: the tabs the last read left out, each told once (`leftOutTold`, kept with the saved chat).
    // `sheetError`: why the sheet could not be read. `unsent`: why its last upload failed, until one succeeds. `notice`:
    // why New chat or a sync failed, shown under the chat until the next thing the person does. `ready`: a new chat can
    // be started. `revisions`: the answers retries put in a turn's place.
    var state = {turns: [], history: [], revisions: [], live: null, loading: null, loaded: null, restoring: null, restored: false,
      busy: false, ready: false, conversationId: null, tables: [], print: '', readMs: 0, savedReadMs: 0, headers: null, active: '',
      sourceHash: '', storedPrint: '', syncing: false, uploading: null, syncedAt: 0, waiting: '', waited: false, reading: null, leftOut: [],
      leftOutTold: {}, leftOutNote: '', sheetError: '', unsent: '', notice: ''};
    // Starters show as soon as the headers are read, while the cells are still being read; a saved chat that comes back
    // replaces them. They waited for the whole read, ten minutes on a six-tab workbook (2026-10-04).
    var suggestions = root.PrereasonerSuggestions.create({
      container: element('suggestions'), request: host.suggest, ask: function (question) { ask(question); }
    });

    // The steps are open while the question runs; the thread keeps them closed where the person closed them.
    function reasoningHtml(turn, live) {
      var steps = turn.steps || [];
      if (!steps.length) return '';
      var url = live ? '' : host.url(turn);
      var tree = R.renderReasoningTree(steps, function (step, index) {
        return R.renderStepLink(step, index, url ? {href: url, title: 'Open this reasoning in Prereasoner'} : {});
      });
      var name = turn.analysis ? R.analysisName(turn.analysis) : '';
      return R.renderReasoningPanel({
        title: name ? 'Reasoning steps for ' + name : 'Reasoning steps', bodyHtml: tree, analysisUrl: url, open: live
      });
    }

    // A finished turn. What the engine read stands over it when it differs from what was typed (a follow-up made whole, or
    // a question Gemini reworded so the search could read it): the line the live "Reading as" status becomes. It was
    // appended to the answer as "Gemini reworded the question as: ..." (2026-10-04). `index`: the turn's place in
    // state.turns, which the mark's Retry names (a delegated click on the thread).
    function turnHtml(turn, index) {
      if (turn.error) return failedHtml(turn, index);
      var reading = R.renderAsks(turn.asks || [], turn.question);
      return R.renderTurn({question: turn.question, assistantHtml: (reading ? '<div class="turn-reading">' + reading + '</div>' : '') +
        R.renderAssistantTurn({reasoningHtml: reasoningHtml(turn, false), reply: turn.reply || 'No answer was returned.',
          checkHtml: R.renderCheck(turn.check, 'data-retry="' + index + '"', turn.retrying),
          afterHtml: R.renderResultLink(turn.reply, host.url(turn))})});
    }

    // A question that failed, with the reason in place of an answer. The last one offers to be asked again; the composer
    // took it back as well, so a question that failed stood on screen twice (2026-12-24).
    function failedHtml(failed, index) {
      var last = index === state.turns.length - 1 && !state.live;
      return R.renderTurn({question: failed.question,
        assistantHtml: R.renderFailure(failed.error, last ? R.askAgainAction(failed.error, 'data-again') : null)});
    }

    // What is running, until the reply is there: the reply is the engine's answer, and its mark is on screen with it (no
    // Retry on a turn still running).
    function liveHtml(live) {
      return R.renderTurn({question: live.question, assistantHtml: '<div class="turn-content">' +
        (live.reply ? '' : R.renderStatus(state.waiting || live.status, elapsed(live.startedAt))) + reasoningHtml(live, true) +
        (live.reply ? R.renderAnswer(live.reply, R.renderCheck(live.check)) : '') + '</div>'});
    }

    // What the panel is doing while it reads the sheet, from the first moment. A six-tab workbook left the sidebar blank
    // for ten minutes, and the user took it for broken (2026-10-04).
    function loadingHtml(loading) {
      var text = loading.stage === 'preparing' ? 'Preparing your sheets…'
        : loading.tabs ? 'Reading ' + loading.tabs + (loading.tabs === 1 ? ' tab…' : ' tabs…') : 'Reading your ' + host.file + '…';
      return '<div class="loading" role="status">' + R.renderStatus(state.waiting || text, elapsed(loading.startedAt)) +
        '<div class="loading-hint" data-after="' + (loading.startedAt + 20000) + '" hidden>' +
        'Large ' + host.file + 's take a few minutes to read.</div></div>';
    }

    // The tabs the last read left out, told once in the status of the sheet being read, until the next question. It waits
    // for the saved chat, which says what was told before.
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

    // The header's right side: whether the sheet is being read or sent, how old the read the next question uses is, or that
    // it could not be read or sent. A click reads the sheet again. It said "Synced just now" over an upload that had
    // failed (2026-12-24).
    function renderSync() {
      var syncing = state.syncing || !!state.loading || !!state.uploading, failed = state.sheetError || state.unsent;
      var text = syncing ? 'Syncing…' : failed ? 'Not synced'
        : state.syncedAt ? 'Synced ' + ago(Date.now() - state.syncedAt) : '';
      var label = syncEl.querySelector('span');
      if (label.textContent !== text) label.textContent = text;
      syncEl.hidden = !text;
      syncEl.dataset.state = syncing ? 'syncing' : failed ? 'unsent' : 'synced';
      syncEl.title = syncing ? 'Reading the ' + host.file : failed ? failed + ' Click to try again.' : 'Sync now';
      syncEl.disabled = syncing || state.busy;
    }

    // The chat, part by part (turn-renderer.js createThread): the finished turns, the running one, and what the panel says
    // of the sheet.
    function render() {
      var parts = state.turns.map(function (turn, index) { return {key: turn, html: turnHtml(turn, index)}; });
      if (state.live) parts.push({key: 'live', html: '<div id="liveTurn">' + liveHtml(state.live) + '</div>'});
      var empty = !parts.length, status = '';
      if (empty && state.sheetError) {
        status = '<div class="turn-failure"><div class="empty sheet-error">' + R.escapeHtml(state.sheetError) + '</div>' +
          '<button type="button" class="turn-action" data-reopen>Try again</button></div>';
      } else if (empty && state.loading) status = loadingHtml(state.loading);
      else if (state.waiting && !state.live && !state.loading) status = '<div class="loading" role="status">' + R.renderStatus(state.waiting) + '</div>';
      if (state.notice) status += R.renderFailure(state.notice);
      status += leftOutStatus();
      // The header and the starters first: they take their room from the chat, whose end then stays in view.
      toplineEl.hidden = empty;
      renderSync();
      suggestions.setActive(!state.turns.length && !state.live && !state.sheetError);
      thread.draw(status ? parts.concat({key: 'status', html: status}) : parts);
      tick();
    }

    // Reading and answering never lock the question box: a question asked while the sheet is still being read waits for
    // that read, and the next one can be typed while an answer is on its way.
    function setBusy(busy) {
      state.busy = busy;
      sendEl.disabled = busy;
      newEl.disabled = busy || !state.ready;
      renderSync();
    }

    // The running question's status line, as each part of its work begins.
    function say(status) {
      if (!state.live) return;
      state.live.status = status;
      render();
    }

    // What the panel waits for the person to do before it can go on, in place of its status; '' once they have.
    function waiting(text) {
      state.waiting = text;
      if (text) state.waited = true;
      render();
    }

    function sourceName() {
      return state.tables.length === 1 ? state.tables[0].name : 'your data';
    }

    // The running question as its live trace shows it: the engine calls made so far, in order, and the reply as it is
    // written. The last call's mark is the turn's.
    function follow(traces, reply) {
      var live = state.live, calls = callsOf(traces), last = calls[calls.length - 1];
      if (!live) return;
      if (last) {
        live.status = (last.views || []).length ? R.stepStatus(last.views[last.views.length - 1]) : 'Reading as: “' + last.question + '”…';
      }
      live.asks = readings(calls);
      live.steps = stepsOf(calls, sourceName());
      live.analysis = analysisOf(calls);
      live.check = (last && last.check) || null;
      live.failed = failedIn(calls);
      live.reply = String(reply || '');
      render();
    }

    // A turn the server keeps (turn-renderer.js keptTurn), as the chat draws it. Its steps are on its page.
    function keptTurn(kept) {
      if (kept.status === 'failed') return {question: kept.question, error: kept.reply, key: kept.key};
      return {question: kept.question, reply: kept.reply, asks: readings(kept.calls || []), analysis: kept.analysis || null,
        steps: [], conversationId: state.conversationId, check: kept.check || null, key: kept.key};
    }

    // An answered question from the service's reply. The live trace alone answers a request that failed after its turn
    // finished: such a reply has no traces, and its steps are the ones followed.
    function answeredTurn(question, response, live) {
      var calls = callsOf(response.traces);
      return response.traces ? {question: question, reply: response.reply || 'No answer was returned.', asks: readings(calls),
          analysis: analysisOf(calls), steps: stepsOf(calls, sourceName()), conversationId: state.conversationId,
          check: R.turnCheck(calls.map(function (call) { return {engine: call}; }))}
        : {question: question, reply: response.reply, asks: live.asks, analysis: live.analysis, steps: live.steps,
          conversationId: state.conversationId, check: live.check};
    }

    // The running question answered: its turn, and the transcript the next question is read with. A reply that is the words
    // of a failed engine call is a failure, as the server keeps it and a reload shows it.
    function answered(live, response) {
      // The server keeps another answer under this turn's key (a request delivered twice, its second run refused): the turn
      // is the kept answer, as every reload shows it (turn-renderer.js keptAnswer). Its steps are not this reply's, and the
      // live ones mix both runs: none are drawn.
      var kept = R.keptAnswer(response, live.question);
      // How the last engine call ended is the reply's word, and the live trace's where the reply does not say.
      var calls = callsOf(response.traces), last = calls[calls.length - 1];
      if (!kept && (last && last.status ? failedIn(calls) : live.failed)) throw new Error(response.reply || 'No answer was returned.');
      var turn = kept ? keptTurn(kept) : answeredTurn(live.question, response, live), history = response.history;
      if (kept && history && history.length && history[history.length - 1].role === 'assistant') {
        history = history.slice(0, -1).concat([{role: 'assistant', content: kept.reply}]);   // the turn's own answer
      }
      state.history = history && history.length ? revisedTranscript(history)
        : state.history.concat([{role: 'user', content: live.question}, {role: 'assistant', content: turn.reply}]).slice(-KEPT);
      return turn;
    }

    // `asked`: a starter question or a failed one, asked without taking the draft out of the composer. `key`: the failed
    // question's own turn key.
    async function ask(asked, key) {
      var question = (asked || questionEl.value).trim();
      if (!question || state.busy) return;
      if (!asked) questionEl.value = '';
      var live = {question: question, turnKey: key || R.newTurnKey(), startedAt: Date.now(), status: state.loading ? 'Waiting for the ' + host.noun + ' to finish reading…' : 'Reading the ' + host.noun + '…'};
      state.live = live;
      state.leftOutNote = '';
      state.notice = '';
      setBusy(true);
      render();
      thread.toEnd();
      try {
        var turn = answered(live, await answerFor(live));
        turn.key = live.turnKey;
        state.turns = state.turns.concat([turn]).slice(-KEPT);
        state.live = null;
        render();
        save();
        // An answer very likely wrong: its retry starts now, in the background; the composer is open.
        if (R.owesRetry(turn.check)) retryTurn(turn);
      } catch (error) {
        state.live = null;
        // It stays in the thread, with the reason in place of an answer. One whose reason is that it has to be worded another
        // way is in the empty question box as well, to be reworded.
        var reason = host.errorText(error);
        state.turns = state.turns.concat([{question: question, error: reason, key: live.turnKey}]).slice(-KEPT);
        if (!R.askAgainAction(reason, '') && !questionEl.value) questionEl.value = question;
        render();
      } finally {
        setBusy(false);
        // The next question goes here, unless the person has gone back to the sheet: the answer took the keys away from the
        // cell they were typing in.
        if (document.hasFocus()) questionEl.focus();
      }
    }

    // The service's reply to the running question: the sheet read and stored where it has to be, then the question asked of
    // that copy, once more when another panel replaced it or the chat was deleted meanwhile.
    async function answerFor(live) {
      await prepared(live.question);
      var send = async function () {
        Object.assign(live, {steps: [], asks: [], reply: '', analysis: null, check: null});   // each request has its own trace
        say('Understanding your question…');
        var response = await host.send({question: live.question, conversationId: state.conversationId, sourceHash: state.sourceHash,
          history: state.history, turnKey: live.turnKey});
        state.conversationId = response.conversationId || state.conversationId;
        return response;
      };
      try {
        var response = await send();
        if (!response.sourceChanged) return response;
        await storeAgain(live.question);
        response = await send();
        if (!response.sourceChanged) return response;
      } catch (error) {
        if (!state.conversationId || !NOT_FOUND.test(host.errorText(error))) throw error;
        forget();
        await storeAgain(live.question);
        return await send();
      }
      throw new Error('The ' + host.noun + ' keeps changing. Ask again in a moment.');
    }

    // Before a question names the sheet: the saved chat is here, and it stores the sheet as it is now. A sheet that took
    // long to read, whose chat stores it, does not wait for the read that opened the panel: the question runs on the stored
    // copy, whose age the header shows, and a sheet that read finds changed is uploaded for the next one. A sheet that
    // reads quickly is read again, so an edit since is in the answer; a slow one's question uses its last read, or waits for
    // the one the person has just asked for with a click on the sync status, and reads again where that failed.
    async function prepared(question) {
      if (state.restoring) await state.restoring;
      if (state.loaded && state.sourceHash && state.savedReadMs >= READ_REUSE_MS) return;
      if (state.loaded) await state.loaded;
      if (state.reading) {
        say('Reading the ' + host.noun + '…');
        await state.reading.catch(function () {});
      }
      if (!state.tables.length || state.sheetError || state.readMs < READ_REUSE_MS) {
        say('Reading the ' + host.noun + '…');
        await readSheet();
      }
      if (state.uploading) {
        say('Sending the ' + host.noun + '…');
        await state.uploading;
      }
      if (!state.restored) await restore();
      if (isStored()) return;
      say(state.conversationId ? 'Syncing the changed ' + host.noun + '…' : 'Sending the ' + host.noun + '…');
      await store(question);
    }

    // Try again on the failed question at the end of the chat: the same question under the same key, so the turn the server
    // kept as failed takes the answer (engine/conversations.py TurnStore.record).
    function tryAgain() {
      var failed = state.turns[state.turns.length - 1];
      if (state.busy || !failed || !failed.error) return;
      state.turns = state.turns.slice(0, -1);
      ask(failed.question, failed.key);
    }

    // The answers retries put in a turn's place: a transcript the server built from an older one (a question asked while the
    // retry was out) takes them again.
    function revisedTranscript(history) {
      return state.revisions.reduce(function (list, revision) {
        return R.revisedHistory(list, revision.question, revision.was, revision.now);
      }, history).slice(-KEPT);
    }

    // Retry (engine/retry.py: Gemini 4 Neon writes the query): the turn's question asked again with retry, in the
    // background. The turn's icon loads, the composer stays open, and the retry's answer takes the turn's place in view
    // (owner, 2026-11-27: "never ever wait for neon to show engine's answer ... the icon can change into retry loading").
    // It runs at once for an answer served very likely wrong, and on a click of the mark's Retry. It reads the copy the chat
    // stores, as its question did; a reopened panel that does not know that copy yet stores the sheet first, and one that
    // another panel replaced is stored again: a Retry pressed meanwhile did not finish (2026-12-25).
    async function retryTurn(turn) {
      if (!turn || turn.retrying || turn.error || !turn.question) return;
      var was = {reply: turn.reply, check: turn.check}, retried = null;
      turn.retrying = true;
      render();
      try {
        if (!state.sourceHash) await prepared(turn.question);
        // Its turn's key, where the turn has one (an older saved turn has none): the server keeps the retry beside it.
        var send = function () {
          return host.send(Object.assign({question: turn.question, conversationId: state.conversationId,
            sourceHash: state.sourceHash, history: R.historyBefore(state.history, turn.question, turn.reply), retry: true},
            turn.key ? {turnKey: turn.key} : {}));
        };
        var response = await send();
        if (response && response.sourceChanged) {
          await storeAgain(turn.question);
          response = await send();
        }
        // The server keeps a newer retry's answer (another tab's): the turn's, as every reload shows it.
        var newer = R.keptRetry(response);
        retried = newer ? keptTurn(newer)
          : response && response.reply && response.traces && !response.error ? answeredTurn(turn.question, response) : null;
      } catch (_) { /* the turn keeps its answer; its mark says the retry did not finish */ }
      turn.retrying = false;
      if (state.turns.indexOf(turn) < 0) return;          // a new chat by now
      var now = R.revisedTurn(was, retried);
      turn.check = now.check;
      if (now.replaced) {
        turn.reply = now.reply;
        turn.asks = retried.asks;
        turn.analysis = retried.analysis;
        turn.steps = retried.steps;
        state.revisions.push({question: turn.question, was: was.reply, now: now.reply});
        state.history = revisedTranscript(state.history);
      }
      render();
      save();
    }

    // The sheet's saved chat. The chat as this panel saved it stands beside the turns the server kept
    // (engine/conversations.py TurnStore), each drawn as the panel saved it: a turn asked in another panel, or one that
    // settled after this one closed, is in the chat all the same. A chat deleted elsewhere comes back empty. A failed read
    // is tried again with the next question, which fails rather than start a new chat over one it could not read: treating
    // a passing outage as an expired chat wiped saved conversations (2026-10-04).
    async function restore() {
      var restored = await host.restore();
      var saved = restored.state && restored.state.client === host.client && restored.state.version === 2 ? restored.state : {};
      var kept = restored.turns;
      state.conversationId = restored.conversationId || null;
      // Until 2026-12-24 a New chat or a sync that failed was saved as a turn that asked nothing: those are no turns.
      state.turns = (Array.isArray(saved.turns) ? saved.turns : []).filter(function (turn) { return turn && turn.question; })
        .map(function (turn) { return Object.assign({}, turn, {conversationId: state.conversationId}); });
      state.history = (Array.isArray(saved.history) ? saved.history : []).slice(-KEPT);
      if (Array.isArray(kept) && kept.length) {
        var merged = R.mergedTurns(state.turns, kept, {analysis: function (turn) { return turn.analysis; }});
        state.turns = merged.turns.map(function (entry) {
          return entry.saved ? Object.assign({}, entry.saved, {asks: R.mergedReadings(entry.saved.asks, entry.saved.reply, entry.kept)})
            : keptTurn(entry.kept);
        });
        if (merged.behind) {
          state.history = R.turnsHistory(state.turns.map(function (turn) {
            return {question: turn.question, reply: turn.reply, failed: !!turn.error};
          })).slice(-KEPT);
        }
      }
      state.turns = state.turns.slice(-KEPT);
      (saved.leftOutTold || []).forEach(function (name) { state.leftOutTold[name] = true; });
      state.savedReadMs = saved.readMs || 0;
      state.storedPrint = saved.syncedFingerprint || '';
      // The stored sheet is the one this panel last uploaded only while the conversation still stores the hash saved with
      // that upload; otherwise the next question uploads the sheet again.
      state.sourceHash = state.conversationId && restored.sourceHash && restored.sourceHash === saved.syncedSourceHash
        ? restored.sourceHash : '';
      state.restored = true;
    }

    // The chat kept for its sheet, once it is a chat. A retry still out is not a saved turn's state, and neither is the
    // question being answered. A failed save loses nothing on screen; the next answer saves the whole panel again.
    function save() {
      if (!state.conversationId) return Promise.resolve();
      return host.save(state.conversationId, {client: host.client, version: 2, syncedFingerprint: state.storedPrint,
        syncedSourceHash: state.sourceHash, readMs: state.readMs || state.savedReadMs, turns: state.turns.map(function (turn) {
          var kept = Object.assign({}, turn);
          delete kept.retrying;
          return kept;
        }), history: state.history.slice(-KEPT), leftOutTold: Object.keys(state.leftOutTold)}).catch(function () {});
    }

    // A chat deleted elsewhere: the next question starts a new one, and the turns on screen and the history the assistant
    // reads stay.
    function forget() {
      state.conversationId = null;
      state.storedPrint = '';
      state.sourceHash = '';
    }

    // Upload once (2026-10-02): the sheet goes to the conversation before its first question and whenever it changed; the
    // first upload starts the conversation. A question then names it by hash: an eight-tab workbook sent 9 MB of cells with
    // every question (2026-10-05). A chat deleted elsewhere starts anew: the Excel pane failed every question once its
    // chat was gone and the workbook had changed (2026-12-24).
    async function store(question) {
      var tables = state.tables, print = state.print, stored;
      try {
        try {
          stored = await host.upload(state.conversationId, question, tables);
        } catch (error) {
          if (!state.conversationId || !NOT_FOUND.test(host.errorText(error))) throw error;
          forget();
          stored = await host.upload(null, question, tables);
        }
      } catch (error) {
        state.unsent = host.errorText(error);
        throw error;
      }
      state.unsent = '';
      state.conversationId = stored.conversationId || state.conversationId;
      state.sourceHash = stored.sourceHash || '';
      state.storedPrint = print;
    }

    // Whether the chat stores the sheet as it was last read.
    function isStored() {
      return !!state.sourceHash && state.print === state.storedPrint;
    }

    // A question that ran on the stored copy and has to upload the sheet after all.
    async function storeAgain(question) {
      if (state.loaded) await state.loaded;
      if (!state.tables.length) await readSheet();
      await store(question);
    }

    // The sheet goes to its chat as soon as it is read, and the engine prepares it there (engine/prepared.py), so a
    // question finds it ready: it was sent with the first question, which waited a minute for the preparation that started
    // (2026-10-30). The chat is kept for this sheet, so opening it again sends nothing unless it changed; it stays out of
    // the conversations list until a question names it. A failure here is tried again, and reported, by the next question.
    // One upload at a time: New chat pressed while a click's read ran sent the sheet twice, to two chats (2026-12-24).
    function storeAhead() {
      if (!state.restored || !state.tables.length || state.busy || state.uploading || isStored()) return;
      var print = state.print;
      state.uploading = store('').then(save).catch(function () {}).then(function () {
        state.uploading = null;
        renderSync();
        if (state.print !== print) storeAhead();           // read again meanwhile
      });
      renderSync();
    }

    // The starters for the sheet's headers: read ahead of its cells, and then as its tables name them.
    function suggest() {
      var schema = root.PrereasonerSuggestions.merge(state.headers, state.tables, state.active);
      if (schema) suggestions.update(schema);
    }

    // The sheet read: its tables, their fingerprint (the import record too, which holds the title lines over a sheet's
    // header), and the moment its cells were read, which is the data the next question uses and the time the header shows.
    async function readSheet() {
      var startedAt = Date.now();
      state.syncing = true;
      state.waited = !!state.waiting;
      renderSync();
      try {
        var cells = await host.read(), readMs = Date.now() - startedAt;
        if (state.loading) {
          state.loading.stage = 'preparing';
          render();
        }
        await new Promise(function (resolve) { root.setTimeout(resolve, 0); });   // the status repaints before busy work
        var read = await host.tables(cells);
        if (!read.tables.length) {
          throw new Error(read.leftOut.length ? leftOutText(read.leftOut) : 'This ' + host.file + ' needs a header row and at least one data row.');
        }
        var text = JSON.stringify(read.tables.map(function (table) { return [table.name, table.data, table.import]; }));
        var hash = await root.crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
        state.print = Array.prototype.map.call(new Uint8Array(hash), function (byte) {
          return byte.toString(16).padStart(2, '0');
        }).join('');
        state.tables = read.tables;
        state.leftOut = read.leftOut;
        state.active = read.active || '';
        // A read that waited for the person says nothing of how slow the sheet is: counted as reading, half a minute in a
        // cell had every later question answered on that one read (2026-12-24).
        state.readMs = state.waited ? 0 : readMs;
        state.syncedAt = startedAt + readMs;
        state.sheetError = '';
        if (isStored()) state.unsent = '';                 // the change its last upload failed on is undone
        console.info('[prereasoner] ' + host.noun + ' read ' + (readMs / 1000).toFixed(1) + ' s, prepared ' +
          ((Date.now() - state.syncedAt) / 1000).toFixed(1) + ' s, ' + read.tables.length + ' tab(s)');
      } catch (error) {
        state.sheetError = host.errorText(error);
        throw error;
      } finally {
        state.syncing = false;
        renderSync();
      }
      if (state.loading || !state.turns.length && !state.live) suggest();   // a new chat asks for its own
    }

    // Opening: the reading status at once, this sheet's saved chat as soon as it comes back, the starters as soon as the
    // headers are read, and the cells after them. A saved chat waited for the whole read, a minute and a half on a six-tab
    // workbook (2026-10-07); it now shows at once, the read going on as the header's "Syncing…". Try again under a sheet
    // that could not be read opens it once more.
    function open() {
      if (state.busy || state.loading) return;
      state.sheetError = '';
      state.loading = {stage: 'reading', startedAt: Date.now(), tabs: 0};
      render();
      if (!state.restored) {
        state.restoring = restore().catch(function () {}).then(function () {
          state.restoring = null;
          if (!state.restored) return;
          state.ready = true;                              // a new chat needs no cells
          render();
          setBusy(state.busy);
        });
      }
      host.headers().then(function (headers) {
        state.headers = headers;
        if (state.loading && headers && Array.isArray(headers.scope) && headers.scope.length) {
          state.loading.tabs = headers.scope.length;
          if (!state.turns.length && !state.live) render();
        }
        suggest();
      }).catch(function () {});
      state.loaded = readSheet().then(function () { return state.restoring; }).then(storeAhead).catch(function () {}).then(function () {
        state.loading = null;
        state.loaded = null;
        state.ready = true;
        render();
        setBusy(state.busy);                               // a question asked while reading is still being answered
      });
    }

    element('composer').addEventListener('submit', function (event) {
      event.preventDefault();
      ask();
    });
    questionEl.addEventListener('keydown', function (event) {
      if (!R.sendsQuestion(event)) return;
      event.preventDefault();
      ask();
    });
    threadEl.addEventListener('click', function (event) {
      var button = event.target.closest('button');
      if (!button) return;
      if (button.dataset.retry) retryTurn(state.turns[Number(button.dataset.retry)]);   // an answer mark's Retry, in place
      else if ('again' in button.dataset) tryAgain();
      else if ('reopen' in button.dataset) {
        open();
        questionEl.focus();
      }
    });
    newEl.addEventListener('click', async function () {
      if (state.busy) return;
      setBusy(true);
      state.notice = '';
      try {
        if (state.uploading) await state.uploading;       // it would put the old chat back
        await host.clear();
        forget();
        state.turns = [];
        state.history = [];
        state.revisions = [];
      } catch (error) {
        state.notice = host.errorText(error);
      }
      render();
      suggest();
      setBusy(false);
      questionEl.focus();
      storeAhead();                                        // the new chat has no copy of the sheet yet
    });
    syncEl.addEventListener('click', async function () {
      if (state.busy || state.syncing || state.uploading || state.loading) return;
      state.notice = '';
      try {
        state.reading = readSheet();
        await state.reading;
        storeAhead();                                      // a sheet the click finds changed is ready for the next question
      } catch (_) { state.notice = state.sheetError; }
      state.reading = null;
      render();
    });
    root.setInterval(function () { tick(); renderSync(); }, 1000);

    return {state: state, open: open, render: render, setBusy: setBusy, say: say, follow: follow, waiting: waiting};
  }

  root.PrereasonerSidePanel = {create: create, turnUrl: turnUrl, historyHtml: historyHtml};
})(window);
