// A tab holding an older copy of a conversation's sheets sent it whole over the newer copy another tab had synced, and
// the other tab's cells went back without a word (the e97ce2b5 gate, 2026-12-18). The page now merges the person's
// edited cells into the stored sheets (workbook-conversations.js mergeSheet): runs the page's own function in a VM.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const pub = path.join(__dirname, '..', 'public');
const between = (text, start, end) => {
  const from = text.indexOf(start), to = text.indexOf(end, from);
  assert(from >= 0 && to > from, `the source between ${start} and ${end}`);
  return text.slice(from, to);
};
const conversations = fs.readFileSync(path.join(pub, 'lib', 'workbook-conversations.js'), 'utf8');
const shared = fs.readFileSync(path.join(pub, 'lib', 'shared.js'), 'utf8');
const context = vm.createContext({});
vm.runInContext([
  between(shared, 'function parseCSV', '// The SQL table name'),
  between(conversations, 'function mergeSheet', '\n}\n') + '\n}',
].join('\n'), context);
const merge = (base, mine, theirs) => {
  const read = text => vm.runInContext('parseCSV(' + JSON.stringify(text) + ')', context);
  context.args = [read(base), read(mine), read(theirs)];
  return JSON.parse(JSON.stringify(vm.runInContext('mergeSheet(...args)', context)));
};

const base = 'id,amount\nA-101,120.50\nA-102,80.25\nA-103,45.00\n';

// the gate's case: tab A changed A-102, tab B (the older copy) changed A-105's row here A-103: both kept
let merged = merge(base, base.replace('45.00', '199.50'), base.replace('80.25', '180.25'));
assert.deepStrictEqual(merged.rows, [['A-101', '120.50'], ['A-102', '180.25'], ['A-103', '199.50']]);
assert.deepStrictEqual(merged.changed, [{ r: 1, c: 1, from: '80.25', to: '180.25' }]);
assert.deepStrictEqual(merged.both, []);
assert.strictEqual(merged.added, 0);

// the same cell changed on both sides: the person's value kept, and named beside the other copy's
merged = merge(base, base.replace('80.25', '99.00'), base.replace('80.25', '180.25'));
assert.deepStrictEqual(merged.rows[1], ['A-102', '99.00']);
assert.deepStrictEqual(merged.both, [{ r: 1, c: 1, theirs: '180.25', mine: '99.00' }]);
assert.deepStrictEqual(merged.changed, []);

// the same value typed on both sides is no conflict
merged = merge(base, base.replace('80.25', '180.25'), base.replace('80.25', '180.25'));
assert.deepStrictEqual(merged.both, []);
assert.deepStrictEqual(merged.changed, []);

// rows each side added: the other copy's first, the person's after them
merged = merge(base, base + 'A-104,10\n', base + 'A-105,20\n');
assert.deepStrictEqual(merged.rows.slice(3), [['A-105', '20'], ['A-104', '10']]);
assert.strictEqual(merged.added, 1);

// a cell the person filled beyond a short row of the stored copy
merged = merge('id,amount,note\n1,2,\n', 'id,amount,note\n1,2,late\n', 'id,amount,note\n1,3\n');
assert.deepStrictEqual(merged.rows, [['1', '3', 'late']]);

// no cell is the same cell in all three: other columns on either side, or rows removed on either side
assert.strictEqual(merge(base, base, base.replace('id,amount', 'id,total')), null);
assert.strictEqual(merge(base, base.replace('id,amount', 'id,amount,note'), base), null);
assert.strictEqual(merge(base, 'id,amount\nA-101,120.50\n', base), null);
assert.strictEqual(merge(base, base, 'id,amount\nA-101,120.50\n'), null);

// The two receipts have the same amount. A sort can move an ID
// without changing the amount in that position. Never edit by position then.
const twins = 'id,amount\nx,5\ny,5\n';
assert.strictEqual(merge(twins, twins.replace('x,5','x,11'), 'id,amount\ny,5\nx,5\n'), null);
assert.strictEqual(merge(twins, twins.replace('x,5','x,11'), 'id,amount\nz,5\nx,5\ny,5\n'), null);
assert.strictEqual(merge(twins, twins.replace('x,5','x,11'), 'id,amount\nx,5\nx,7\n'), null);

console.log('sheet merge: passed');
