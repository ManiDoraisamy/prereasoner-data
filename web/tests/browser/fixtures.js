// The `test` every spec that loads pages from the fixture server (server.js) imports. Each test's
// browser context carries its own state cookie, and the server keeps the request count, the deleted
// conversation and the stored analysis revisions per cookie. Every test therefore starts from a
// fresh state, whatever ran before it and however many workers share the one server (for example
// with --repeat-each). A cookie stays on the server's origin; an extra header would also reach the
// cross-origin requests the pages make and trigger CORS preflights there.
const {test: base, expect} = require('@playwright/test');
const {randomUUID} = require('node:crypto');
const zlib = require('node:zlib');
const {STATE_COOKIE} = require('./server.js');

const test = base.extend({
  context: async ({context, baseURL}, use) => {
    await context.addCookies([{name: STATE_COOKIE, value: randomUUID(), url: baseURL}]);
    // The pages' fonts are Google's: a run stood still for its slow answer (2026-12-24), so no test waits for it.
    await context.route('https://fonts.googleapis.com/**', route => route.fulfill({contentType: 'text/css', body: ''}));
    await use(context);
  },
});

// A sheets upload's JSON body as the engine reads it: the page sends POST /api/conversation/sync gzip-compressed where the
// browser compresses (upload-limits.js syncBody), which Playwright's postDataJSON cannot parse.
function uploadedJSON(request) {
  const raw = request.postDataBuffer() || Buffer.alloc(0);
  const gzip = String(request.headers()['content-encoding'] || '').toLowerCase() === 'gzip';
  return JSON.parse((gzip ? zlib.gunzipSync(raw) : raw).toString('utf8') || '{}');
}

module.exports = {test, expect, uploadedJSON};
