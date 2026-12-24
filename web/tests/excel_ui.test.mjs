// What the add-ons' sources must and must not hold. How the Excel pane behaves is web/tests/browser/excel-pane.spec.js; how
// the Sheets sidebar does, web/tests/browser/sheets-sidebar.spec.js.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

const root = new URL('../public/office/excel/', import.meta.url);
const read = file => readFile(new URL(file, root), 'utf8');
const [html, pane, auth, bridge] = await Promise.all(['taskpane.html', 'taskpane.js', 'auth-dialog.js', 'auth-bridge.js'].map(read));

// The pane signs in to Microsoft accounts alone, in a window of its own.
assert.doesNotMatch(html, /<dialog|Continue with Google|signInGoogle/);
assert.doesNotMatch(pane, /GoogleAuthProvider|signInGoogle|authDialog/);
assert.doesNotMatch(auth, /GoogleAuthProvider|select_account/);
assert.doesNotMatch(bridge, /GoogleAuthProvider|google/);
assert.match(auth, /signInWithRedirect\(auth, provider\)/);
assert.match(auth, /getRedirectResult\(auth\)/);

// One look for an answer everywhere, and one panel for both add-ons.
const pages = await Promise.all(['../../reason.html', 'taskpane.html', '../sheets/sidebar.html'].map(read));
for (const page of pages) assert.match(page, /lib\/conversation\.css/);
for (const page of pages.slice(1)) assert.match(page, /lib\/side-panel\.css[\s\S]*lib\/side-panel\.js/);

// The owner's rule (CLAUDE.md, privacy experience): the add-on surfaces carry no privacy link, notice or
// text. The install consent screen and the listing link /privacy; an in-sidebar notice hurt onboarding.
const shown = text => text.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '').replace(/<!--[\s\S]*?-->/g, '');
for (const file of ['../sheets/sidebar.html', '../sheets/sidebar.js', '../sheets/boot.js', '../sheets/previous.html',
  '../sheets/previous.js', 'taskpane.html', 'taskpane.js', '../../lib/side-panel.js', '../../lib/sidebar-suggestions.js',
  '../../../../sheets-addon/Sidebar.html', '../../../../sheets-addon/Previous.html']) {
  assert.doesNotMatch(shown(await read(file)), /privacy/i, file + ' must carry no privacy link, notice or text');
}

// Upload once (2026-10-02): the cells go with the upload alone, and a question names the stored copy.
assert.doesNotMatch(pane, /api\('\/chat', \{[^}]*tables/);
console.log('Excel and Sheets add-on sources: passed');
