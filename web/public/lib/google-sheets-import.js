// Read only the user-selected Google Sheet. Export preserves the layout and typed
// dates that values:batchGet discards, then use the EXACT Excel upload importer.
// OAuth stays in memory; never save it with the normalized tables.
(function(root){
  'use strict';
  const MIME='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
  // Why Google did not give the sheet, in words, from the reason its answer names (error.errors[].reason). An export
  // holds 10 MB at most, a limit of Google's; a sheet past it was said to be one that may not be downloaded (2026-12-24).
  async function refusal(response){
    const body=await response.json().catch(()=>null);
    const reasons=((body&&body.error&&body.error.errors)||[]).map(error=>error.reason).join(' ');
    if(response.status===429||/rateLimitExceeded/i.test(reasons))return 'Google rate-limited this import. Wait a minute and try again.';
    if(/exportSizeLimitExceeded/.test(reasons))return 'It is over 10 MB, the most Google gives another app. Download it from Google Sheets as an Excel file, then attach that file.';
    if(response.status>=500)return 'Google could not give it just now. Try again in a moment.';
    return 'Google did not allow it: its owner may have turned off downloading.';
  }
  async function read(token,id,title){
    if(!token||typeof id!=='string'||!/^[-\w]+$/.test(id))throw new Error('Invalid Google Sheet selection.');
    const TOO_LARGE='A spreadsheet may be '+root.UPLOAD_LIMITS.workbookBytes/1048576+' MB at most.';
    const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),30000);
    try{
      const response=await fetch('https://www.googleapis.com/drive/v3/files/'+encodeURIComponent(id)
        +'/export?mimeType='+encodeURIComponent(MIME),{
          headers:{Authorization:'Bearer '+token},signal:controller.signal,
        });
      if(!response.ok)throw new Error(await refusal(response));
      const limit=root.UPLOAD_LIMITS.workbookBytes;
      if(Number(response.headers.get('content-length'))>limit)throw new Error(TOO_LARGE);
      // Enforce the limit while downloading, including chunked responses with no
      // Content-Length. Do not read an unbounded response into browser memory.
      const reader=response.body.getReader(), chunks=[];
      let size=0;
      try{for(;;){
        const {done,value}=await reader.read();if(done)break;
        size+=value.byteLength;
        if(size>limit){await reader.cancel();throw new Error(TOO_LARGE);}
        chunks.push(value);
      }}finally{reader.releaseLock();}
      const sheets=await root.XLSX_READER.readWorkbook(new Blob(chunks,{type:MIME}));
      const left=sheets.leftOut||[];
      if(!sheets.length)throw new Error(left.length?'Sheet “'+left[0].name+'”: '+left[0].reason+'.':'It has no rows of data under a header.');
      const note=root.XLSX_READER.leftOutNote(left);
      return sheets.map((s,at)=>({name:sheets.length>1?s.name:title||s.name,data:s.csv,
        import:{...s.import,source:'google-sheets',formulaValues:'google-export-snapshot'},
        source:{kind:'google-sheets',warnings:[...(at===0&&note?[note]:[]),...(s.import?.warnings||[])].map(warning=>warning.slice(0,4096))}}));
    }catch(error){
      if(error.name==='AbortError')throw new Error('Google took too long to give it. Try again, or attach it as an Excel file.');
      if(error.name==='TypeError')throw new Error('Google could not be reached. Check your connection, then try again.');
      throw error;
    }finally{clearTimeout(timer);}
  }
  root.GOOGLE_SHEETS_IMPORT={read};
})(window);
