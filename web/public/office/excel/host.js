import '../../lib/upload-limits.js';

// The upload's worksheet limits hold per tab before any cell is read; the cell cap bounds what one
// task-pane read requests from Excel.
const {sheets: MAX_SHEETS, columns: MAX_COLUMNS, cells: MAX_CELLS, totalChars: MAX_TOTAL_BYTES,
  requestBytes: MAX_REQUEST_BYTES} = globalThis.UPLOAD_LIMITS;

// A request's body as it is posted, measured as the service measures it (upload-limits.js requestBytes, the engine's
// MAX_REQUEST_BYTES): refused here, in words, before it is sent. Each sheet's CSV is measured as it is read, and the
// body can be twice its CSV once escaped (the eleventh outside review, 2026-12-17: 16.0 MB of CSV holding backslashes
// went out as 32.0 MB).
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
const VALUE_CHUNK_ROWS = 200;

// The workbook upload's importer decides headers, dates, durations, merged cells, totals and errors
// (lib/workbook-import.js through lib/xlsx-worker.js). The task pane reads the cells and hands the
// grids to that same worker, so an Excel workbook and its uploaded .xlsx become the same tables.
function normalizeInWorker(grids) {
  return new Promise((resolve, reject) => {
    const worker = new Worker(new URL('../../lib/xlsx-worker.js', import.meta.url));
    worker.onmessage = event => {
      worker.terminate();
      if (event.data && event.data.ok) resolve(event.data.sheets);
      else reject(new Error((event.data && event.data.error) || 'The workbook could not be read.'));
    };
    worker.onerror = event => {
      worker.terminate();
      reject(new Error(event.message || 'The workbook could not be read.'));
    };
    worker.postMessage({grids});
  });
}

// Merged areas need ExcelApi 1.13; older hosts send no merge information, so a merged area arrives
// as its value plus blank cells, exactly as a merged range reads without formatting.
function mergesSupported() {
  const requirements = Office.context && Office.context.requirements;
  return Boolean(requirements && requirements.isSetSupported('ExcelApi', '1.13'));
}

// A label set under another by its cell's indent ("West" over "Mountain" over "Mountain North", no space typed),
// which no value holds: each cell's indent in a tab's first INDENT_COLUMNS columns, where its labels stand, read where
// the host can say it (ExcelApi 1.9), as an uploaded .xlsx's is read from its worksheet (lib/workbook-import.js
// cellIndents). An indent from the right (a right-aligned figure's) sets no label under another.
const INDENT_COLUMNS = 8;
const MAX_INDENT = 250;   // Excel's own

function indentsSupported() {
  const requirements = Office.context && Office.context.requirements;
  return Boolean(requirements && requirements.isSetSupported('ExcelApi', '1.9'));
}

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

// Optional fast metadata lane. Uncertain headers wait for the shared normalized import instead.
export async function readWorkbookSchema() {
  await Office.onReady();
  return Excel.run(async context => {
    const sheets = context.workbook.worksheets;
    const active = sheets.getActiveWorksheet();
    active.load('name'); sheets.load('items/name,items/visibility');
    await context.sync();
    if (sheets.items.length > 64) throw new Error('Wait for normalized schema.');
    const used = sheets.items.map(sheet => {
      const range = sheet.getUsedRangeOrNullObject(true);
      range.load('isNullObject,rowIndex,columnIndex,rowCount,columnCount');
      return {sheet,range};
    });
    await context.sync();
    for (const item of used) {
      if (item.range.isNullObject || !item.range.columnCount) continue;
      item.header = item.sheet.getRangeByIndexes(item.range.rowIndex, item.range.columnIndex, 1, Math.min(MAX_COLUMNS,item.range.columnCount));
      item.header.load('values');
    }
    await context.sync();
    // Only visible, populated sheets are described (the privacy page's promise); hidden tabs' names and
    // headers went to the suggestion service on open (2026-10-04).
    const visible = used.filter(item => item.sheet.visibility === Excel.SheetVisibility.visible && !item.range.isNullObject && item.range.rowCount > 1);
    const scope = visible.map(item => item.sheet.name);
    const schemas = visible.map(item => {
      const row = item.header?.values?.[0] || [];
      const reliable = row.length && row.every(value => typeof value === 'string' && value.trim()) && new Set(row.map(value=>value.trim().toLowerCase())).size === row.length;
      return {name: item.sheet.name, columns: reliable ? row.map(value=>value.trim()) : []};
    });
    return {sheets: schemas,active_sheet:active.name,scope};
  });
}

export async function readActiveSheet() {
  return Excel.run(async context => {
    const active = context.workbook.worksheets.getActiveWorksheet();
    active.load('name');
    await context.sync();
    return active.name;
  });
}

export async function readWorkbook(normalize = normalizeInWorker) {
  await Office.onReady();
  const collected = await Excel.run(async context => {
    const workbook = context.workbook;
    const worksheets = workbook.worksheets;
    const active = worksheets.getActiveWorksheet();
    active.load('name');
    worksheets.load('items/name,items/visibility,items/id');
    workbook.load('use1904DateSystem,name');
    await context.sync();
    const visible = worksheets.items.filter(sheet => sheet.visibility === Excel.SheetVisibility.visible);
    const targets = [];
    for (const sheet of visible) {
      const used = sheet.getUsedRange(true);
      used.load('address,rowCount,columnCount,rowIndex,columnIndex');
      targets.push({sheet, used});
    }
    await context.sync();
    let cellTotal = 0;
    const candidates = targets.filter(({used}) => used.rowCount > 1 && used.columnCount > 0);
    if (candidates.length > MAX_SHEETS) throw new Error(`This workbook has more than ${MAX_SHEETS} visible tabs with data.`);
    for (const {sheet, used} of candidates) {
      if (used.columnCount > MAX_COLUMNS) {
        throw new Error(`Sheet "${sheet.name}": each worksheet may contain at most ${MAX_COLUMNS.toLocaleString('en-US')} columns`);
      }
      // A tab's cells are its data lines, the used range's rows under the first, by its columns, as the engine and the
      // workbook importer count them: 250,000 rows of four under a header were refused here and read by the engine
      // (the eighth outside review, 2026-12-16).
      cellTotal += (used.rowCount - 1) * used.columnCount;
      if (cellTotal > MAX_CELLS) {
        throw new Error('This workbook is too large to analyze in one request. Reduce its used range and try again.');
      }
    }
    const date1904 = Boolean(workbook.use1904DateSystem);
    const readMerges = mergesSupported();
    const readIndents = indentsSupported();
    const grids = [];
    for (const {sheet, used} of candidates) {
      // Fetch bounded chunks so a wide worksheet cannot exceed Excel on the web's
      // request/response limit just because several Office.js matrices are returned together.
      const rows = [];
      const formats = [];
      const errors = [];
      const indents = [];
      let hasValues = false;
      for (let offset = 0; offset < used.rowCount; offset += VALUE_CHUNK_ROWS) {
        const count = Math.min(VALUE_CHUNK_ROWS, used.rowCount - offset);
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
      if (!hasValues) continue;
      const merges = [];
      if (readMerges) {
        const areas = used.getMergedAreasOrNullObject();
        areas.load('isNullObject,areas/items/rowIndex,areas/items/columnIndex,areas/items/rowCount,areas/items/columnCount');
        await context.sync();
        if (!areas.isNullObject) {
          for (const area of areas.areas.items) {
            const r = area.rowIndex - used.rowIndex;
            const c = area.columnIndex - used.columnIndex;
            merges.push({s: {r, c}, e: {r: r + area.rowCount - 1, c: c + area.columnCount - 1}});
          }
        }
      }
      grids.push({name: sheet.name, rows, formats, errors, merges, date1904, ...(indents.length ? {indents} : {})});
    }
    return {grids, name: workbook.name || 'Excel workbook', activeSheet: active.name,
      sheetNames: worksheets.items.map(sheet=>sheet.name)};
  });
  const sheets = collected.grids.length ? await normalize(collected.grids) : [];
  let byteTotal = 0;
  const tables = sheets.map(sheet => {
    const bytes = new TextEncoder().encode(sheet.csv).byteLength;
    byteTotal += bytes;
    if (byteTotal > MAX_TOTAL_BYTES) throw new Error(`Combined workbook data is larger than ${MAX_TOTAL_BYTES / 1048576} MB.`);
    return {name: sheet.name, data: sheet.csv, import: sheet.import, source: {kind: 'excel', warnings: (sheet.import?.warnings || []).map(warning => warning.slice(0,4096))}};
  });
  if (!tables.length) throw new Error('This workbook has no visible table with a header and data rows.');
  return {tables, name: collected.name, activeSheet: collected.activeSheet, sheetNames: collected.sheetNames};
}

export async function workbookKey() {
  const url = String(Office.context.document.url || '').trim();
  if (!url) return `excel_${crypto.randomUUID().replaceAll('-', '')}`;
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(url));
  const hex = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
  return `excel_${hex}`;
}
