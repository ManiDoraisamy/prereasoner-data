// The tables a client sends the engine for a workbook: its worksheets through the browser's importer
// (web/public/lib/workbook-import.js), run by tests/workbook_fixture.js exactly as the upload worker runs it. A web
// upload gives the file's bytes ("file"); the Sheets sidebar and the Excel task pane give the live cells they read
// ("grids": a JSON file of [{name, rows, columnFormats, errorCells, merges, date1904}]). The Sheets sidebar
// ("sidebar": a JSON file of {tabs: the workbook's tabs as grids, in order, each with `hidden`; inView: the tab the
// person is on}) reads them as the add-on does: sheets-addon/Code.js's own plan (the visible tabs that hold rows, the one
// in view first, eight a read, its cell budget) and its read of a tab past the worksheet limits (trimmed to its filled
// columns, then its filled rows, or left out), then the importer with the sidebar's leaveOut, so one tab too large
// never takes the others down; it refuses only a workbook none of whose tabs is read, as web/public/office/sheets/
// sidebar.js says it. Each sheet comes with the import record a client sends beside its CSV. Prints {ok, sheets} or
// {ok: false, error}: the importer's own refusal (more than eight worksheets, a sheet too large) is a result here,
// since it is what the person uploading the workbook meets.
//   node regress/upload_sheets.js file WORKBOOK.xlsx
//   node regress/upload_sheets.js grids GRIDS.json
//   node regress/upload_sheets.js sidebar TABS.json
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const {readWorkbook,normalizeGrids}=require('../tests/workbook_fixture.js');

const blank=value=>value===''||value===null||value===undefined;

// One tab as Apps Script serves it to Code.js: its last row and column are the last that hold anything, and a range's
// values, number formats (each column's format, with the rows the grid names apart), blankness and merges are cut
// from the grid.
function servedSheet(tab,index){
  const values=tab.rows||[];
  let lastRow=0,lastColumn=0;
  values.forEach((row,r)=>row.forEach((value,c)=>{
    if(!blank(value)){lastRow=Math.max(lastRow,r+1);lastColumn=Math.max(lastColumn,c+1);}
  }));
  const formatAt=(r,c)=>{
    const column=(tab.columnFormats||[])[c]||{f:'General'};
    const differs=(column.x||[]).find(([row])=>row===r);
    return differs?differs[1]:column.f;
  };
  const cut=(row,column,rows,columns,cell)=>Array.from({length:rows},(_,i)=>Array.from({length:columns},(_,j)=>cell(row-1+i,column-1+j)));
  return {
    getType:()=>'GRID',getName:()=>tab.name,getIndex:()=>index+1,getSheetId:()=>index+1,isSheetHidden:()=>Boolean(tab.hidden),
    getLastRow:()=>lastRow,getLastColumn:()=>lastColumn,
    getRange:(row,column,rows=1,columns=1)=>({
      getValues:()=>cut(row,column,rows,columns,(r,c)=>{const value=(values[r]||[])[c];return blank(value)?'':value;}),
      getNumberFormats:()=>cut(row,column,rows,columns,formatAt),
      isBlank:()=>values.slice(row-1,row-1+rows).every(cells=>cells.slice(column-1,column-1+columns).every(blank)),
      getMergedRanges:()=>(tab.merges||[]).map(merged=>({getRow:()=>merged.s.r+1,getColumn:()=>merged.s.c+1,
        getLastRow:()=>merged.e.r+1,getLastColumn:()=>merged.e.c+1}))
    })
  };
}

// The grids the sidebar posts for a workbook, and the tabs it leaves out with why: Code.js's getWorkbookPlan, then
// getWorkbookTab for a tab past the limits (one within them is sent as the grid read it).
function sidebarGrids(tabs,inView){
  const sheets=tabs.map(servedSheet);
  const active=sheets.find(sheet=>sheet.getName()===inView)||sheets[0];
  const book={getId:()=>'workbook',getName:()=>'workbook',getSpreadsheetTimeZone:()=>'UTC',getActiveSheet:()=>active,getSheets:()=>sheets};
  const context={console,SpreadsheetApp:{getActiveSpreadsheet:()=>book},
    Utilities:{formatDate:(date,zone,pattern)=>{
      const p=n=>String(n).padStart(2,'0');
      return [date.getUTCFullYear(),p(date.getUTCMonth()+1),p(date.getUTCDate()),p(date.getUTCHours()),p(date.getUTCMinutes()),p(date.getUTCSeconds())].join(',');
    }}};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../sheets-addon/Code.js'),'utf8'),context);
  // The sidebar gives each call the upload limits it loaded (web/public/office/sheets/sidebar.js callServer).
  const limits={};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../web/public/lib/upload-limits.js'),'utf8'),limits);
  const plan=context.getWorkbookPlan({scope:'auto',limits:limits.UPLOAD_LIMITS});
  const grids=[],leftOut=plan.leftOut.slice();
  for(const name of plan.tabs){
    const sheet=sheets.find(candidate=>candidate.getName()===name);
    if(!context.overLimit_(sheet.getLastRow(),sheet.getLastColumn())){grids.push(tabs[sheets.indexOf(sheet)]);continue;}
    const read=context.getWorkbookTab({name,limits:limits.UPLOAD_LIMITS});
    if(read.leftOut)leftOut.push({name,reason:read.leftOut});
    else grids.push(read);
  }
  return {grids,leftOut};
}

let out;
try{
  if(mode()==='sidebar'){
    const {tabs,inView}=JSON.parse(fs.readFileSync(process.argv[3],'utf8'));
    const {grids,leftOut}=sidebarGrids(tabs,inView);
    const read=grids.length?normalizeGrids(grids,{leaveOut:true}):Object.assign([],{leftOut:[]});
    const left=leftOut.concat(read.leftOut||[]);
    if(!read.length)throw new Error(left.length?'Not read: '+left.map(tab=>'“'+tab.name+'” ('+tab.reason+')').join(', ')+'.'
      :'There are no data rows in the selected sheets. Choose a populated tab.');
    out={ok:true,sheets:shaped(read),leftOut:left};
  }else{
    const source=process.argv[3];
    const sheets=mode()==='file'?readWorkbook(source):normalizeGrids(JSON.parse(fs.readFileSync(source,'utf8')));
    out={ok:true,sheets:shaped(sheets)};
  }
}catch(error){
  out={ok:false,error:String(error&&error.message||error)};
}
process.stdout.write(JSON.stringify(out));

function mode(){
  const given=process.argv[2];
  if(given!=='file'&&given!=='grids'&&given!=='sidebar')throw new Error('usage: upload_sheets.js file|grids|sidebar SOURCE');
  return given;
}

function shaped(sheets){
  return sheets.map(sheet=>({name:sheet.name,csv:sheet.csv,section:sheet.import&&sheet.import.section||null,
    headerRow:sheet.import&&sheet.import.headerRow||null,warnings:sheet.import&&sheet.import.warnings||[],
    import:sheet.import||null}));
}
