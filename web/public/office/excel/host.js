import '../../lib/upload-limits.js';

// The workbook as the task pane reads it through Office.js, and the bodies the pane posts.
const {sheets: MAX_SHEETS, columns: MAX_COLUMNS, cells: MAX_CELLS, requestBytes: MAX_REQUEST_BYTES} = globalThis.UPLOAD_LIMITS;

// A request's body as it is posted, measured as the service measures it (upload-limits.js requestBytes, the engine's
// MAX_REQUEST_BYTES): refused here, in words, before it is sent. A body can be twice its sheets' CSV once escaped (the
// eleventh outside review, 2026-12-17: 16.0 MB of CSV holding backslashes went out as 32.0 MB).
const tooLarge = limit => Object.assign(new Error(`The workbook is larger than one upload holds (${limit / 1048576} MB); remove a table or some of its rows.`), {ends: true});
export function requestBody(body) {
  const text = JSON.stringify(body);
  if (new TextEncoder().encode(text).byteLength > MAX_REQUEST_BYTES) throw tooLarge(MAX_REQUEST_BYTES);
  return text;
}
// The workbook's upload (POST /api/conversation/sync) alone may travel gzip-compressed: {body, headers} for fetch,
// measured as requestBody measures (upload-limits.js syncBody).
export function syncRequest(body) {
  return globalThis.syncBody(JSON.stringify(body), tooLarge);
}

// What this Excel can do: the manifest asks for ExcelApi 1.2 alone, and everything newer is read where the host has it.
function supports(version) {
  return Boolean(Office.context?.requirements?.isSetSupported('ExcelApi', version));
}

// Excel refuses a read while a cell is being edited, and a person who goes straight from typing a value to asking about it
// has not left the cell: the question failed with Excel's own error (2026-12-24). Such a read is asked for once more, as one
// that waits until the cell is left (RunOptions.delayForCellEdit), and the pane is told of the wait: ``onCellEdit``'s
// callback, with true while a read waits and false once none does. The first sync goes through when the cell is left; the
// cells are read after it, which on a large workbook takes a minute of its own.
let waiting = 0, cellEdit = () => {};
export function onCellEdit(callback) { cellEdit = callback; }
async function read(batch) {
  try {
    return await Excel.run(batch);
  } catch (error) {
    if (error?.code !== 'InvalidOperationInCellEditMode') throw error;
  }
  let waits = true;
  const left = () => {
    if (waits && !--waiting) cellEdit(false);
    waits = false;
  };
  if (!waiting++) cellEdit(true);
  try {
    return await Excel.run({delayForCellEdit: true}, async context => {
      await context.sync();
      left();
      return batch(context);
    });
  } finally {
    left();
  }
}

// The visible tabs that hold a header and data, in the workbook's order, each with the range its values fill, and the tab
// in view. Hidden tabs' names and headers went to the suggestion service on open (2026-10-04); the privacy page promises
// that only visible tabs are read.
async function dataTabs(context) {
  const sheets = context.workbook.worksheets, active = sheets.getActiveWorksheet();
  active.load('name');
  sheets.load('items/name,items/visibility');
  await context.sync();
  const tabs = sheets.items.filter(sheet => sheet.visibility === Excel.SheetVisibility.visible).map(sheet => {
    const used = sheet.getUsedRange(true);
    used.load('rowCount,columnCount,rowIndex,columnIndex');
    return {sheet, used};
  });
  await context.sync();
  return {active: active.name, tabs: tabs.filter(({used}) => used.rowCount > 1 && used.columnCount > 0)};
}

// The tabs one read holds, the tab in view chosen first, and why any other is left out: a ninth tab, or one past a limit,
// refused the whole workbook until 2026-12-24. The rule and its words are the Sheets add-on's (sheets-addon/Code.js
// withinOneRead_, overLimit_). A tab's cells are its data lines, the range's rows under the first, by its columns, as the
// engine and the workbook importer count them: 250,000 rows of four under a header were refused here and read by the
// engine (the eighth outside review, 2026-12-16).
function withinOneRead({active, tabs}) {
  const said = count => count.toLocaleString('en-US'), chosen = new Set(), leftOut = [];
  let cells = 0;
  for (const tab of tabs.filter(({sheet}) => sheet.name === active).concat(tabs.filter(({sheet}) => sheet.name !== active))) {
    const size = (tab.used.rowCount - 1) * tab.used.columnCount;
    const reason = chosen.size >= MAX_SHEETS ? `one read holds ${MAX_SHEETS} tabs`
      : tab.used.columnCount > MAX_COLUMNS ? `it has more than ${said(MAX_COLUMNS)} columns`
        : size > MAX_CELLS ? `it has more than ${said(MAX_CELLS)} cells`
          : cells + size > MAX_CELLS ? `one read holds ${said(MAX_CELLS)} cells` : '';
    if (reason) {
      leftOut.push({name: tab.sheet.name, reason});
    } else {
      chosen.add(tab);
      cells += size;
    }
  }
  return {tabs: tabs.filter(tab => chosen.has(tab)), leftOut};
}

// The headers alone, ahead of the cells, for the starter questions: every visible tab's, and which tabs a read holds
// (``scope``). A header the importer would have to name waits for it, as no columns.
export async function readWorkbookSchema() {
  await Office.onReady();
  return read(async context => {
    const {active, tabs} = await dataTabs(context);
    if (tabs.length > 64) throw new Error('Wait for normalized schema.');
    const headers = tabs.map(({sheet, used}) => {
      const header = sheet.getRangeByIndexes(used.rowIndex, used.columnIndex, 1, Math.min(MAX_COLUMNS, used.columnCount));
      header.load('values');
      return header;
    });
    await context.sync();
    const sheets = tabs.map(({sheet}, index) => {
      const row = headers[index].values?.[0] || [];
      const reliable = row.length && row.every(value => typeof value === 'string' && value.trim())
        && new Set(row.map(value => value.trim().toLowerCase())).size === row.length;
      return {name: sheet.name, columns: reliable ? row.map(value => value.trim()) : []};
    });
    return {sheets, active_sheet: active, scope: withinOneRead({active, tabs}).tabs.map(({sheet}) => sheet.name)};
  });
}

// The tab in view, at once or not at all: a question does not wait for it.
export async function readActiveSheet() {
  return Excel.run(async context => {
    const active = context.workbook.worksheets.getActiveWorksheet();
    active.load('name');
    await context.sync();
    return active.name;
  });
}

// A label set under another by its cell's indent ("West" over "Mountain" over "Mountain North", no space typed),
// which no value holds: each cell's indent in a tab's first INDENT_COLUMNS columns, where its labels stand, read where
// the host can say it (ExcelApi 1.9), as an uploaded .xlsx's is read from its worksheet (lib/workbook-import.js
// cellIndents). An indent from the right (a right-aligned figure's) sets no label under another.
const INDENT_COLUMNS = 8;
const MAX_INDENT = 250;   // Excel's own
function indentOf(cell) {
  const format = cell && cell.format;
  if (!format || format.horizontalAlignment === 'Right') return 0;
  return Math.min(MAX_INDENT, Math.max(0, Math.floor(Number(format.indentLevel) || 0)));
}

function cellValue(value, type) {
  if (value == null) return null;
  if (typeof value === 'number' && !Number.isFinite(value)) return null;
  if (type === Excel.RangeValueType.boolean) return Boolean(value);
  return value;
}

// A tab's cells, a bounded chunk of rows at a time: a wide worksheet's values, types and formats together pass Excel on
// the web's limit on one request.
const CHUNK_ROWS = 200;
async function readCells(context, {sheet, used}, readIndents) {
  const rows = [], formats = [], errors = [], indents = [];
  let hasValues = false;
  for (let offset = 0; offset < used.rowCount; offset += CHUNK_ROWS) {
    const count = Math.min(CHUNK_ROWS, used.rowCount - offset);
    const range = sheet.getRangeByIndexes(used.rowIndex + offset, used.columnIndex, count, used.columnCount);
    range.load('values,valueTypes,numberFormat');
    const labels = readIndents ? sheet.getRangeByIndexes(used.rowIndex + offset, used.columnIndex, count, Math.min(INDENT_COLUMNS, used.columnCount))
      .getCellProperties({format: {indentLevel: true, horizontalAlignment: true}}) : null;
    await context.sync();
    (labels?.value || []).forEach((row, r) => row.forEach((cell, c) => {
      const level = indentOf(cell);
      if (level) indents.push([offset + r, c, level]);
    }));
    range.values.forEach((row, r) => {
      const types = range.valueTypes?.[r] || [];
      rows.push(row.map((value, c) => {
        if (value !== null && value !== '') hasValues = true;
        return cellValue(value, types[c]);
      }));
      formats.push(range.numberFormat?.[r] || []);
      errors.push(row.map((_, c) => types[c] === Excel.RangeValueType.error));
    });
  }
  return hasValues ? {name: sheet.name, rows, formats, errors, ...(indents.length ? {indents} : {})} : null;
}

// A tab's merged cells, from its range's first cell. An older host sends none, and a merged area then arrives as its value
// and blank cells, as a merged range reads without formatting.
async function readMerges(context, {used}) {
  const merged = used.getMergedAreasOrNullObject();
  merged.load('isNullObject,areas/items/rowIndex,areas/items/columnIndex,areas/items/rowCount,areas/items/columnCount');
  await context.sync();
  return merged.isNullObject ? [] : merged.areas.items.map(area => {
    const r = area.rowIndex - used.rowIndex, c = area.columnIndex - used.columnIndex;
    return {s: {r, c}, e: {r: r + area.rowCount - 1, c: c + area.columnCount - 1}};
  });
}

// The cells of the tabs one read holds, with the tabs it left out and the tab in view.
export async function readWorkbook() {
  await Office.onReady();
  return read(async context => {
    const {workbook} = context, found = await dataTabs(context), {tabs, leftOut} = withinOneRead(found);
    const since9 = supports('1.9'), since13 = supports('1.13'), grids = [];
    if (since9) {
      workbook.load('use1904DateSystem');
      await context.sync();
    }
    for (const tab of tabs) {
      const grid = await readCells(context, tab, since9);
      if (grid) {
        grids.push({...grid, merges: since13 ? await readMerges(context, tab) : [],
          date1904: since9 && Boolean(workbook.use1904DateSystem)});
      }
    }
    return {grids, leftOut, active: found.active};
  });
}

// The importer an uploaded .xlsx goes through (lib/workbook-import.js), off the pane's page (lib/xlsx-worker.js).
function convertInWorker(grids) {
  return new Promise((resolve, reject) => {
    const worker = new Worker(new URL('../../lib/xlsx-worker.js', import.meta.url));
    worker.onmessage = ({data}) => {
      worker.terminate();
      if (data?.ok) resolve(data);
      else reject(new Error(data?.error || 'The workbook could not be read.'));
    };
    worker.onerror = event => {
      worker.terminate();
      reject(new Error(event.message || 'The workbook could not be read.'));
    };
    worker.postMessage({grids, leaveOut: true});
  });
}

// The cells read, as the tables the same workbook's uploaded file becomes: one rule for headers, dates, durations, merged
// cells, totals and errors.
export async function importWorkbook({grids, leftOut, active}, convert = convertInWorker) {
  const made = grids.length ? await convert(grids) : {sheets: [], leftOut: []};
  return {active, leftOut: leftOut.concat(made.leftOut), tables: made.sheets.map(sheet => ({
    name: sheet.name, data: sheet.csv, import: sheet.import,
    source: {kind: 'excel', warnings: (sheet.import?.warnings || []).map(warning => warning.slice(0, 4096))}
  }))};
}

export async function workbookKey() {
  const url = String(Office.context.document.url || '').trim();
  if (!url) return `excel_${crypto.randomUUID().replaceAll('-', '')}`;
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(url));
  const hex = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
  return `excel_${hex}`;
}
