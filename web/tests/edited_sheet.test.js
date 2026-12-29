// An input sheet edited on the page, written back as {data, import} (lib/workbook.js inputOf, editedSheet): the text and the
// record of the file it came from are read together by the engine (engine/request_validation.py validate_import_metadata,
// engine/tables.py table_grid), which refused every question once a row had been added or deleted, and lost the blank
// lines that set a sheet's blocks apart at the first cell typed (2026-12-24). Runs the page's own functions in a VM.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const lib = path.join(__dirname, '..', 'public', 'lib');
const between = (file, start, end) => {
  const text = fs.readFileSync(path.join(lib, file), 'utf8'), from = text.indexOf(start), to = text.indexOf(end, from);
  assert(from >= 0 && to > from, `the source between ${start} and ${end}`);
  return text.slice(from, to);
};
const page = vm.createContext({});
vm.runInContext(between('shared.js', 'function parseCSV(', '// A file dropped on a page') + between('workbook.js', 'function inputOf(', 'function editOwner()'), page);
let checks = 0;
const plain = value => JSON.parse(JSON.stringify(value));
const same = (got, want, what) => { checks++; assert.deepStrictEqual(plain(got), plain(want), what); };

// "North" on row 4 of the file over two indented lines, a blank line, "South" on row 8 over one: as the importer writes it.
const record = {sourceSheet: 'Report', sourceRange: 'A3:B9', headerRow: 3, dataRows: 5,
  columnBindings: [{name: 'item', column: 'A'}, {name: 'amount', column: 'B'}],
  sourceRows: {encoding: 'ranges', count: 5, ranges: [[0, 4, 3], [3, 8, 2]]},
  titles: [[1, [['A', 'Sales in $000']]]], indentLevels: [[1, 1, 2], [5, 1, 1]],
  besideNumbers: [['B', '$', '', [[1, 1], [5, 1]]], ['B', '', ' kr', [[2, 1]]]]};
const sheet = {name: 'Report', data: 'item,amount\nNorth,\nLamps,120\nTables,60\n,\nSouth,\nLamps,30', import: record};
const {sourceRows, sourceRange, ...unplaced} = record;
const map = (ranges, count) => ({encoding: 'ranges', count, ranges});
const edited = (change, of = sheet) => { const s = page.inputOf(plain(of)); change(s); return page.editedSheet(s); };
const remove = (s, r) => { s.rows.splice(r, 1); s.lines.splice(r, 1); };

same(edited(() => {}), {data: sheet.data, import: record}, 'as it came');
same(edited(s => { s.rows[4][1] = '35'; }), {data: sheet.data.replace('Lamps,30', 'Lamps,35'), import: record}, 'one cell');
same(edited(s => remove(s, 0)), {data: 'item,amount\nLamps,120\nTables,60\n,\nSouth,\nLamps,30',
  import: {...record, dataRows: 4, sourceRows: map([[0, 5, 2], [2, 8, 2]], 4), indentLevels: [[0, 1, 2], [4, 1, 1]],
    besideNumbers: [['B', '$', '', [[0, 1], [4, 1]]], ['B', '', ' kr', [[1, 1]]]]}}, 'the first row deleted');
same(edited(s => { remove(s, 4); remove(s, 3); }), {data: 'item,amount\nNorth,\nLamps,120\nTables,60',
  import: {...record, dataRows: 3, sourceRows: map([[0, 4, 3]], 3), indentLevels: [[1, 1, 2]],
    besideNumbers: [['B', '$', '', [[1, 1]]], ['B', '', ' kr', [[2, 1]]]]}}, 'a block deleted: no line is left of it');
same(edited(s => { s.rows[1] = ['', ' ']; }), {data: 'item,amount\nNorth,\n,\nTables,60\n,\nSouth,\nLamps,30',
  import: {...record, dataRows: 4, sourceRows: map([[0, 4, 1], [1, 6, 1], [2, 8, 2]], 4), indentLevels: [[2, 1, 1], [5, 1, 1]],
    besideNumbers: [['B', '$', '', [[5, 1]]], ['B', '', ' kr', [[2, 1]]]]}}, 'a row cleared is a blank line');
same(edited(s => { s.rows.push(['Chairs', '45']); }), {data: sheet.data + '\nChairs,45', import: {...unplaced, dataRows: 6}}, 'a row typed under it');
same(edited(s => { remove(s, 1); s.rows.push(['', ''], ['Chairs', '45'], ['', '']); }), {data: 'item,amount\nNorth,\nTables,60\n,\nSouth,\nLamps,30\n,\nChairs,45',
  import: {...unplaced, dataRows: 5, indentLevels: [[1, 1, 1], [4, 1, 1]],
    besideNumbers: [['B', '$', '', [[4, 1]]], ['B', '', ' kr', [[1, 1]]]]}}, 'one deleted and one typed, a line left empty between');
same(edited(s => { s.cols.push('column 3'); s.rows.forEach(row => row.push('x')); }).import, unplaced, 'a column typed beside it');
same(edited(s => { s.rows.push(['Chairs', '45']); remove(s, 5); }), {data: sheet.data, import: record}, 'a row typed and deleted again');
same(edited(s => remove(s, 2)).import.besideNumbers, [['B', '$', '', [[1, 1], [4, 1]]]], 'a text no number is shown with any more goes');
same(edited(s => remove(s, 1), {name: 'Rents', data: 'unit,monthly\nA1,85\nA2,155\nB1,210', import: {...unplaced, dataRows: 3, titles: [], indentLevels: undefined, besideNumbers: [['B', '$', '', [[0, 3]]]]}}).import.besideNumbers,
  [['B', '$', '', [[0, 2]]]], 'the lines on both sides of one deleted are a run');
// Written back once more, from the sheet the page now holds, it is the same.
for (const change of [s => remove(s, 2), s => s.rows.push(['Chairs', '45'])]) {
  const once = edited(change);
  same(edited(() => {}, {name: 'Report', ...once}), once, 'and again');
}
same(edited(s => { s.rows[0][1] = 'a, "b"'; }, {name: 't', data: 'k,v\n"two\nlines",1\n\nx,2'}), {data: 'k,v\n"two\nlines","a, ""b"""\n,\nx,2'}, 'a sheet of no record');
same(page.parseCSV('\nk,v\n\n"two\n\nlines",1\n\n\nx,2\n'), {cols: ['k', 'v'], rows: [['two\n\nlines', '1'], ['x', '2']], lines: [1, 4]}, 'the line of each row');
console.log(`edited sheet: ${checks} checks passed`);
