// The upload limits, the one definition: the JSON between the two marks below is read by the engine and the chat
// service (engine/request_validation.py), by the page, its import worker and the Excel task pane (this file), and by
// the Sheets add-on's script (sheets-addon/Code.js), which loads no file of the page's and is given these by the
// sidebar that loads this one (web/public/office/sheets/sidebar.js). Raising a limit is one change here (section 25,
// K4, 2026-12-20; until then the engine, this file and Code.js each held a copy that tests kept equal).
//
// A tab's rows and a table's characters have no limit of their own: the workbook's cells and the request's characters
// bound them (2026-12-16), and a CSV or text file, one table, may be as large as the request's characters. requestBytes
// is one request's body as it travels (Cloud Run takes 32 MiB); syncBytes is a sheets upload's body expanded, which the
// sync alone may send gzip-compressed (syncBody), its compressed body within requestBytes. The two are equal until
// Cloud Run measures large files (cold and warm, two at once, inside an instance's 8 GiB): gzip shortens the upload and
// changes no limit. The page measures each body it sends before sending it. The columns are half the 2,000 SQLite
// holds, so every copy the request database keeps of a table fits (256 to 1,000, 2026-12-12); the worker's parse
// timeout grew with the rows (2026-10-02); the titles an import record carries are bounded as lines, cells, characters.
(function(root){
  const limits=/*LIMITS*/{"workbookBytes":16777216,"textBytes":31457280,"requestBytes":31457280,"syncBytes":31457280,
    "totalChars":31457280,"sheets":8,"columns":1000,"cells":1000000,"timeoutMs":45000,
    "titles":{"lines":8,"cells":16,"chars":300},"questionChars":20000,"historyItems":24,"historyChars":80000}/*END LIMITS*/;
  root.UPLOAD_LIMITS=Object.freeze(Object.assign({},limits,{titles:Object.freeze(Object.assign({},limits.titles))}));
  // A sheets upload's body as it is sent: its UTF-8 bytes measured against syncBytes and refused in the sender's words
  // (tooLarge(limit), an Error) before anything is sent, then gzip-compressed where the host compresses
  // (CompressionStream) and measured again against requestBytes. {body, headers} for fetch.
  root.syncBody=async function(text,tooLarge){
    const {requestBytes,syncBytes}=root.UPLOAD_LIMITS;
    const bytes=new TextEncoder().encode(text);
    if(bytes.length>syncBytes)throw tooLarge(syncBytes);
    if(typeof root.CompressionStream!=='function'){
      if(bytes.length>requestBytes)throw tooLarge(requestBytes);
      return {body:text,headers:{}};
    }
    const packed=new Uint8Array(await new Response(new Blob([bytes]).stream().pipeThrough(new root.CompressionStream('gzip'))).arrayBuffer());
    if(packed.length>requestBytes)throw tooLarge(requestBytes);
    return {body:packed,headers:{'Content-Encoding':'gzip'}};
  };
})(globalThis);
