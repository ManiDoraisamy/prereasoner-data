// Shared by the upload reader, its disposable worker and the Excel add-in's reader (office/excel/host.js);
// the Sheets add-on pins its copy to these in sheets-addon/tests. Text expansion matches
// engine.request_validation; display limits and execution policy are independent. The worker's
// parse timeout grew with the row limit (10,000 to 50,000 rows a tab, 2026-10-02). A tab's rows and a
// table's characters have no limit of their own: the workbook's cells and the request's characters bound
// them (engine.request_validation MAX_UPLOAD_CELLS, MAX_TABLE_TOTAL_CHARS; 2026-12-16), and a CSV or text
// file, one table, may be as large as the request's characters (8 MB until then). The columns are
// engine.request_validation's MAX_UPLOAD_COLUMNS, whose comment says why (256 to 1,000, 2026-12-12), and
// the titles an import record carries are bounded as its MAX_IMPORT_TITLE_LINES, _CELLS and _CHARS.
(function(root){
  root.UPLOAD_LIMITS=Object.freeze({workbookBytes:16*1024*1024,textBytes:20*1024*1024,
    totalChars:20000000,sheets:8,columns:1000,cells:1000000,timeoutMs:45000,
    titles:Object.freeze({lines:8,cells:16,chars:300})});
})(globalThis);
