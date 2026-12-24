// The "Previous conversations" window: the chats the add-on's script read as it opened (sheets-addon/Code.js
// listPreviousConversations), each a link to its page.
(function () {
  var shell = window.PrereasonerShell, data = shell.initialData || {error: 'Your conversations could not be loaded.'};
  document.getElementById('list').innerHTML = data.error
    ? window.PrereasonerTurnRenderer.renderFailure(data.error)
    : window.PrereasonerSidePanel.historyHtml(data.conversations, function (id) { return shell.reasonBase + encodeURIComponent(id); });
})();
