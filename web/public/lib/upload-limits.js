// Shared by the upload reader, its disposable worker and the Excel add-in's reader (office/excel/host.js);
// the Sheets add-on pins its copy to these in sheets-addon/tests. Text expansion matches
// engine.request_validation; display limits and execution policy are independent. The worker's
// parse timeout grew with the row limit (10,000 to 50,000 rows a tab, 2026-10-02). A tab's rows and a
// table's characters have no limit of their own: the workbook's cells and the request's characters bound
// them (engine.request_validation MAX_UPLOAD_CELLS, MAX_TABLE_TOTAL_CHARS; 2026-12-16), and a CSV or text
// file may fill the expanded body. Only workbook sync accepts gzip. Other requests keep the wire limit.
(function(root){
  root.UPLOAD_LIMITS=Object.freeze({workbookBytes:16*1024*1024,textBytes:128*1024*1024,requestBytes:30*1024*1024,
    totalChars:134217728,sheets:8,columns:1000,cells:5000000,timeoutMs:45000,
    titles:Object.freeze({lines:8,cells:16,chars:300})});
  // Measure the exact serialized body, including metadata, UTF-8 and JSON escapes. Older hosts
  // without compression can still send every plain request they could send before.
  root.workbookUpload=async function(text){
    const {requestBytes, textBytes}=root.UPLOAD_LIMITS;
    const bytes=new TextEncoder().encode(text);
    if(bytes.length<=requestBytes) return {body:text,headers:{}};
    const tooLarge=limit=>Object.assign(new Error('The spreadsheet is larger than one upload holds ('+
      limit/1048576+' MB); remove a tab or some of its rows.'),{ends:true});
    if(bytes.length>textBytes) throw tooLarge(textBytes);
    if(typeof CompressionStream!=='function') throw tooLarge(requestBytes);
    const stream=new Blob([bytes]).stream().pipeThrough(new CompressionStream('gzip'));
    const body=await new Response(stream).blob();
    if(body.size>requestBytes) throw tooLarge(requestBytes);
    return {body,headers:{'Content-Encoding':'gzip'}};
  };
})(globalThis);
