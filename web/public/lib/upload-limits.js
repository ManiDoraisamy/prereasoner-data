// Source of truth for the browser, Excel and both Python services. The Sheets sidebar
// passes these values to Code.js. Keep the JSON inside the markers for request_validation.py.
// requestBytes bounds the wire payload. syncBytes bounds the decoded sheet upload.
// Compression never increases the workbook cell or column budget.
(function(root){
  const limits=/*LIMITS*/{"workbookBytes":16777216,"textBytes":31457280,"requestBytes":31457280,"syncBytes":31457280,
    "totalChars":31457280,"sheets":8,"columns":1000,"cells":1000000,"timeoutMs":45000,
    "titles":{"lines":8,"cells":16,"chars":300},"besideChars":32,"nameChars":128,"questionChars":20000,"historyItems":24,"historyChars":80000}/*END LIMITS*/;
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
