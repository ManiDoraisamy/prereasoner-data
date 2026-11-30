// Bounded browser-side spreadsheet ingestion. Parsing runs in a disposable worker so
// a malformed workbook cannot freeze the application tab.
(function(root){
  'use strict';
  const MAX_XLSX_BYTES=root.UPLOAD_LIMITS.workbookBytes;
  const MAX_TEXT_BYTES=root.UPLOAD_LIMITS.textBytes;
  const MAX_OUTPUT_CHARS=root.UPLOAD_LIMITS.totalChars;
  const WORKER_TIMEOUT_MS=root.UPLOAD_LIMITS.timeoutMs;

  function readWorkbook(file){
    if(!file||typeof file.arrayBuffer!=='function')return Promise.reject(new Error('invalid spreadsheet file'));
    if(file.size>MAX_XLSX_BYTES)return Promise.reject(new Error('spreadsheet files must be '+MAX_XLSX_BYTES/1048576+' MB or smaller'));
    return file.arrayBuffer().then(buffer=>new Promise((resolve,reject)=>{
      const worker=new Worker('/lib/xlsx-worker.js');
      let settled=false;
      const finish=(fn,value)=>{if(settled)return;settled=true;clearTimeout(timer);worker.terminate();fn(value);};
      const timer=setTimeout(()=>finish(reject,new Error('spreadsheet parsing timed out')),WORKER_TIMEOUT_MS);
      // The tables, with the worksheets the importer left out of them (leftOut: [{name, reason}]) held on the list.
      worker.onmessage=e=>e.data&&e.data.ok
        ?finish(resolve,Object.assign(e.data.sheets||[],{leftOut:e.data.leftOut||[]}))
        :finish(reject,new Error((e.data&&e.data.error)||'could not read the spreadsheet'));
      worker.onerror=()=>finish(reject,new Error('could not read the spreadsheet'));
      // A worksheet past a limit is left out and named, not the workbook refused: the page has no picker to choose
      // worksheets again from, as the Sheets sidebar has none.
      worker.postMessage({buffer,leaveOut:true},[buffer]);
    }));
  }

  // What a workbook's tables say of the worksheets left out of them, as one import warning: the names by the reason
  // each was left out for, a dozen names at most. '' when none was.
  const LEFT_OUT='Worksheets left out: ';
  function leftOutNote(leftOut){
    const byReason=new Map();
    for(const sheet of leftOut||[])byReason.set(sheet.reason,[...(byReason.get(sheet.reason)||[]),sheet.name]);
    if(!byReason.size)return '';
    const named=names=>names.slice(0,12).map(name=>'“'+name+'”').join(', ')+(names.length>12?' and '+(names.length-12)+' more':'');
    return LEFT_OUT+[...byReason].map(([reason,names])=>named(names)+' ('+reason+')').join('; ')+'.';
  }

  async function readText(file){
    if(!file||typeof file.text!=='function')throw new Error('invalid text file');
    if(file.size>MAX_TEXT_BYTES)throw new Error('CSV and text files must be '+MAX_TEXT_BYTES/1048576+' MB or smaller');
    const text=await file.text();
    if(text.length>root.UPLOAD_LIMITS.tableChars)throw new Error('decoded table is too large');
    const parsed=typeof root.parseCSV==='function'?root.parseCSV(text):null;
    if(parsed&&parsed.rows.length>root.UPLOAD_LIMITS.rows)
      throw new Error('each table may contain at most '+root.UPLOAD_LIMITS.rows.toLocaleString('en-US')+' data rows');
    return text;
  }

  root.XLSX_READER={readWorkbook,readText,leftOutNote,LEFT_OUT,MAX_XLSX_BYTES,MAX_TEXT_BYTES,MAX_OUTPUT_CHARS};
})(window);
