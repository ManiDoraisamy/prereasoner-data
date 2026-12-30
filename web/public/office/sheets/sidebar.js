// The Google Sheets sidebar: the panel the Excel task pane shares (lib/side-panel.js), over the sheet the add-on's script
// reads (sheets-addon/Code.js, through google.script.run). It opens at the end of this file.
(function () {
  var REASON_BASE = window.PrereasonerShell.reasonBase;
  var SYNC_URL = new URL('/api/conversation/sync', REASON_BASE).href;
  var R = window.PrereasonerTurnRenderer, P = window.PrereasonerSidePanel;
  var panel = P.create({
    client: 'google-sheets-addon', noun: 'sheet', file: 'spreadsheet', errorText: errorText,
    url: function (turn) { return P.turnUrl(REASON_BASE, turn); },
    suggest: function (schema) { return callServer('getPrereasonerSuggestions', schema); },
    headers: function () { return callServer('getWorkbookSchema', {scope: scope}); },
    read: readTabs, tables: importGrids, restore: restore, upload: uploadSheet, send: send,
    save: function (id, snapshot) { return callServer('savePrereasonerSheetConversation', {conversationId: id, state: snapshot}); },
    clear: function () { return callServer('clearPrereasonerSheetConversation'); }
  });
  // `scope`: the tabs the script reads, as its plan says. `signedIn`: the sign-in the script's context started, `uid` its
  // user; until that context has answered, nothing is known of the sheet either.
  var scope = 'auto', signedIn = null, uid = null;

  // The sidebar deploys before a script version is published, so the script may not have a function yet. A failed
  // start-up once sent every question to one it no longer had, and "runner[name] is not a function" was the whole
  // reply on five real workbooks (2026-11-01).
  // A call that reads or sends the sheet carries the upload limits (upload-limits.js, the one definition), which
  // the script reads from it: Apps Script loads no file of the page's (sheets-addon/Code.js limits_).
  var LIMITED = ['getSidebarContext', 'getWorkbookSchema', 'getWorkbookPlan', 'getWorkbookTab',
    'syncPrereasonerConversation', 'askPrereasoner', 'savePrereasonerSheetConversation'];

  // Google can lose a call: neither its answer nor an error ever comes back, and the function may never have run. One lost
  // read of the saved chat kept the sidebar at "Preparing your sheets…" and held every question asked meanwhile, until it
  // was closed (2026-12-30). A call that may be made twice, which reads or puts the same state, is made once more when it
  // has been silent this many ms, and the first to answer counts. A tab takes up to a minute or two to read.
  var SILENT_MS = 20000;
  var MADE_AGAIN_MS = {getSidebarContext: SILENT_MS, getWorkbookSchema: SILENT_MS, getWorkbookPlan: SILENT_MS,
    getWorkbookTab: 120000, restorePrereasonerSheetConversation: SILENT_MS, savePrereasonerSheetConversation: SILENT_MS,
    clearPrereasonerSheetConversation: SILENT_MS};
  function callServer(name, arg) {
    var again;
    return new Promise(function (resolve, reject) {
      if (LIMITED.indexOf(name) >= 0) arg = Object.assign({}, arg, {limits: window.UPLOAD_LIMITS});
      function call() {
        var runner = google.script.run.withSuccessHandler(resolve).withFailureHandler(reject);
        if (typeof runner[name] !== 'function') {
          reject(new Error('This copy of Prereasoner is out of date. Close and reopen the sidebar, and try again later if it still fails.'));
        } else if (arg === undefined) {
          runner[name]();
        } else {
          runner[name](arg);
        }
      }
      call();
      if (MADE_AGAIN_MS[name]) again = window.setTimeout(call, MADE_AGAIN_MS[name]);
    }).finally(function () { window.clearTimeout(again); });
  }

  // In a browser signed in to several Google accounts, Apps Script sends the sidebar's calls as the
  // browser's default account, not the account that opened the sheet. Google then refuses them with
  // one of these messages (all seen in the add-on's logs); none of them is about the sheet.
  var ACCOUNT_MISMATCH = /PERMISSION_DENIED|Authorization is required to perform that action|You do not have permission to access the requested document|No item with the given ID could be found/i;
  var ACCOUNT_MESSAGE = 'Google could not run Prereasoner for the account that opened this sheet. This happens when ' +
    'the browser is signed in to more than one Google account. Open the sheet in a window signed in only to the ' +
    'account that installed Prereasoner (an Incognito window works), then choose Extensions → Prereasoner → Ask a question.';

  function errorText(error) {
    return ACCOUNT_MISMATCH.test(String((error && error.message) || error || '')) ? ACCOUNT_MESSAGE : R.failureText(error);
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
      .then(function (user) { uid = user; });
  }

  // The tabs to read, and then their cells, several tabs at once, each in its own Apps Script execution: one execution
  // read a six-tab workbook in 1:50 (2026-10-30). A tab past the limits comes back as {name, leftOut: why}, and the plan
  // names the tabs one read cannot hold: neither takes the other tabs down. The first plan comes with the script's
  // context; where that never came, it is asked for again: a sheet that can now be read is read, and one that cannot
  // says why.
  var READ_AT_ONCE = 4;
  async function readTabs() {
    var plan = signedIn ? await callServer('getWorkbookPlan', {scope: scope}) : await callServer('getSidebarContext');
    if (!signedIn) {
      signedIn = signIn(plan.token);
      signedIn.catch(function () {});
    }
    var grids = [], next = 0, readers = [];
    async function reader() {
      while (next < plan.tabs.length) {
        var index = next++;
        grids[index] = await callServer('getWorkbookTab', {name: plan.tabs[index]});
      }
    }
    for (var i = 0; i < READ_AT_ONCE; i++) readers.push(reader());
    await Promise.all(readers);
    scope = plan.scope || (scope === 'auto' ? 'all' : scope);
    return {grids: grids.filter(function (grid) { return !grid.leftOut; }), availableTabs: plan.availableTabs,
      leftOut: grids.filter(function (grid) { return grid.leftOut; }).map(function (grid) {
        return {name: grid.name, reason: grid.leftOut};
      }).concat(plan.leftOut || [])};
  }

  // The sheet through the web upload importer: the same header, date, duration, merge, total and
  // formula-error rule as an upload of the same cells, each sheet sent with the import record the importer made
  // for it (its title lines and indents), as the Excel pane and a file upload send it.
  function importGrids(cells) {
    var result = cells.grids.length
      ? window.WORKBOOK_IMPORT.convert({grids: cells.grids, leaveOut: true}, window.XLSX, window.UPLOAD_LIMITS)
      : {ok: true, sheets: [], leftOut: []};
    if (!result.ok) throw new Error(result.error);
    var names = result.sheets.map(function (sheet) { return sheet.name; });
    return {leftOut: cells.leftOut.concat(result.leftOut), tables: result.sheets.map(function (sheet) {
      return {name: sheet.name, data: sheet.csv, import: sheet.import, source: {kind: 'google-sheets-addon',
        warnings: (sheet.import && sheet.import.warnings || []).map(function (warning) { return warning.slice(0, 4096); }),
        scope: {mode: scope, included: names, available: cells.availableTabs || names}}};
    })};
  }

  // The sheet's saved chat. One saved before version 2 (before the shared rail) kept its own step labels, which are shown
  // as the step sentences.
  async function restore() {
    var restored = await callServer('restorePrereasonerSheetConversation'), saved = restored.state;
    if (!saved || saved.client !== 'google-sheets-addon' || saved.version === 2 || !Array.isArray(saved.turns)) return restored;
    return Object.assign({}, restored, {state: Object.assign({}, saved, {version: 2, turns: saved.turns.map(function (turn) {
      return turn && {question: turn.question, reply: turn.reply, analysis: turn.analysis || null, asks: [],
        steps: (turn.reasoning || []).map(function (step, index) {
          return Object.assign({}, step, {index: index, description: step.label || ''});
        })};
    })})});
  }

  // Straight to the API with the sidebar's sign-in: through google.script.run and Apps Script, 9 MB took 45 s
  // on its way to an engine that stored it in 1.3 s (2026-10-30). A sidebar whose sign-in failed (a browser
  // that blocks the frame's storage) has no token, and the script uploads for it (Code.js fetchJson_ measures
  // that body). The body is measured as it is posted, in UTF-8 bytes as the service measures it, gzip-compressed
  // where the browser compresses (upload-limits.js syncBody: syncBytes expanded, requestBytes as sent), and
  // refused here, in words, before it is sent: a sheet's CSV can double once escaped (the eleventh outside
  // review, 2026-12-17: 16.0 MB of CSV holding backslashes went out as 32.0 MB, refused by the service after the upload).
  // Each sheet goes with its import record, as the script sends it: this path sent none until 2026-12-24, so the engine
  // never saw the title lines over a sheet's header, or its labels' indents.
  async function uploadSheet(conversationId, question, tables) {
    var token = null;
    if (signedIn && window.__prereasonerLive && window.__prereasonerLive.idToken) {
      token = await signedIn.then(window.__prereasonerLive.idToken).catch(function () { return null; });
    }
    if (!token) {
      return callServer('syncPrereasonerConversation',
        {conversationId: conversationId, question: question, tables: tables});
    }
    var posted = await window.syncBody(JSON.stringify({id: conversationId || '', question: question, tables: tables}), function (limit) {
      return new Error('The spreadsheet is larger than one upload holds (' + limit / 1048576 +
        ' MB); remove a tab or some of its rows.');
    });
    var response = await fetch(SYNC_URL, {method: 'POST',
      headers: Object.assign({'Content-Type': 'application/json', Authorization: 'Bearer ' + token}, posted.headers),
      body: posted.body});
    var body = await response.json().catch(function () { return {}; });
    if (!response.ok) throw new Error(body.error || 'Prereasoner could not sync this spreadsheet.');
    return {conversationId: body.conversation_id || conversationId, sourceHash: body.source_hash || ''};
  }

  // Fails once `ms` have passed, unless stopped.
  function tooLong(ms) {
    var timer, lost = new Promise(function (_, reject) {
      timer = window.setTimeout(function () {
        reject(new Error('The analysis is taking longer than expected. You can try again.'));
      }, ms);
    });
    return {lost: lost, stop: function () { window.clearTimeout(timer); }};
  }

  // A question, asked through the script and followed on its live trace. Each request is a trace of its own, with its own
  // listener: the chat service ends a refused request's trace with an error, and a request sent again under its id
  // finished from that trace (the 2026-12-15 review). A request can be cut while its turn runs on (Apps Script's own time
  // limit, a lost connection): a turn that began is then ended by its trace, with the answer or the reason. The sidebar
  // said such a question had failed, and its answer came and was kept without it (2026-12-24). A question is never sent
  // twice: one Google lost ends as a cut one does, SILENT_MS after its trace did, and a retry, which has no trace, when
  // it has been silent as long as both.
  async function send(request) {
    var trace, asked = request;
    if (!request.retry) {
      if (signedIn) await Promise.race([signedIn.catch(function () {}),
        new Promise(function (resolve) { window.setTimeout(resolve, 5000); })]);
      asked = Object.assign({turnId: R.newTurnKey()}, request);
      trace = followTurn(asked.turnId);
    } else {
      trace = tooLong(R.TRACE_QUIET_MS + SILENT_MS);
    }
    try {
      return window.RESULT_WIRE.decode(await Promise.race([callServer('askPrereasoner', asked), trace.lost]));
    } catch (error) {
      if (trace.began) await trace.ended;
      if (trace.done && trace.reply) return {reply: trace.reply, conversationId: trace.conversationId};
      throw trace.error ? new Error(trace.error) : error;
    } finally {
      trace.stop();
    }
  }

  // The turn as it runs: the calls the assistant makes, each call's steps as they finish, and the reply as it is
  // written (lib/firebase-init.js subscribeTurn/subscribeRun). `ended`: the turn is done or failed (`error`: why), or
  // nothing was heard of it for R.TRACE_QUIET_MS. `lost`: fails SILENT_MS later, when its request has not answered.
  function followTurn(id) {
    var calls = [], subscriptions = [], end, quiet, limit;
    var trace = {began: false, done: false, reply: '', error: '', conversationId: '', ended: new Promise(function (resolve) { end = resolve; }),
      stop: function () {
        window.clearTimeout(quiet);
        if (limit) limit.stop();
        subscriptions.forEach(function (stop) { try { stop(); } catch (_) {} });
      }};
    trace.lost = trace.ended.then(function () {
      limit = tooLong(SILENT_MS);
      return limit.lost;
    });
    if (!uid || !window.subscribeTurn || !window.subscribeRun) return trace;
    function heard() {
      window.clearTimeout(quiet);
      quiet = window.setTimeout(end, R.TRACE_QUIET_MS);
    }
    function draw() {
      heard();
      panel.follow(calls, trace.reply);
    }
    subscriptions.push(window.subscribeTurn(uid, id, {
      onStatus: function (status) {
        heard();
        trace.began = true;
        trace.done = status === 'done';
        if (trace.done || status === 'error') end();
      },
      onError: function (reason) { trace.error = String(reason || ''); },
      onCall: function (_, called) {
        if (!called || !called.jobId || calls.some(function (call) { return call.jobId === called.jobId; })) return;
        var call = {jobId: called.jobId, question: String(called.question || ''), views: []}, seen = {};
        calls.push(call);
        draw();
        subscriptions.push(window.subscribeRun(uid, call.jobId, {
          onStatus: function (status) { call.status = status; },
          onView: function (key, view) {
            if (!view || seen[key]) return;
            seen[key] = view;
            call.views = Object.keys(seen).sort(function (a, b) { return Number(a) - Number(b); })
              .map(function (index) { return seen[index]; });
            draw();
          },
          onExecution: function (execution) { call.execution = execution; draw(); },
          onAnalysis: function (analysis) { call.analysis = analysis; draw(); },
          onCheck: function (check) { call.check = check; draw(); },
          onTransportError: panel.say
        }));
      },
      onReply: function (text) { trace.reply = String(text || ''); draw(); },
      onConversation: function (id) { if (id) trace.conversationId = String(id); }
    }));
    heard();                                              // a turn that never begins ends too
    return trace;
  }

  panel.setBusy(false);                                   // the send button, as the Enter key, from the first moment
  panel.open();
  // The question box has the keys from the moment the sidebar opens. It took them when the reading ended, minutes
  // later on a large sheet, from whatever cell was being typed in by then (2026-12-24).
  document.getElementById('question').focus();
})();
