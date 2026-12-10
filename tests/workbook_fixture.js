// Read binary fixtures through the EXACT bounded browser worker, not a second
// XML parser that compacts missing cells or bypasses layout normalization.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=path.resolve(__dirname,'../web/public');
function runWorker(data){
  let result;
  const context={Uint8Array,ArrayBuffer,Date,console,postMessage:value=>{result=value;}};
  context.self=context;
  context.globalThis=context;
  context.importScripts=(...files)=>files.forEach(f=>vm.runInContext(fs.readFileSync(path.join(root,f),'utf8'),context));
  vm.createContext(context);
  context.importScripts('/lib/xlsx-worker.js');
  if(data.buffer&&data.buffer.byteLength>context.self.UPLOAD_LIMITS.workbookBytes)throw new Error('workbook exceeds upload limit');
  context.self.onmessage({data});
  return result;
}
function readWorkbook(file){
  const bytes=fs.readFileSync(file);
  // As the upload sends it (web/public/lib/xlsx-reader.js): a worksheet past a limit is left out and named, and a
  // workbook none of whose worksheets is read is refused for the first one's reason, as the page says it.
  const result=runWorker({buffer:bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.byteLength),leaveOut:true});
  if(!result||!result.ok)throw new Error(file+': '+(result&&result.error||'worker failed'));
  const left=result.leftOut||[];
  if(!result.sheets.length&&left.length)throw new Error(file+': Sheet "'+left[0].name+'": '+left[0].reason);
  return Object.assign(result.sheets,{leftOut:left});
}
// The grids a live host (Excel task pane, Sheets sidebar) posts to the same worker. The Sheets sidebar converts them
// with leaveOut (web/public/office/sheets/sidebar.js): a grid past a limit is left out and named, not refusing the rest.
function normalizeGrids(grids,options={}){
  const result=runWorker({grids,leaveOut:Boolean(options.leaveOut)});
  if(!result||!result.ok)throw new Error(result&&result.error||'worker failed');
  return Object.assign(result.sheets,{leftOut:result.leftOut||[]});
}
module.exports={readWorkbook,normalizeGrids};
if(require.main===module){
  try{process.stdout.write(JSON.stringify(process.argv.slice(2).map(file=>({file,sheets:readWorkbook(file)}))));}
  catch(error){console.error(error.message);process.exitCode=1;}
}
