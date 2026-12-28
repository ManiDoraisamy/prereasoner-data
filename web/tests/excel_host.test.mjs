import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import * as host from '../public/office/excel/host.js';
import {importWorkbook, onCellEdit, readActiveSheet, readWorkbook, readWorkbookSchema} from '../public/office/excel/host.js';

// The task pane posts its cell grids to lib/xlsx-worker.js, the upload importer. The same worker
// runs here (tests/workbook_fixture.js), so these checks exercise the production rule.
const {normalizeGrids} = createRequire(import.meta.url)('../../tests/workbook_fixture.js');

const types = {string: 'string', integer: 'integer', double: 'double', boolean: 'boolean', error: 'error'};
globalThis.Excel = {
  SheetVisibility: {visible: 'Visible', hidden: 'Hidden'},
  RangeValueType: {string: types.string, integer: types.integer, double: types.double,
    boolean: types.boolean, error: types.error}
};
globalThis.Office = {
  onReady: async () => {},
  context: {document: {url: 'https://excel.cloud.microsoft/workbook/one'}}
};

function sheet(name, visibility, grid, options = {}) {
  const rowCount = options.rowCount ?? grid.length;
  const columnCount = options.columnCount ?? Math.max(0, ...grid.map(row => row.length));
  const rowIndex = options.rowIndex ?? 0;
  const columnIndex = options.columnIndex ?? 0;
  return {
    name, visibility, id: name,
    getUsedRange(valuesOnly) {
      assert.equal(valuesOnly, true);
      return {
        rowCount, columnCount, rowIndex, columnIndex,
        address: `${name}!A1`, load() {},
        getMergedAreasOrNullObject() {
          const merges = options.merges || [];
          return {
            isNullObject: merges.length === 0,
            areas: {items: merges.map(([r, c, rows, columns]) => ({
              rowIndex: rowIndex + r, columnIndex: columnIndex + c, rowCount: rows, columnCount: columns
            }))},
            load() {}
          };
        }
      };
    },
    getRangeByIndexes(firstRow, firstColumn, count, requestedColumns) {
      const values = grid.slice(firstRow - rowIndex, firstRow - rowIndex + count)
        .map(row => row.slice(firstColumn - columnIndex, firstColumn - columnIndex + requestedColumns));
      const cell = value => value?.type === 'error' ? value.value : value?.value ?? value;
      const valueTypes = values.map(row => row.map(value => typeof cell(value) === 'boolean' ? types.boolean :
        typeof cell(value) === 'number' ? (Number.isInteger(cell(value)) ? types.integer : types.double) :
        value?.type === 'error' ? types.error : types.string));
      const numberFormat = values.map(row => row.map(value => value?.format || 'General'));
      const indents = options.indents || [];
      const getCellProperties = loadOptions => {
        assert.deepEqual(loadOptions, {format: {indentLevel: true, horizontalAlignment: true}});
        return {value: values.map((row, r) => row.map((_, c) => {
          const held = indents.find(([ir, ic]) => ir === firstRow - rowIndex + r && ic === firstColumn - columnIndex + c);
          return {format: {indentLevel: held ? held[2] : 0, horizontalAlignment: held?.[3] || 'General'}};
        }))};
      };
      return {values: values.map(row => row.map(cell)), valueTypes, numberFormat, load() {}, getCellProperties};
    }
  };
}

// Excel holding `sheets`, as a host of ExcelApi `api` ('1.2', which the manifest asks for, '1.9', '1.13'), the tab `active`
// in view: the pane's own read of it, through the importer its worker runs.
async function runWorkbook(sheets, {date1904 = false, api = '1.9', active = sheets[0].name} = {}) {
  const at = version => Number(version.split('.')[1]);
  globalThis.Office.context.requirements = {isSetSupported: (set, version) => set === 'ExcelApi' && at(version) <= at(api)};
  globalThis.Excel.run = callback => callback({
    workbook: {
      worksheets: {items: sheets, load() {}, getActiveWorksheet() { return {name: active, load() {}}; }},
      ...(at(api) >= 9 ? {use1904DateSystem: date1904, load() {}} : {})   // an older host has no such property to load
    },
    sync: async () => {}
  });
  return importWorkbook(await readWorkbook(), async grids => {
    const read = normalizeGrids(grids, {leaveOut: true});
    return JSON.parse(JSON.stringify({sheets: read, leftOut: read.leftOut}));   // from the worker's realm, as a message is
  });
}

const visible = sheet('Orders', 'Visible', [
  ['id', 'customer', 'company', 'date', 'paid'],
  [101, 'A, Inc', 'TRUE', {value: 45292, format: 'yyyy-mm-dd'}, true],
  [102, 'B "Ltd"', 'FALSE', {value: 45293, format: 'yyyy-mm-dd'}, false]
], {rowIndex: 4, columnIndex: 2});
const hidden = sheet('Hidden', 'Hidden', [['secret'], ['not included']]);
const empty = sheet('Blank', 'Visible', [[''], ['']]);
const result = await runWorkbook([visible, hidden, empty]);
assert.equal(result.active, 'Orders');
assert.deepEqual(result.leftOut, [], 'a hidden tab and one without values are not tabs left out');
assert.equal(result.tables.length, 1);
assert.equal(result.tables[0].name, 'Orders');
assert.equal(result.tables[0].source.kind, 'excel');
assert.equal(result.tables[0].import.headerRow, 1);
assert.equal(result.tables[0].data,
  'id,customer,company,date,paid\n101,"A, Inc",TRUE,2024-01-01,TRUE\n102,"B ""Ltd""",FALSE,2024-01-02,FALSE');

// Dates follow the upload importer in both date systems.
const dateEpoch = await runWorkbook([sheet('Dates', 'Visible', [
  ['date'], [{value: 45292, format: 'yyyy-mm-dd'}]
])]);
assert.equal(dateEpoch.tables[0].data, 'date\n2024-01-01');
const date1904Epoch = await runWorkbook([sheet('Dates', 'Visible', [
  ['date'], [{value: 0, format: 'yyyy-mm-dd'}]
])], {date1904: true});
assert.equal(date1904Epoch.tables[0].data, 'date\n1904-01-01');

const elapsedDuration = await runWorkbook([sheet('Durations', 'Visible', [
  ['elapsed'], [{value: 1.1458333333, format: '[h]:mm'}]
])]);
// 27 hours 30 minutes as the sheet shows them: neither the day count Excel stores, 1.1458, which nothing said was a time
// (until 2026-12-25), nor an 1899 calendar timestamp.
assert.equal(elapsedDuration.tables[0].data, 'elapsed\n27:30',
  'elapsed hours are the time the sheet shows, no day count and no 1899 calendar timestamp');

// Only real date/time codes make a date: colours, currencies, conditions, padding and escapes are
// not codes, so these amounts stay numbers.
const formats = await runWorkbook([sheet('Formats', 'Visible', [
  ['red', 'accounting', 'currency', 'condition', 'escaped', 'minutes', 'localeDate'],
  [{value: 1234.5, format: '#,##0.00;[Red]-#,##0.00'},
   {value: 1234.5, format: '_(* #,##0.00_);_(* \\(#,##0.00\\);_(* "-"??_);_(@_)'},
   {value: 1234.5, format: '[$USD] #,##0.00'},
   {value: 150, format: '[Blue][>=100]0;[Magenta]0'},
   {value: 12, format: '0 \\d\\a\\y\\s'},
   {value: 0.0017361111, format: '[mm]:ss'},
   {value: 45292, format: '[$-409]m/d/yyyy'}]
])]);
assert.equal(formats.tables[0].data,
  'red,accounting,currency,condition,escaped,minutes,localeDate\n' +
  '1234.5,1234.5,1234.5,150,12,0:02:30,2024-01-01');

// The same forgiving importer preserves malformed headers and errors across hosts.
const shifted = await runWorkbook([sheet('sales', 'Visible', [
  ['order ID', 'customer', 'city', 'tier', 'ordered', 'currency', 'amount'],
  [1, 101, 'Sherlock Holmes', 'London', 'Gold', 'Magnifying Glass', 'GBP', 118],
  [2, 102, 'Sherlock Holmes', 'London', 'Gold', 'Calabash Pipe', 'GBP', 95]
])]);
assert.match(shifted.tables[0].data, /^Column A,Column B,Column C,Column D,Column E,Column F,Column G,Column H/);
const dupes = await runWorkbook([sheet('Dupes', 'Visible', [['id', 'customer', 'customer'], [1, 'A', 'B']])]);
assert.match(dupes.tables[0].data, /customer \[column B\],customer \[column C\]/);
const errors = await runWorkbook([sheet('Errors', 'Visible', [['id', 'ratio'], [1, {type: 'error', value: '#DIV/0!'}]])]);
assert.match(errors.tables[0].data, /#DIV\/0!/);

// Hosts with ExcelApi 1.13 send merged areas: a merged group header prefixes its columns, and a name written over
// two lines ("Order" over "ID") is read whole, as lib/workbook-import.js reads every line of a header (2026-11-30).
const grouped = await runWorkbook([sheet('Grouped', 'Visible', [
  ['Order', 'Amounts', ''], ['ID', 'Net', 'Tax'], [1, 10, 2]
], {merges: [[0, 1, 1, 2]]})], {api: '1.13'});
assert.match(grouped.tables[0].data, /^"?Order ID"?,Amounts Net,Amounts Tax\n1,10,2$/);

// Hosts with ExcelApi 1.9 send each label cell's indent: "Mountain" indented under "West" is read as standing under
// it, as an uploaded .xlsx's cell indent is (lib/workbook-import.js); an indent from the right sets nothing, and a
// host without 1.9 sends none.
const areas = [['Area', 'Homes'], ['West', 27.7], ['Mountain', 9.2], ['Mountain North', 4.6], ['Pacific', 18.5], ['South', 46.8]];
const areaIndents = [[2, 0, 1], [3, 0, 2], [4, 0, 1], [1, 1, 2, 'Right']];
const indentedAreas = await runWorkbook([sheet('Areas', 'Visible', areas, {indents: areaIndents})]);
assert.deepEqual(indentedAreas.tables[0].import.indentLevels, [[1, 1, 1], [2, 2, 1], [3, 1, 1]]);
const olderHost = await runWorkbook([sheet('Areas', 'Visible', areas, {indents: areaIndents})], {api: '1.2'});
assert.equal(olderHost.tables[0].import.indentLevels, undefined);
assert.equal(olderHost.tables[0].data, indentedAreas.tables[0].data);

// The upload's worksheet limits hold per tab before any cell is read: two 6,000-row tabs are read, as their
// uploaded .xlsx would be; a tab past 1,000 columns is left out by name and the others are read. A tab's rows have no
// limit of their own (2026-12-16): a 60,000-row tab is read whole, and the workbook's cells leave out what the rows did.
const rows = count => [['id', 'amount']].concat(Array.from({length: count}, (_, i) => [i + 1, 1]));
const pair = await runWorkbook([sheet('A', 'Visible', rows(6000)), sheet('B', 'Visible', rows(6000))]);
assert.deepEqual(pair.tables.map(table => table.import.dataRows), [6000, 6000]);
const long = await runWorkbook([sheet('Long', 'Visible', rows(60000))]);
assert.equal(long.tables[0].import.dataRows, 60000);
// Every size here is measured against the cells' one definition (lib/upload-limits.js), so the limit moves there alone.
const CELLS = globalThis.UPLOAD_LIMITS.cells;
assert.equal(CELLS % 4, 0);
const past = `it has more than ${CELLS.toLocaleString('en-US')} cells`, small = sheet('Small', 'Visible', [['id', 'amount'], [1, 10]]);
const read = async (...sheets) => {
  const {tables, leftOut} = await runWorkbook(sheets);
  return [tables.map(table => table.name), leftOut];
};
assert.deepEqual(await read(sheet('Longer', 'Visible', [], {rowCount: CELLS / 2 + 2, columnCount: 2}), small),
  [['Small'], [{name: 'Longer', reason: past}]]);
// One definition of a cell (the eighth outside review, 2026-12-16): the header line is not counted, as the engine and the
// importer count a tab's cells, so rows of four under it fill the cells exactly (250,000 of them while the cells are
// 1,000,000) and one row more is past them.
assert.deepEqual((await read(sheet('Exact', 'Visible', [], {rowCount: CELLS / 4 + 1, columnCount: 4})))[1], []);
assert.deepEqual((await read(sheet('Past', 'Visible', [], {rowCount: CELLS / 4 + 2, columnCount: 4})))[1], [{name: 'Past', reason: past}]);
assert.deepEqual(await read(sheet('Wider', 'Visible', [], {rowCount: 2, columnCount: 1001}), small),
  [['Small'], [{name: 'Wider', reason: 'it has more than 1,000 columns'}]]);
const tooManyCells = [['id', ...Array.from({length: 255}, (_, i) => `c${i}`)]]
  .concat(Array.from({length: Math.ceil(CELLS * 1.024 / 256)}, (_, i) => [i + 1, ...Array(255).fill(1)]));
assert.deepEqual(await read(sheet('Wide', 'Visible', tooManyCells)), [[], [{name: 'Wide', reason: past}]]);
assert.deepEqual(await read(sheet('No data', 'Visible', [['header']])), [[], []]);

// One read holds eight tabs and the workbook's cells: the tab in view is chosen first, and the tables stand in the
// workbook's order whichever tab is in view, so that looking at another tab is no change of the workbook. Until
// 2026-12-24 a ninth tab refused the whole workbook.
{
  const nine = Array.from({length: 9}, (_, i) => sheet(`T${i + 1}`, 'Visible', [['id', 'amount'], [i + 1, 10]]));
  const seen = async active => {
    const {tables, leftOut} = await runWorkbook(nine, {active});
    return [tables.map(table => table.name).join(), leftOut];
  };
  assert.deepEqual(await seen('T1'), ['T1,T2,T3,T4,T5,T6,T7,T8', [{name: 'T9', reason: 'one read holds 8 tabs'}]]);
  assert.deepEqual(await seen('T9'), ['T1,T2,T3,T4,T5,T6,T7,T9', [{name: 'T8', reason: 'one read holds 8 tabs'}]]);
  const half = name => sheet(name, 'Visible', [], {rowCount: CELLS / 4 + 2, columnCount: 2});
  assert.deepEqual((await read(half('First'), half('Second')))[1],
    [{name: 'Second', reason: `one read holds ${CELLS.toLocaleString('en-US')} cells`}]);
}

// A cell being edited: Excel refuses the read, which is asked for once more as one that waits for the cell, and the pane
// is told while it waits. Any other failure is the read's own.
{
  await runWorkbook([visible]);
  const run = globalThis.Excel.run, told = [], asked = [];
  onCellEdit(waits => told.push(waits));
  globalThis.Excel.run = async (options, batch) => {
    asked.push(typeof options === 'function' ? null : options);
    if (typeof options === 'function') throw Object.assign(new Error('cell-editing mode'), {code: 'InvalidOperationInCellEditMode'});
    return run(batch);
  };
  assert.deepEqual((await Promise.all([readWorkbookSchema(), readWorkbook()])).map(found => found.active || found.active_sheet), ['Orders', 'Orders']);
  assert.deepEqual(asked, [null, null, {delayForCellEdit: true}, {delayForCellEdit: true}]);
  assert.deepEqual(told, [true, false], 'told once for both reads, and again when neither waits');
  await assert.rejects(readActiveSheet(), /cell-editing mode/);          // a question does not wait for the tab in view
  globalThis.Excel.run = async () => { throw new Error('The workbook is protected.'); };
  await assert.rejects(readWorkbook(), /The workbook is protected\./);
  assert.equal(told.length, 2);
  onCellEdit(() => {});
}

await runWorkbook([visible,hidden]);
const metadata=await readWorkbookSchema();
assert.deepEqual(metadata.scope,['Orders']);
assert.equal(metadata.active_sheet,'Orders');
assert.equal(await readActiveSheet(),'Orders');
// Hidden tabs' names and headers are not described (they went to the suggestion service, 2026-10-04).
assert.deepEqual(metadata.sheets.map(s=>s.name),['Orders']);
assert(!JSON.stringify(metadata).includes('Hidden'));
assert.deepEqual(metadata.sheets[0].columns,['id','customer','company','date','paid']);
assert(!JSON.stringify(metadata).includes('A, Inc'));
await runWorkbook([sheet('Duplicate','Visible',[['Amount','Amount'],[1,2]])]);
assert.deepEqual((await readWorkbookSchema()).sheets[0].columns,[], 'uncertain headers retain sheet metadata for the normalized merge');
const {merge,header}=createRequire(import.meta.url)('../public/lib/sidebar-suggestions.js');
const raw={sheets:[{name:'Orders',columns:[]},{name:'Hidden',columns:['secret']}],scope:['Orders'],active_sheet:'Orders'};
assert.equal(merge(raw,[]),null,'unknown in-scope headers wait without dropping metadata');
const normalized=[{name:'Orders',data:'Amount [column A],Amount [column B]\n1,2'},
  {name:'Orders summaries',data:'Amount\n3'}];
const merged=merge(raw,normalized);
assert.deepEqual(merged.sheets.map(s=>s.name),['Orders','Hidden','Orders summaries']);
assert.deepEqual(merged.scope,['Orders','Orders summaries']);
assert.deepEqual(merged.sheets[0].columns,['Amount [column A]','Amount [column B]']);
assert.deepEqual(merge({...raw,sheets:[{name:'Orders',columns:['Amount','Amount']},raw.sheets[1]]},normalized),merged,
  'a late raw header read cannot overwrite normalized names');
assert.deepEqual(header('"Column, one","Column\n two"\nPRIVATE,VALUES'),['Column, one','Column\n two']);
// The eleventh outside review (2026-12-17): the pane measured each sheet's CSV, and 16.0 MB of CSV holding backslashes
// went out as 32.0 MB once escaped, past the service's ceiling. The body is measured as it is sent: refused here, in
// words, before it is posted; one that fits is sent as measured.
assert.equal(typeof host.requestBody, 'function', 'the pane measures the body it posts');
const limit = globalThis.UPLOAD_LIMITS.requestBytes;
const csv = sep => 'path\n' + (sep.repeat(9) + '\n').repeat(Math.floor(16 * 1048576 / 10));   // 16 MB of CSV
const doubled = {id: '', question: '', tables: [{name: 'Paths', data: csv('\\')}]};                   // 32 MB sent
assert(new TextEncoder().encode(doubled.tables[0].data).byteLength < limit, 'the CSV alone fits');
assert.throws(() => host.requestBody(doubled), /larger than one upload holds \(30 MB\)/);
const plain = {id: '', question: '', tables: [{name: 'Paths', data: csv('/')}]};
assert.equal(host.requestBody(plain), JSON.stringify(plain));
// At the limit itself: cells whose JSON escapes or UTF-8 bytes outnumber their characters, padded to one byte under,
// at and one over the body the service reads. Counted in characters, each is millions under it.
for (const kind of ['escapes', 'multibyte']) {
  const special = kind === 'escapes' ? '\\"\n\u0001'.repeat(1 << 20) : 'é€😀'.repeat(1 << 20);
  const body = pad => ({id: '', question: 'q', tables: [{name: 'Cells', data: 'cell\n' + special + '\n' + 'a'.repeat(pad)}]});
  const bytes = sent => new TextEncoder().encode(JSON.stringify(sent)).byteLength, base = bytes(body(0));
  for (const over of [-1, 0, 1]) {
    const sent = body(limit + over - base);
    assert.equal(bytes(sent), limit + over);
    assert(sent.tables[0].data.length < limit - 4 * 1048576, 'counted in characters, it is far under');
    if (over > 0) assert.throws(() => host.requestBody(sent), /larger than one upload holds \(30 MB\)/, `${kind}, ${over}`);
    else assert.equal(host.requestBody(sent), JSON.stringify(sent), `${kind}, ${over}`);
  }
}
// Section 25, K4 (2026-12-20): the workbook's upload goes gzip-compressed (upload-limits.js syncBody), measured
// expanded against syncBytes before anything is compressed, and compressed against requestBytes; the bytes it posts
// expand to the JSON it measured.
{
  const {gunzipSync} = createRequire(import.meta.url)('node:zlib');
  const sent = await host.syncRequest(plain);
  assert.equal(sent.headers['Content-Encoding'], 'gzip');
  assert(sent.body.byteLength < limit / 100, 'sixteen megabytes of one line repeated travel small');
  assert.equal(gunzipSync(sent.body).toString('utf8'), JSON.stringify(plain));
  await assert.rejects(host.syncRequest(doubled), /larger than one upload holds \(30 MB\)/);
  assert.equal(globalThis.UPLOAD_LIMITS.syncBytes, limit, 'gzip raises no limit before Cloud Run measures it');
}
console.log('Excel workbook reader and shared metadata: passed');
