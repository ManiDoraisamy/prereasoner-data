// Bounded browser-side spreadsheet ingestion: a picked or dropped file as the sheets a question reads. A workbook is
// parsed in a disposable worker so a malformed one cannot freeze the application tab; a text file is decoded here.
// Load it after shared.js (parseCSV, csvCell) and upload-limits.js.
(function(root){
  'use strict';
  const LIMITS=root.UPLOAD_LIMITS;
  const MAX_XLSX_BYTES=root.UPLOAD_LIMITS.workbookBytes;
  const MAX_TEXT_BYTES=root.UPLOAD_LIMITS.textBytes;
  const MAX_OUTPUT_CHARS=root.UPLOAD_LIMITS.totalChars;
  const WORKER_TIMEOUT_MS=root.UPLOAD_LIMITS.timeoutMs;

  function readWorkbook(file){
    if(!file||typeof file.arrayBuffer!=='function')return Promise.reject(new Error('invalid spreadsheet file'));
    if(file.size>MAX_XLSX_BYTES)return Promise.reject(new Error('spreadsheet files must be '+MAX_XLSX_BYTES/1048576+' MB or smaller'));
    return file.arrayBuffer().then(bytes=>webPage(new Uint8Array(bytes))||bytes).then(buffer=>new Promise((resolve,reject)=>{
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

  // The words of a text file. A byte-order mark names its encoding (Excel's "Unicode Text" is UTF-16); without one it
  // is UTF-8 where it reads as UTF-8, one damaged byte or two aside, and else the code page Excel writes its plain
  // "CSV" in, the one of the person's own language: read as UTF-8, "Müller" came as "M�ller" (2026-12-24).
  const CODE_PAGES={'windows-1250':'cs hr hu pl ro sk sl','windows-1251':'be bg kk mk ru sr uk','windows-1253':'el',
    'windows-1254':'az tr','windows-1255':'he','windows-1256':'ar fa ur','windows-1257':'et lt lv','windows-1258':'vi',
    'windows-874':'th','shift_jis':'ja','euc-kr':'ko','gb18030':'zh','big5':'zh-tw zh-hk'};
  const CONTROL=/[\x00-\x08\x0E-\x19\x1C-\x1F]/;      // what no text holds
  function codePage(){
    const spoken=String((root.navigator&&root.navigator.language)||'').toLowerCase();
    const of=language=>Object.keys(CODE_PAGES).find(page=>CODE_PAGES[page].split(' ').includes(language));
    return of(spoken)||of(spoken.split('-')[0])||'windows-1252';
  }
  // `named`: the one a web page names for itself.
  function decode(bytes,named){
    if(bytes[0]===0xFF&&bytes[1]===0xFE)return new TextDecoder('utf-16le').decode(bytes);
    if(bytes[0]===0xFE&&bytes[1]===0xFF)return new TextDecoder('utf-16be').decode(bytes);
    try{return new TextDecoder('utf-8',{fatal:true}).decode(bytes);}catch(_){}
    if(named&&!/^utf-?8$/i.test(named))try{return new TextDecoder(named).decode(bytes);}catch(_){}
    const text=new TextDecoder('utf-8').decode(bytes), count=mark=>(text.match(mark)||[]).length;
    if(count(/[^\x00-\x7F\uFFFD]/g)>count(/\uFFFD/g))return text;
    try{return new TextDecoder(codePage(),{fatal:true}).decode(bytes);}
    catch(_){return new TextDecoder('windows-1252').decode(bytes);}
  }

  // Many programs export a table as text under the name .xls: a web page, or lines with a mark between their cells. Lines are
  // read as any text file is (readText). Read as a workbook, their accents and signs were lost ("Â£85" for £85), every cell was
  // guessed by itself (0012 as 12, 03/04/2026 as the 4th of March beside days written day first), and one page in Excel's
  // Western code page came with its cells run together (2026-12-29). The text formats that are a spreadsheet's own (SYLK, DIF,
  // RTF, XML, a page saved whole) stay the workbook reader's.
  const HEAD_BYTES=4096, SPREADSHEET_TEXT=/^\s*(?:<|ID;P|TABLE\r?\n|\{\\rtf|socialcalc:|mime-version:)/i;
  const headOf=bytes=>decode(bytes.subarray(0,HEAD_BYTES)).replace(/^\uFEFF/,'');
  const holdsLines=head=>!CONTROL.test(head)&&!SPREADSHEET_TEXT.test(head);
  // A web page as the workbook reader takes one: in UTF-8, with the characters the page writes by name or number
  // ("M&uuml;ller", "&#8364;5") as they are, but for the marks of the page's own grammar and the names the reader knows.
  // null for any other file.
  const PAGE=/<(?:html|head|meta|body|table|style|script|div)\b/i, SHEET_XML=/<(?:\w+:)?(?:workbook|document)\b/i;
  function webPage(bytes){
    const head=headOf(bytes);
    if(!/^\s*</.test(head)||CONTROL.test(head)||!PAGE.test(head)||SHEET_XML.test(head))return null;
    const [,named]=/<meta[^>]+charset\s*=\s*["']?([\w-]+)/i.exec(head)||[], read=new Map(), reader=root.document.createElement('textarea');
    const character=written=>{
      if(!read.has(written)){
        reader.innerHTML=written;
        read.set(written,{'<':'&lt;','>':'&gt;','&':'&amp;'}[reader.value]||reader.value);
      }
      return read.get(written);
    };
    const text=decode(bytes,named).replace(/^\s*<\?xml[^>]*>/i,'').replace(/&(?!(?:lt|gt|amp|quot|apos|nbsp|middot);)#?\w+;/gi,character);
    return new TextEncoder().encode(text).buffer;
  }

  // What stands between a text file's cells: what its own first line names (Excel's "sep=;"), or the mark that gives
  // the most of its first lines one and the same number of cells. Excel writes semicolons where the comma is the
  // decimal mark, and tabs as "Text"; both files were read as one column (2026-12-24). A mark other than the comma stands
  // in most of the lines: one comment, "Fast delivery; thanks", is not a table of two columns.
  function separator(text){
    const head=text.slice(0,65536), whole=head.length<text.length?head.slice(0,head.lastIndexOf('\n')+1)||head:head;
    let best=',',most=0;
    for(const mark of ['\t',';','|',',']){
      const {cols,rows}=root.parseCSV(whole,mark), lines=new Map();
      for(const cells of [cols,...rows])if(cells.length>1)lines.set(cells.length,(lines.get(cells.length)||0)+1);
      const alike=Math.max(0,...lines.values()), cut=[...lines.values()].reduce((sum,count)=>sum+count,0);
      if(alike>most&&(mark===','||cut*2>rows.length+1)){most=alike;best=mark;}
    }
    return best;
  }

  // A file whose cells stand between semicolons writes its decimals with a comma: "1.234,50" is 1234.50, which the
  // engine would read as words, and its "1,500" (one and a half) as fifteen hundred. Its number columns are written the
  // engine's way, where one of them shows that notation and no number of the file shows the other ("1,234.50"). A column
  // that holds a list ("3,4,5"), or nothing but numbers of three groups and more (a telephone, a machine's address), stays
  // as it is, and so does one with a point before a last digit or two: "1.1" beside "1.250,50" is an item's number,
  // "12.30" a time, "01.2024" a month. One such cell left the whole file unread (2026-12-24).
  const NUMBER=/^([^\p{L}\d.,]{0,3}(?:\p{L}{1,3}\s)?[-+]?\s?)([1-9]\d{0,2}(?:[.\s]\d{3})+|\d+)(,\d+)?(\s?(?:\p{L}{1,3}|[^\p{L}\d.,\s])?)$/u;
  const POINTED=/^\D{0,3}\d+\.(?:\d{1,2}|\d{4,})\D{0,3}$/, GROUPED_BY_COMMA=/^\D{0,3}\d{1,3}(?:,\d{3})+\.\d+\D{0,3}$/;
  function decimalPoints(rows){
    const width=rows.reduce((most,row)=>Math.max(most,row.length),0), numbers=[];
    let comma=false;
    for(let at=0;at<width;at++){
      let held=0,read=0,list=false,grouped=true,pointed=false,shown=false;
      for(let r=1;r<rows.length;r++){
        const cell=(rows[r][at]||'').trim();
        if(!cell)continue;
        if(GROUPED_BY_COMMA.test(cell))return rows;
        held++;list=list||/\d,\d+,/.test(cell);pointed=pointed||POINTED.test(cell);
        const n=NUMBER.exec(cell);
        if(!n)continue;
        const groups=n[2].split(/[.\s]/).length;
        read++;grouped=grouped&&!n[3]&&groups>2;
        shown=shown||(n[3]?n[3].length!==4||groups>1:groups>2&&n[2].includes('.'));
      }
      numbers[at]=read*2>held&&!list&&!grouped&&!pointed;
      comma=comma||(numbers[at]&&shown);
    }
    if(!comma)return rows;
    return rows.map((row,r)=>r?row.map((cell,at)=>{
      const n=numbers[at]&&NUMBER.exec(cell.trim());
      return n?n[1]+n[2].replace(/[.\s]/g,'')+(n[3]||'').replace(',','.')+n[4]:cell;
    }):row);
  }

  // A text file as the comma-separated CSV every reader after this one takes; a CSV that is one already stays as it is.
  // The lines that hold nothing stay where they are: they set a sheet's blocks apart (engine/tables.py table_grid).
  async function readText(file){
    if(!file||typeof file.arrayBuffer!=='function')throw new Error('invalid text file');
    if(file.size>MAX_TEXT_BYTES)throw new Error('CSV and text files must be '+MAX_TEXT_BYTES/1048576+' MB or smaller');
    let text=decode(new Uint8Array(await file.arrayBuffer()));
    // A PDF or a picture under a text file's name: bytes no text holds.
    if((text.match(new RegExp(CONTROL,'g'))||[]).length>text.length/100)throw new Error(NOT_A_SHEET);
    const named=/^sep=(.)\r?\n/i.exec(text);
    if(named)text=text.slice(named[0].length);
    const mark=named?named[1]:separator(text);
    if(mark!==','){
      const {cols,rows,lines}=root.parseCSV(text,mark), read=[cols,...rows], out=[];
      (mark===';'?decimalPoints(read):read).forEach((row,at)=>{
        while(at&&out.length<=lines[at-1])out.push('');
        out.push(row.map(root.csvCell).join(','));
      });
      text=out.join('\n');
    }
    if(text.length>MAX_OUTPUT_CHARS)throw new Error('decoded table is too large');
    return text;
  }

  // One picked or dropped file as the sheets it holds, [{name, data, filename, import, source}], or refused with the
  // reason, in words that follow the file's name.
  const NOT_A_SHEET='it is not an Excel (.xlsx, .xls) or CSV file';
  const WORKBOOK=/\.(xlsx|xlsm|xls)$/i, TEXT=/\.(csv|tsv|tab|txt)$/i;
  // A file's name as its sheet's: without its ending, and no longer than a sheet's name may be, which every service
  // refuses past it (engine/request_validation.py). A longer one was attached and no question about it ran (2026-12-25).
  const plainName=name=>[...(name||'').replace(WORKBOOK,'').replace(TEXT,'')].slice(0,LIMITS.nameChars).join('');
  async function readFile(file){
    const named=WORKBOOK.test(file.name), lines=named&&file.size<=MAX_XLSX_BYTES&&holdsLines(headOf(new Uint8Array(await file.arrayBuffer())));
    if(named&&!lines){
      const sheets=await readWorkbook(file), left=sheets.leftOut||[];
      if(!sheets.length)throw new Error(left.length?'sheet “'+left[0].name+'”: '+left[0].reason:'no sheet has a header and a row of data');
      const note=leftOutNote(left);
      return sheets.map((sheet,at)=>({name:sheets.length>1?sheet.name:plainName(file.name),data:sheet.csv,filename:file.name,import:sheet.import,
        source:{kind:'excel',warnings:[...(at===0&&note?[note]:[]),...((sheet.import&&sheet.import.warnings)||[])].map(warning=>warning.slice(0,4096))}}));
    }
    if(!named&&!TEXT.test(file.name))throw new Error(NOT_A_SHEET);
    const data=await readText(file), read=root.parseCSV(data), sheet={name:plainName(file.name),data,filename:file.name,source:{kind:'csv'}};
    if(!read.rows.length)throw new Error('it has no rows under its header');
    SIZES.set(sheet,sizeIn(read));
    return [sheet];
  }

  // Why these sheets cannot be asked about together, or '': the services' own bounds (lib/upload-limits.js), which refused
  // a wide or a large CSV only once its question was asked (2026-12-24). Each sheet's size is counted once, its lines
  // through its last filled one, the blank ones between them with them (engine/tables.py csv_shape).
  const SIZES=new WeakMap();
  const sizeIn=({cols,rows,lines})=>({columns:rows.reduce((most,row)=>Math.max(most,row.length),cols.length),lines:rows.length&&lines[lines.length-1]+1});
  function sizeOf(sheet){
    const read=sheet.import;
    if(!SIZES.has(sheet))SIZES.set(sheet,read?{columns:read.columns,lines:read.dataRows+(read.skippedBlankRows||[]).length}:sizeIn(root.parseCSV(sheet.data)));
    return SIZES.get(sheet);
  }
  function overLimit(sheets){
    const count=number=>number.toLocaleString('en-US'), sum=read=>sheets.reduce((total,sheet)=>total+read(sheet),0);
    if(sheets.length>LIMITS.sheets)return 'a question reads at most '+LIMITS.sheets+' sheets';
    if(sheets.some(sheet=>sizeOf(sheet).columns>LIMITS.columns))return 'a sheet may have at most '+count(LIMITS.columns)+' columns';
    if(sum(sheet=>sizeOf(sheet).columns*sizeOf(sheet).lines)>LIMITS.cells)return 'the sheets of a question may hold at most '+count(LIMITS.cells)+' cells together';
    if(sum(sheet=>sheet.data.length)>LIMITS.totalChars)return 'the sheets of a question may hold at most '+LIMITS.totalChars/1048576+' MB together';
    return '';
  }

  root.XLSX_READER={readWorkbook,readText,readFile,plainName,overLimit,leftOutNote,LEFT_OUT,MAX_XLSX_BYTES,MAX_TEXT_BYTES,MAX_OUTPUT_CHARS};
})(window);
