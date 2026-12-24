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
  between(shared, 'function parseCSV', '// A file dropped on a page'),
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
merged = merge('id,amount,note\n1,2,\n', 'id,amount,note\n1,2,late\n', 'id,amount,note\n1,2\n');
assert.deepStrictEqual(merged.rows, [['1', '2', 'late']]);

// no cell is the same cell in all three: other columns on either side, or rows removed on either side
assert.deepStrictEqual(merge(base, base, base.replace('id,amount', 'id,total')), { held: 'columns' });
assert.deepStrictEqual(merge(base, base.replace('id,amount', 'id,amount,note'), base), { held: 'columns' });
assert.deepStrictEqual(merge(base, 'id,amount\nA-101,120.50\n', base), { held: 'rows' });
assert.deepStrictEqual(merge(base, base, 'id,amount\nA-101,120.50\n'), { held: 'rows' });

// Rows the other copy moved (the Accuracy review's cases, 2026-12-18): row r there is another record, and the person's
// cell went on it, sent at once. A row the person edited is the same record there only where the sheet proves it.
const csv = rows => rows.map(r => r.join(',')).join('\n') + '\n';
const H = ['order', 'city', 'amount'];
const orders = [H, ['A-101', 'Lyon', '120'], ['A-102', 'Paris', '80'], ['A-103', 'Nice', '55'], ['A-104', 'Lille', '210']];
const mineAmount = orders.map(r => r.slice()); mineAmount[2][2] = '95';        // the person changes A-102's amount to 95
const S = ['order', 'city', 'status'];
const open = [S, ['A-101', 'Lyon', 'open'], ['A-102', 'Paris', 'open'], ['A-103', 'Nice', 'open'], ['A-104', 'Lille', 'open']];
const closed = open.map(r => r.slice()); closed[2][2] = 'closed';               // the person closes A-102
const moves = {
  'a row inserted at the top there': rows => [rows[0], ['A-100', 'Brest', rows[1][2]]].concat(rows.slice(1)),
  'the rows sorted there': rows => [rows[0], rows[4], rows[1], rows[3], rows[2]],
  'a row deleted and one added there': rows => [rows[0]].concat(rows.slice(2), [['A-105', 'Metz', rows[1][2]]]),
};
for (const [what, move] of Object.entries(moves)) {
  assert.deepStrictEqual(merge(csv(orders), csv(mineAmount), csv(move(orders))), { held: 'rows' }, '1-3: ' + what);
  assert.deepStrictEqual(merge(csv(open), csv(closed), csv(move(open))), { held: 'rows' }, '5-7: ' + what);
}
// 4, the control: another cell changed in place there merges at once, and is named
const inplace = orders.map(r => r.slice()); inplace[4][2] = '110';
merged = merge(csv(orders), csv(mineAmount), csv(inplace));
assert.deepStrictEqual(merged.rows, [['A-101', 'Lyon', '120'], ['A-102', 'Paris', '95'], ['A-103', 'Nice', '55'], ['A-104', 'Lille', '110']]);
assert.deepStrictEqual(merged.changed, [{ r: 3, c: 2, from: '210', to: '110' }]);
assert.deepStrictEqual(merged.both, []);
// another cell of the edited row changed there proves nothing, with or without a column naming each row once: it holds
const statuses = [S, ['A-101', 'Lyon', 'open'], ['A-101', 'Paris', 'open'], ['A-103', 'Nice', 'open']];
const statusesMine = statuses.map(r => r.slice()); statusesMine[2][2] = 'closed';
const statusesTheirs = statuses.map(r => r.slice()); statusesTheirs[2][1] = 'Rouen';
assert.deepStrictEqual(merge(csv(statuses), csv(statusesMine), csv(statusesTheirs)), { held: 'rows' });
const keyedTheirs = open.map(r => r.slice()); keyedTheirs[2][1] = 'Rouen';
assert.deepStrictEqual(merge(csv(open), csv(closed), csv(keyedTheirs)), { held: 'rows' });
// a numbering column in place there, the rows beside it sorted (the Accuracy review, 2026-12-20, cases 8 and 9): line 2
// there is another city, and the person's cell went on it, sent at once; it holds
const numbered = [['No', 'city', 'status'], ['1', 'Lyon', 'open'], ['2', 'Paris', 'open'], ['3', 'Nice', 'open'], ['4', 'Lille', 'open']];
const numberedMine = numbered.map(r => r.slice()); numberedMine[2][2] = 'closed';
const byCity = [numbered[0], ['1', 'Lille', 'open'], ['2', 'Lyon', 'open'], ['3', 'Nice', 'open'], ['4', 'Paris', 'open']];
assert.deepStrictEqual(merge(csv(numbered), csv(numberedMine), csv(byCity)), { held: 'rows' });
const amounts = [['No', 'city', 'amount'], ['1', 'Lyon', '120'], ['2', 'Paris', '80'], ['3', 'Nice', '80'], ['4', 'Lille', '210']];
const amountsMine = amounts.map(r => r.slice()); amountsMine[2][2] = '95';
const sortedThere = [amounts[0], ['1', 'Lille', '210'], ['2', 'Nice', '80'], ['3', 'Lyon', '120'], ['4', 'Paris', '80']];
assert.deepStrictEqual(merge(csv(amounts), csv(amountsMine), csv(sortedThere)), { held: 'rows' });
// and with the numbering in place and nothing moved there, another row's change still merges at once
const otherRow = numbered.map(r => r.slice()); otherRow[4][2] = 'late';
merged = merge(csv(numbered), csv(numberedMine), csv(otherRow));
assert.deepStrictEqual(merged.rows, [['1', 'Lyon', 'open'], ['2', 'Paris', 'closed'], ['3', 'Nice', 'open'], ['4', 'Lille', 'late']]);
// a one-column sheet, or a row whose other cells are all empty, proves nothing
assert.deepStrictEqual(merge('n\n1\n1\n', 'n\n2\n1\n', 'n\n1\n1\n3\n'), { held: 'rows' });
assert.deepStrictEqual(merge('a,b\n,1\n,1\n', 'a,b\n,2\n,1\n', 'a,b\n,1\n,1\n'), { held: 'rows' });

console.log('sheet merge: passed');
