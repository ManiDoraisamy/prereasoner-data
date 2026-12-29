// workbook.js — the chat page (reason.html): the editable WORKBOOK beside its CHAT. CLASSIC script: load
// AFTER lib/shared.js and after an inline <script> that sets window.WB_CONFIG. The page's module
// block (firebase-init.js) calls run() once signed in, or fail(msg) when sign-in fails.
//
// WB_CONFIG: { endpoint:   the engine route of the direct path (?chat=0),
//              runningMsg: its status line while decomposing,
//              warmupMsg:  its status line while a cold start is retried }
//
// Layout: the spreadsheet left (sheet card + Excel-style bottom tabs), the chat rail right.
// Sheet order = reading order: green input sheets (the user's tables — the AI never writes
// here), grey reference sheets (lookups the resolution used; collapsed), then blue derivation
// sheets (one per reasoning step, human-named). The rail is a chat: each question is a turn;
// a follow-up re-runs the workbook on the same attached tables.
const WB = Object.assign({
  endpoint: '/api/reason',
  runningMsg: 'Decomposing into steps…',
  warmupMsg: 'Warming up the model (cold start)…',
}, window.WB_CONFIG || {});

const $=id=>document.getElementById(id);
// A turn's look and words (its answer, mark, steps, status line and failure) are the shared chat's (lib/turn-renderer.js),
// which the Google Sheets sidebar and the Excel pane draw too.
const shared=window.PrereasonerTurnRenderer;
const {analysisName,stepLabel,stepDescription:stepDesc,stepStatus}=shared;
function getSheets(){
  if(SHEET_HANDOFF.waiting(SS.TABLES))return [];             // too large for sessionStorage: run() reads them
  try{const t=sessionStorage.getItem(SS.TABLES);if(t){const a=JSON.parse(t);if(a&&a.length)return a;}}catch(_){}
  return [];
}
function getQ(){try{return sessionStorage.getItem(SS.Q)||'';}catch(_){return '';}}
const SHEETS=getSheets();
const MAX_RENDER_ROWS=500;

/* ---------------- state ----------------
   BOOK = sheet metas {id, cls:'input'|'deriv'|'ref', name(label, human), cols, rows, sql, result}.
   CHAT = finished turns (archiveTurn); the CURRENT turn renders live.
   RUN guards every async callback so a superseded run (follow-up question) can't paint. */
let BOOK=[],ACTIVE=null,AUTO=true;
let CHAT=[],question=getQ();
let J=null,VIEWS=[],RESOLVES=[],SETTLED=false,DONE=false,UNSUB=null,doneTimer=null,STATUS='Understanding your question…',FAILMSG=null,RUN=0;
// The way on a failure offers where it is not to ask again (failureAction): 'home' a new chat (nothing is left to ask
// here), 'recalc' Recalculate (the failure holds the person's sheets to send), 'reload' reading the page again.
let FAILWAY='';
// The chat request followed now: {id: its live trace's, pending: its HTTP answer is still out, began: its trace showed a
// status, erred: the trace's error while the answer was out, done: the trace says the turn ended, resumed: a request this
// tab sent before it was reloaded}. HEARD, when anything last came of the turn; SLOW, that is long ago and the page says so.
let ATTEMPT=null,HEARD=0,SLOW=false,ENDING=0;
let OPENING='';                                  // the workbook link being opened ("<analysis id>:<revision>")
let UNSAVED='';                                  // why the live answer's tables are not kept with the chat
let SEEN=new Set(),SEEN_R=new Set();
let CONV=null,CONVPENDING=false,CONVPROP=null;   // conversational fallback: a clarify / non-data question answered IN the rail (no redirect)
let PRESENT=false;                               // present mode: a REAL answer, phrased humanly -> Gemini presents it in words, derivation stays in the panel
let HTTPJ=null;                                  // the atomic HTTP body (result+present+sql) — the race-free answer source for present
let TRANSPORT_ERROR=null, ANALYSIS_LOAD=0;
let EXEC=null;                                   // latest {actual,verified}; each derivation sheet owns its execution
let EXEC_BY_KEY=new Map();                       // call jobId -> execution; closes cross-node RTDB ordering races
let SRC='py';                                    // derivation language being READ: 'py' | 'sql' | 'both'; both sources always exist
let SRCOPEN=false;                               // the source panel's open state, preserved across repaints
let SRC_PINNED=false;                            // true once the reader explicitly picks a language
let ONESHOT_USE=null;                            // one confirmed "run both and compare"; the next ordinary question clears it
let DS_META=[];                                  // dataset semantics: conversation-stated measure metadata [{table, column, currency, basis}]
                                                 // from the engine's dataset_semantics response field -> a badge on the user's column header
function noteDatasetSemantics(list){
  // An empty array is an authoritative clear; ignoring it leaves a removed claim painted on the source sheet.
  if(Array.isArray(list)){ DS_META=list; paint(); }
}
// ---- orchestrated (Gemini front-door) mode: WB.chat routes each turn through /chat (Gemini + engine-MCP),
// which resolves context ("How about germany?" -> "total amount in Germany") and can make several engine
// calls per turn. Off by default -> the direct /api/reason path above is byte-identical. ----
// ORCH (Gemini front-door) is the DEFAULT. Turn it OFF for a session with the URL query ?chat=0 (works on
// any origin, no console; persists to localStorage 'pr_chat'), or set WB.chat=false on a page. ?chat=1
// forces it on. This is the path that reads each message in context and rewrites it into a precise query.
const ORCH = (()=>{ try{
  const p=new URLSearchParams(location.search).get('chat');
  if(p==='1'||p==='0'){ try{localStorage.setItem('pr_chat',p);}catch(_){} return p==='1'; }
  const o=localStorage.getItem('pr_chat'); if(o==='1')return true; if(o==='0')return false;
}catch(_){} return WB.chat!==false; })();
const CHAT_ENDPOINT = API_BASE + (WB.chatEndpoint || '/chat');
// ---- external LLM: /chat sends wording context and schema metadata to Gemini.
// Only explicit /api/master/generate sends reference cells. Gemini is always on; there is no switch. The
// durable disclosure is /privacy; do not add notices to the answer rail. ?chat=0 is a developer
// routing control that runs the deterministic /api/reason path without the orchestrator.
let HISTORY=[];                                  // lean cross-turn transcript for the orchestrator [{role,content}]
let CALLS=[],SEEN_CALL=new Set(),REPLY=null,callSubs=[];   // this turn's announced engine calls + their trace subs
let CHECK=null;                                   // the turn's answer mark (engine check: one of four levels, with the answer)
// A turn's Retry runs in the background (retryTurn): RETRYING while the live turn's is out, REVISED once its answer took
// the turn's place. TURN_KEY names the live turn, so a retry that comes back finds its turn wherever it is by then; it is
// the key the server keeps the turn under (engine/conversations.py TurnStore), made once for the question (newTurnKey).
// OWED: the live turn's owed retry was asked; it is asked once, whatever comes back and whenever its mark arrives.
const newTurnKey=()=>shared.newTurnKey();
let RETRYING=false,REVISED=false,OWED=false,TURN_KEY=newTurnKey();
// The answers retries put in a turn's place ({q, was, now}): a transcript the server built from an older one (a
// question asked while the retry was out) takes them again.
let REVISIONS=[];
function revisedTranscript(history){ return REVISIONS.reduce((list,r)=>shared.revisedHistory(list,r.q,r.was,r.now),history); }
let HTTPHIST=false;                              // did the /chat body land (authoritative history)? else reconstruct client-side
let EDITED=false,LASTQ=null;                     // the user edited an input cell (-> offer Recalculate); the last question run
let RECALCULATING=false,SOURCE_RECALC_ERROR=false;
// The live turn's analysis, and the one whose workbook is at the left (null while the live turn draws its own). That
// workbook is one answer's: its steps are listed under that answer alone, and a retry changes it only with that answer. It
// was taken for the last answer's: an earlier answer's workbook, opened, had its steps listed under the last answer as
// that answer's own (Chrome, 2026-12-25).
let TURN_ANALYSIS=null,VIEWED_ANALYSIS=null;
const sameAnalysis=(a,b)=>!!a&&!!b&&a.analysis_id===b.analysis_id&&a.revision===b.revision;
const ownsWorkbook=(analysis,live)=>VIEWED_ANALYSIS?sameAnalysis(analysis,VIEWED_ANALYSIS):!!live;
let ANALYSIS_ERROR=null;                         // a stored workbook that did not open: {key: the turn that shows it, words}
let SEL=null,ANCH=null,INEDIT=false;              // spreadsheet: the ACTIVE cell {sid,r,c}, the selection ANCHor {sid,r,c}, edit mode
let UNDO=[],REDO=[],DRAG=false;                   // per-sheet undo/redo snapshots; mouse drag-select in progress
const UNDOCAP=120;

function sheetById(id){return BOOK.find(s=>s.id===id);}
function addSheet(m){ BOOK.push(m); const passive=(m.cls==='ref'||m.cls==='master'); if(!passive&&AUTO) ACTIVE=m.id; if(passive&&!ACTIVE) ACTIVE=m.id; paint(); }
// Execution is per engine call, therefore per sheet. An orchestrated turn can contain more
// than one call and auto mode can choose a different backend for each. `executionKey` is the
// call's jobId and lets a late RTDB terminal event annotate views that streamed before it.
function normalizedExecution(value){
  return value&&value.actual ? {actual:String(value.actual),verified:!!value.verified} : null;
}
function noteExecution(value,executionKey){
  const execution=normalizedExecution(value); if(!execution)return null; EXEC=execution;
  if(executionKey){
    EXEC_BY_KEY.set(executionKey,execution);
    VIEWS.forEach(v=>{if(v.executionKey===executionKey)v.execution=execution;});
    BOOK.forEach(s=>{if(s.executionKey===executionKey)s.execution=execution;});
  }
  return execution;
}
// The turn's body has two shapes: the direct engine reply carries `execution` at the top
// level, while the orchestrated /chat reply nests it per engine call under traces[].engine.
function executionOf(body){
  if(!body) return null;
  if(body.execution) return body.execution;
  const found=(body.traces||[]).map(t=>t&&t.engine&&t.engine.execution).filter(Boolean);
  return found.length?found[found.length-1]:null;
}
// Both emitters always run, so a sheet carries BOTH sources whichever backend executed.
// `ran` is therefore the only honest distinction: which one produced these rows. Reading the
// other language is free and changes nothing; only `ran` may not be claimed without evidence.
function sheetSource(m){
  const py=(m&&m.python)||'', sql=(m&&m.sql)||'', execution=normalizedExecution(m&&m.execution);
  const actual=(execution&&execution.actual)||'';
  const verified=!!(execution&&execution.verified);
  const ran = actual==='verify'&&verified ? 'both'
            : actual==='python' ? 'py'
            : actual==='sql' ? 'sql' : '';
  // Default to the language that PRODUCED this sheet, so a turn mixing backends labels each
  // sheet honestly. A user's explicit pick ('py' | 'sql' | 'both') overrides it until the
  // next question; 'both' needs both sources or it degrades to whichever exists.
  const preferred = SRC_PINNED ? SRC : (ran==='sql' ? 'sql' : 'py');
  const primary = preferred==='both' ? (py&&sql?'both':(py?'py':(sql?'sql':'')))
                : preferred==='sql' ? (sql?'sql':(py?'py':''))
                : (py?'py':(sql?'sql':''));
  return {py,sql,ran,primary,both:ran==='both'};
}
const PYKW=/^(?:def|return|for|in|if|else|elif|None|True|False|lambda|not|and|or|is|class|import|from|while|continue|break)$/;
const PYOP=/^(?:SUM|MAX|MIN|COUNT|COUNT_STAR|AVG|FINALIZE_AVG|AverageState|ADD|SUBTRACT|MULTIPLY|DIVIDE|EQ|NE|GT|GE|LT|LE|IS|IS_NOT|AND|OR|LOWER|TEXT|View)$/;
// Highlight by splitting into comment / string / word runs and escaping EVERY piece, so
// generated identifiers can never reach the DOM as markup.
function pyHighlight(src){
  const re=/(#[^\n]*)|('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")|([A-Za-z_][A-Za-z0-9_]*)/g;
  let out='',last=0,m2;
  while((m2=re.exec(src))){
    out+=esc(src.slice(last,m2.index));
    if(m2[1]) out+='<span class="pt cmt">'+esc(m2[1])+'</span>';
    else if(m2[2]) out+='<span class="pt str">'+esc(m2[2])+'</span>';
    else out+= PYKW.test(m2[3])?'<span class="pt kw">'+esc(m2[3])+'</span>'
             : PYOP.test(m2[3])?'<span class="pt op">'+esc(m2[3])+'</span>' : esc(m2[3]);
    last=re.lastIndex;
  }
  return out+esc(src.slice(last));
}
const SQLKW=/^(?:WITH|RECURSIVE|SELECT|DISTINCT|FROM|JOIN|LEFT|INNER|CROSS|OUTER|ON|USING|WHERE|AND|OR|NOT|IN|EXISTS|IS|NULL|LIKE|GLOB|BETWEEN|ESCAPE|GROUP|BY|HAVING|ORDER|ASC|DESC|NULLS|LIMIT|OFFSET|UNION|ALL|EXCEPT|INTERSECT|CASE|WHEN|THEN|ELSE|END|AS|CAST|OVER|PARTITION|COLLATE|VALUES)$/i;
// A query as its Python reads beside it: its keywords, the functions it calls and the values it states stand out. It was
// drawn as a pill for each word, which copied as a word to a line (2026-12-24).
function sqlHighlight(src){
  const piece=(kind,text)=>'<span class="pt '+kind+'">'+esc(text)+'</span>';
  let out='',last=0;
  for(const m of src.matchAll(/('(?:[^']|'')*')|"(?:[^"]|"")*"|[A-Za-z_]\w*/g)){
    const word=m[0], calls=/^\s*\(/.test(src.slice(m.index+word.length,m.index+word.length+8));
    out+=esc(src.slice(last,m.index))+(m[1]?piece('str',word):SQLKW.test(word)?piece('kw',word):calls&&word[0]!=='"'?piece('op',word):esc(word));
    last=m.index+word.length;
  }
  return out+esc(src.slice(last));
}
// The emitted stage keeps its position inside the wrapper method; strip that shared indent
// for display only. The exact bytes stay in the analysis record.
function dedent(src){
  const lines=String(src||'').replace(/\s+$/,'').split('\n');
  const pad=Math.min(...lines.filter(l=>l.trim()).map(l=>l.match(/^ */)[0].length));
  return lines.map(l=>l.slice(pad)).join('\n');
}
// How the engine read the question (its read_as line), for a turn that called it directly.
let READ_AS=null;
function noteReading(value){ if(typeof value==='string'&&value)READ_AS=value; }
function answeredStatus(n){ return 'Answered in '+n+' step'+(n===1?'':'s'); }
function noteAnalysis(value){
  if(!value||!value.slug)return;
  TURN_ANALYSIS=Object.assign({},value);
  VIEWED_ANALYSIS=Object.assign({},value);
  renderRail();
}
// An answer's steps by the name of its analysis, which opens that answer's workbook at the left.
function analysisHeading(value){
  if(!value||!value.slug)return '';
  const id=String(value.analysis_id||''), rev=Number(value.revision)||0;
  const linkable=/^a_[0-9a-f]{32}$/.test(id)&&Number.isInteger(rev)&&rev>=1&&rev<=1000000;
  const link=linkable
    ? '<button type=button class=analysislink data-analysis="'+id+':'+rev+'" onclick="loadAnalysis(\''+id+'\','+rev+',{steps:true})">'+esc(analysisName(value))+'</button>'
    : '<span class=analysisname>'+esc(analysisName(value))+'</span>';
  return '<span class=analysisprefix>Reasoning steps for</span> '+link;
}

/* ---------------- rendering: the sheet ---------------- */
function isNum(v){return v!==''&&v!=null&&/^-?\$?[\d,]*\.?\d+%?$/.test(String(v).trim());}
// A computed sheet carries an exact decimal as a string ("19040.46312152585994148", result-wire.js).
// It displays like a number, at three decimals at most, and the cell's tooltip keeps the exact value.
// Uploaded and reference cells are shown as typed: an exchange rate is the factor the calculation used, and
// 1.0754 shown as 1.075 made 310 × the shown rate 333.25 beside 333.374 (the outside review of U1, 2026-12-15).
function fmt(v,computed){
  if(typeof v==='number'&&!Number.isInteger(v)) return (Math.round(v*1000)/1000).toString();
  if(computed&&typeof v==='string'&&/^-?\d+\.\d{4,}$/.test(v)){ const n=Number(v); if(Number.isFinite(n)) return (Math.round(n*1000)/1000).toString(); }
  return v==null?'':String(v);
}
// A column of a derived sheet the server traced to the upload or a reference (a rate, a looked-up figure) is shown as
// its source writes it; a computed one (an amount times its rate, a total) is rounded for display.
function asTyped(p){ return !!p&&(p.kind==='input'||p.kind==='reference'&&p.operation!=='amount × rate'); }
// A rate the European Central Bank did not publish (a cross rate through the euro: USD to GBP is its GBP per euro over its
// USD per euro, 0.7796981272710332619 as the knowledgebase keeps it) is drawn at the fewest significant digits, six at
// least, at which each line's amount times it is the product the exact rate gives as drawn: 0.779698, not the 22
// characters the fifth outside review read on the exchange rates sheet (2026-12-15). The tooltip and the record keep the
// exact factor the calculation used, and one precision holds a column on every sheet of the answer, so a line's rate reads
// the same on each tab. A rate of eight significant digits or fewer (the ECB publishes at most seven) and a rate the sheet
// states are drawn as written.
const RATE_DIGITS_LEAST=6, RATE_DIGITS_WRITTEN=8;
function decimalOf(text){
  const m=/^(-?)(\d*)(?:\.(\d+))?$/.exec(String(text==null?'':text).replace(/[,\s]/g,'').replace(/^([-]?)[^\d.-]+/,'$1'));
  return m&&(m[2]||m[3])?{n:BigInt(m[1]+((m[2]||'')+(m[3]||'')||'0')),scale:(m[3]||'').length}:null; }
function decimalText(d){
  const neg=d.n<0n, s=(neg?-d.n:d.n).toString().padStart(d.scale+1,'0');
  let t=d.scale?s.slice(0,s.length-d.scale)+'.'+s.slice(s.length-d.scale):s;
  if(d.scale)t=t.replace(/0+$/,'').replace(/\.$/,'');
  return (neg&&/[1-9]/.test(t)?'-':'')+t; }
function significantDigits(d){ return (d.n<0n?-d.n:d.n).toString().replace(/0+$/,'').length; }
function roundedTo(d,k){                                    // half away from zero, at k significant digits
  const abs=d.n<0n?-d.n:d.n, drop=abs.toString().length-k;
  if(drop<=0)return d;
  const unit=10n**BigInt(drop); let q=abs/unit; if((abs%unit)*2n>=unit)q+=1n;
  return {n:(d.n<0n?-q:q)*unit,scale:d.scale}; }
function rateDigits(sheet,ci){
  const wire=sheet.cols[ci], p=(sheet.columnProvenance||[])[ci];
  if(!p||p.kind!=='reference'||p.operation!=='knowledgebase lookup'||!/central bank/i.test(String(p.source||''))||!/ rate$/.test(String(p.column||'')))return null;
  const path=String(p.column).slice(0,-' rate'.length).split(' → ').slice(0,-1), lines=[];
  for(const s of BOOK.filter(s=>s!==sheet&&s.cls==='deriv'&&Array.isArray(s.cols)&&s.cols.includes(wire)).concat([sheet])){
    const at=s.cols.indexOf(wire), prov=s.columnProvenance||[];
    const named=name=>prov.findIndex((q,i)=>i!==at&&q&&q.operation!=='amount × rate'&&q.column===name);
    const amount=named(path.join(' → '))>=0?named(path.join(' → ')):named(path[path.length-1]);
    for(const row of s.rows||[]){ const rate=decimalOf(row[at]), a=amount>=0?decimalOf(row[amount]):null; if(rate)lines.push([a,rate]); } }
  const priced=lines.filter(([a,rate])=>a&&significantDigits(rate)>RATE_DIGITS_WRITTEN);
  if(!priced.length||priced.length<lines.filter(([,rate])=>significantDigits(rate)>RATE_DIGITS_WRITTEN).length)return null;
  const most=Math.max(...priced.map(([,rate])=>significantDigits(rate)));
  const drawn=(a,rate)=>fmt(decimalText({n:a.n*rate.n,scale:a.scale+rate.scale}),true);
  for(let k=RATE_DIGITS_LEAST;k<most;k++)
    if(priced.every(([a,rate])=>drawn(a,roundedTo(rate,k))===drawn(a,rate)))return k;
  return null; }
function renderGrid(m){
  const cols=m.cols||[],rows=(m.rows||[]);
  const numeric=cols.map((_,ci)=>rows.length>0&&rows.every(r=>r[ci]===''||r[ci]==null||isNum(r[ci])));
  const shown=rows.slice(0,MAX_RENDER_ROWS);
  const edit=editable(m);                                    // input + master are EDITABLE; derived/reference are read-only but STILL navigable
  // Provenance comes from the server's computation trace. Column names are never used
  // to guess origin: identical names can legitimately occur in uploads and references.
  const showProv=(m.cls==='deriv'||m.cls==='ref');
  const pcols=Array.isArray(m.columnProvenance)?m.columnProvenance:[];
  const provClass=p=>p&&p.kind==='input'?'src':p&&p.kind==='derived'?'ai':p&&p.kind==='mixed'?'mixed':'kb';
  // Engine views alias columns as <table>__<column> so joined tables cannot collide. That alias
  // is the wire name and the SQL name; the header shows the column alone and carries its table
  // as a chip. Only engine-authored sheets are split — an uploaded header may contain "__".
  // A currency the conversation stated for a measure is a private engine column whose name is a
  // hash; it read "currency_for_0af96a8ed622a394" under a "responses__" chip (Chrome gate,
  // 2026-10-01). Its provenance names the measure, so it reads "budget currency".
  const splitCol=(name,p)=>{
    if(p&&p.kind==='asserted'&&p.operation==='measure currency'&&Array.isArray(p.inputs)&&p.inputs.length){
      const table=String(p.table||''),input=String(p.inputs[0]);
      return {table:table,label:(table&&input.startsWith(table+'.')?input.slice(table.length+1):input)+' currency'}; }
    // The own-data path's sheets alias its store's columns (`_t0__c3_f`); their provenance names each as the
    // request does ("customers", "city → country"), so the header reads that, not the store's name (2026-12-09).
    const parts=showProv?String(name).match(/^([A-Za-z0-9_]+)__(.+)$/):null;
    if(parts&&p&&(p.kind==='input'||p.kind==='reference')&&p.table&&p.column)return {table:String(p.table),label:String(p.column)};
    // a store column the engine computes (a line's own, a melted view's cell and its column, a prose column's number of
    // words: engine/tables.py StoreNames.provenance) by its name
    if(parts&&p&&p.kind==='derived'&&p.column)return {table:'',label:String(p.column)};
    return parts?{table:parts[1],label:parts[2]}:{table:'',label:String(name)}; };
  // Where a column comes from, as a small drawn icon named by its title: the person's sheet, the chat, a calculation, or
  // a published or saved reference (the globe).
  const PROV_ICON={input:'M3 1.5h4L9.5 4v6.5H3z',asserted:'M1.5 2h9v6H6l-2.5 2.5V8h-2z',derived:'M2.5 4.5h7M2.5 7.5h7'};
  const GLOBE='M6 1.5a4.5 4.5 0 1 0 0 9a4.5 4.5 0 1 0 0-9zM1.5 6h9M6 1.5c-2.5 2.7-2.5 6.3 0 9c2.5-2.7 2.5-6.3 0-9z';
  const provIcon=p=>'<svg class=provicon viewBox="0 0 12 12" role=img aria-label="'+esc(provTitle(p))+'"><path d="'+(PROV_ICON[p.kind]||GLOBE)+'"></path></svg>';
  const provTitle=p=>{if(!p)return ''; let out=p.kind==='input'?'From your uploaded data':
      p.kind==='asserted'?'Supplied in this conversation':p.kind==='derived'?'Calculated by Prereasoner':'Reference data from '+(p.source||'a published source');
    if(p.operation)out+=' · '+p.operation; if(p.release_id)out+=' · release '+p.release_id;
    if(Array.isArray(p.inputs)&&p.inputs.length)out+=' · inputs: '+p.inputs.join(', '); return out;};
  let h='<div class=sheetscroll><table class="wb'+(m.result?' result':'')+(edit?' editable':' readonly')+'"><thead><tr><th class=rn></th>';
  const stated=m.cls==='input'&&DS_META.length?storedName(m.si):null;   // the engine's name of this sheet, which a statement names
  for(let ci=0;ci<cols.length;ci++){ const pr=showProv?pcols[ci]:null, pv=pr?provClass(pr):'';   // the person's own sheet carries no origin: each of its columns showed the reference data's (2026-12-24)
    if(m.cls==='master'&&m._editCol===ci){                    // inline column-name editor — spreadsheet-style, no prompt() dialog
      h+='<th class=colnamewrap><input class=colnameedit data-orig="'+esc(cols[ci])+'" value="'+esc(cols[ci])+'" placeholder="column name" spellcheck=false autocomplete=off '
        +'onkeydown="event.stopPropagation(); if(event.isComposing||event.keyCode===229)return; if(event.key===\'Enter\'){this.blur();} else if(event.key===\'Escape\'){this.value=this.dataset.orig; this.blur();}" '
        +'onblur="commitColName(\''+m.id+'\','+ci+',this.value,this.dataset.orig)"></th>';
      continue; }
    // dataset-semantics badge: the conversation stated what this measure MEANS ("this is in euros").
    // Rendered as a chip on the user's own column header — metadata, never a fake data column.
    const ds=stated?DS_META.find(d=>d.table===stated&&d.column===cols[ci]):null;
    const sc=splitCol(cols[ci],pr);
    const icon=pv?provIcon(pr):'';
    h+='<th class="'+((numeric[ci]?'n ':'')+(pv?'prov prov-'+pv:'')).trim()+'"'
      +(m.cls==='master'?' ondblclick="editMasterCol(\''+m.id+'\','+ci+')" title="Double-click to rename"'
        :(ds?' title="'+esc('Denominated in '+ds.currency+' — you said: '+((ds.basis&&ds.basis.text)||'in the chat'))+'"'
          :(pv?' title="'+esc(provTitle(pr))+'"':'')))
      +'>'+esc(sc.label)
      // The icon leads its table, so the chip reads as one: where the table came from. A calculated column has no table.
      +(sc.table?'<span class=tabtag title="'+esc('Column of '+sc.table)+'">'+icon+esc(sc.table)+'</span>':icon)
      +(ds?'<span class="provtag kb" title="'+esc('Supplied in conversation')+'">'+esc(ds.currency)+'</span>':'')+'</th>'; }
  if(m.cls==='master') h+='<th class=newcol onclick="addMasterCol(\''+m.id+'\')" title="Add a column">+ new column</th>';   // ghost "add column" — mirrors the "+ new row" ghost row
  h+='</tr></thead><tbody>';
  const rateK=cols.map((_,ci)=>edit?null:rateDigits(m,ci));
  const nrows=edit?Math.min(shown.length+1,MAX_RENDER_ROWS):shown.length;   // editable: one trailing blank "new record" row
  const rc=(SEL&&SEL.sid===m.id)?selRect():null;                           // the selection rectangle if the selection is on THIS sheet (any sheet)
  for(let ri=0;ri<Math.max(nrows,edit?1:0);ri++){ const row=shown[ri]||cols.map(()=>'');
    const isNew=edit&&ri===shown.length;                                    // the Access-style "new record" row (editable only)
    h+='<tr'+(isNew?' class=newrow':'')+'><td class=rn>'+(isNew?'<span class=newstar title="New row — type here to add">&lowast;</span>':((ri+1)+(edit?'<button class=rowdel title="Delete row" onclick="delRow(\''+m.id+'\','+ri+')">&times;</button>':'')))+'</td>';
    for(let ci=0;ci<cols.length;ci++){ const exact=row[ci]==null?'':String(row[ci]), rate=rateK[ci]!=null?decimalOf(row[ci]):null;
      const val=rate&&significantDigits(rate)>RATE_DIGITS_WRITTEN?decimalText(roundedTo(rate,rateK[ci])):!edit&&asTyped(pcols[ci])?exact:fmt(row[ci],!edit);
      let mark=''; if(rc){ if(ri===SEL.r&&ci===SEL.c)mark=' sel'; else if(ri>=rc.r0&&ri<=rc.r1&&ci>=rc.c0&&ci<=rc.c1)mark=' insel'; }
      const aic=(m.cls==='master'&&m.cellAI&&m.cellAI.has(ri+','+ci))?' aicell':'';   // B3: autofilled cell (edit to confirm)
      h+='<td class="'+(numeric[ci]?'n ':'')+'wbc'+mark+aic+'"'   // EVERY cell is a navigable wbc; only editable sheets accept edits/paste/new-row
        +' data-sid="'+m.id+'" data-r="'+ri+'" data-c="'+ci+'" tabindex="-1"'+(isNew&&ci===0?' data-ph="+ new row"':'')+' title="'+esc((val===exact||isNew?val:exact)+(aic?'  ·  AI-generated — edit to confirm':''))+'">'+esc(val)+'</td>'; }
    if(m.cls==='master') h+='<td class=newcol onclick="addMasterCol(\''+m.id+'\')"></td>';   // ghost cells under the "+ new column" header
    h+='</tr>'; }
  if(!rows.length&&!edit) h+='<tr><td class=rn>1</td><td colspan='+Math.max(1,cols.length)+' style="color:#70668b">no rows</td></tr>';
  h+='</tbody></table></div>';
  // A derived sheet carries its first lines beside how many it holds (the run's record: `lines`): a filtered sheet of
  // 970 lines read as 50, with nothing said (the Accuracy review of U1, 2026-12-15).
  const held=Math.max(rows.length,Number(m.lines)||0);
  if(held>shown.length) h+='<div class=capnote>showing the first '+shown.length+' of '+held+' rows</div>';
  return h;
}
// How many lines a step's sheet holds, where the run's record says (its rows are the first of them); else none said.
function sheetLines(view){ const n=Number(view&&view.lines); return Number.isInteger(n)&&n>=0?n:undefined; }
const KINDLBL={input:'Your data',deriv:'Derived',ref:'Public source',master:'Reference'};
function dispName(s){ let n=s&&s.name||''; if(s&&s.cls==='deriv'&&/(wikipedia|knowledgebase|reference)[_ ]lookup/i.test(n)) n='enriched'; return n; }
// The tab strip is flat, so each sheet's name there must be its own. Steps share names ("combined" in
// every branch of a compound question, two "enriched" lookups): a shared name is followed by its branch
// (the step first, so a cut tab still says what it is), and a name still shared is numbered in order.
// The reasoning tree keeps the short names; its branches already say which is which.
function flatNames(){
  const steps=BOOK.filter(s=>(s.cls==='deriv'||s.cls==='ref')&&!s.result);
  const tally=key=>steps.reduce((m,s)=>m.set(key(s),(m.get(key(s))||0)+1),new Map());
  const plain=tally(dispName);
  const branch=s=>plain.get(dispName(s))>1&&s.sectionLabel?dispName(s)+' · '+s.sectionLabel:dispName(s);
  const named=tally(branch), seen=new Map(), out=new Map();
  steps.forEach(s=>{ const n=branch(s);
    if(named.get(n)>1){ const k=(seen.get(n)||0)+1; seen.set(n,k); out.set(s.id,n+' '+k); } else out.set(s.id,n); });
  return out;
}
function flatName(s,names){ return (names||flatNames()).get(s.id)||dispName(s); }
// The sheet drawn, and drawn again at every step of a running question: where the person had scrolled it to and the cell
// they were on stay, and a cell or a column's name they are typing is left alone until they are done (DRAW_OWED). The
// sheet went back to its top, the keys to nowhere, and what they had typed was gone (2026-12-24).
let DRAWN=null, DRAW_OWED=false;
const typingName=()=>{ const a=document.activeElement; return !!(a&&a.classList&&a.classList.contains('colnameedit')); };
function drawOwed(){ if(DRAW_OWED) renderSheet(); }
function renderSheet(){
  const m=sheetById(ACTIVE);
  DRAW_OWED=!!m&&m.id===DRAWN&&((INEDIT&&!!SEL&&SEL.sid===m.id)||(m._editCol!=null&&typingName()));
  if(DRAW_OWED)return;
  if(!m){ $('sheetcard').innerHTML='<div class=sheetmsg id=sheetmsg>'+(FAILMSG?esc(shared.failureText(FAILMSG)):'<span class=spin></span> '+esc(STATUS))+'</div>'; return; }
  let h='<div class="bandbar band-'+m.cls+'"></div><div class=sheetband>'
    +'<span class="dot '+m.cls+'"></span><span class=snm title="'+esc(m.result?'Result':flatName(m))+'">'+esc(m.result?'Result':flatName(m))+'</span>'
    +'<span class="skind '+m.cls+'">'+(m.result?esc(m.name):KINDLBL[m.cls])+'</span>'
    +srcBadge(m)
    +(m.cls==='master'?'<span class=spacer></span>'
        +((m.saved&&!m.dirty)                                 // saved -> a ⋮ menu (Autofill / Upload / Delete); otherwise the Save button
           ?'<button class="mbtn mdots" aria-label="More actions" onclick="masterMenu(\''+m.id+'\',this,event)">⋮</button>'
           :'<button class="mbtn msave dirty" title="Save it for all your chats" onclick="saveMaster(\''+m.id+'\')">Save</button>'):'')
    +'</div>';
  if(m.cls==='master'){
    h+='<div class=masterhint><span>'+((m.cols||[]).length>1
      ? 'Reference data for <b>'+esc(m.name)+'</b>, used in all your chats.'
      : 'Add a column, then <b>Autofill</b> or <b>Upload</b> to fill it for each <b>'+esc(m.name)+'</b>. It is used in all your chats.')+'</span>';
    if(!(m.saved&&!m.dirty))                                  // unsaved -> inline actions; once saved they move into the ⋮ menu
      h+='<span class=mactions>'
        +'<button class=mlink'+(m._genBusy?' disabled':'')+' onclick="generateMaster(\''+m.id+'\')">'+esc(m._gen||'Autofill')+'</button>'
        +'<button class=mlink onclick="masterUpload(\''+m.id+'\')">Upload</button>'
        +(m.saved?'':'<button class="mlink mclose" aria-label="Remove — move to + Reference" title="Remove from tabs — add it back any time from “+ Reference”" onclick="removeMasterSheet(\''+m.id+'\')">✕</button>')   // D2
        +'</span>';
    h+='</div>';
  }
  h+=srcPanel(m);
  h+=renderGrid(m);
  if(m.result){                                              // E1/B2: ground the answer — link it to the rows it aggregated
    const feeders=(m.inputs||[]).map(name=>BOOK.find(s=>s.viewName===name)).filter(Boolean);
    const fallback=BOOK.filter(s=>s.cls==='deriv'&&!s.result).slice(-1);
    const sources=feeders.length?feeders:fallback;
    if(sources.length){
      const names=flatNames();
      const links=sources.map(src=>'<button class=mlink onclick="pick(\''+src.id+'\')">'+esc(flatName(src,names))+'</button>').join(' + ');
      h+='<div class=resultcap>= built from '+links+'</div>'; }
  }
  const card=$('sheetcard'), was=DRAWN===m.id?card.querySelector('.sheetscroll'):null, at=was&&[was.scrollTop,was.scrollLeft], here=was&&onGrid();
  card.innerHTML=h; DRAWN=m.id;
  const now=at&&card.querySelector('.sheetscroll');
  if(now){ [now.scrollTop,now.scrollLeft]=at; const el=here&&SEL&&cellEl(SEL.sid,SEL.r,SEL.c); if(el)el.focus({preventScroll:true}); }
}
// One split control per sheet: the MAIN segment names the language being read and
// toggles the source panel open/closed; the CARET opens a Python / SQL / Both picker.
// Every option stays ENABLED: each names a source that exists. A disabled option could
// not be chosen at all, and greying one would claim it is unavailable when it is merely
// unexecuted — "· ran" marks the backend(s) that actually produced these rows.
function srcBadge(m){
  const s=sheetSource(m); if(!s.py&&!s.sql) return '';
  const label = s.primary==='both'?'Both':s.primary==='sql'?'SQL':'Python';
  return '<span class=spacer></span><span class=srcsplit>'
    +'<button class="sqlbtn srcmain'+(SRCOPEN?' on':'')+'" aria-expanded="'+(SRCOPEN?'true':'false')+'"'
    +' title="Show or hide this step&#39;s emitted source. This never re-runs the calculation."'
    +' onclick="toggleSrc()">'+label+'</button>'
    +'<button class="sqlbtn srccaret" aria-label="Choose derivation language" aria-haspopup="menu"'
    +' title="Read the derivation as Python, SQL, or both" onclick="srcMenu(this,event)"><svg viewBox="0 0 12 12" aria-hidden=true><path d="M3 4.5l3 3 3-3"></path></svg></button>'
    +'</span>';
}
function srcMenu(btn,ev){
  const m=sheetById(ACTIVE); const s=m&&sheetSource(m); if(!s||(!s.py&&!s.sql)) return;
  const ranTag=l=>(s.ran==='both'||s.ran===l)?' · ran':'';
  const item=(v,label,tag)=>'<button'+(s.primary===v?' class=on':'')
    +' onclick="closePopMenu();pickSrc(\''+v+'\')">'+label+tag+'</button>';
  openPopMenu(btn,
    (s.py?item('py','Python',ranTag('py')):'')
    +(s.sql?item('sql','SQL',ranTag('sql')):'')
    +(s.py&&s.sql?item('both','Both',s.ran==='both'?' · ran':''):''), ev);
}
function srcPanel(m){
  const s=sheetSource(m); if(!s.primary) return '';
  const lang=s.primary;
  const pyBody='<pre class=vpy>'+pyHighlight(dedent(s.py))+'</pre>';
  const sqlBody='<pre class=vsql>'+sqlHighlight(s.sql.trim())+'</pre>';
  const body = lang==='both' ? '<div class=srccap>Python</div>'+pyBody+'<div class=srccap>SQL</div>'+sqlBody
             : lang==='py' ? pyBody : sqlBody;
  let note='';
  if(s.ran==='both'){
    note='<div class="srcnote ok">Python and SQL both ran, and every step matched.</div>';
  } else if(s.ran&&s.ran!==lang){
    const [actual,other]=s.ran==='py'?['Python','SQL']:['SQL','Python'];
    note='<div class=srcnote>'+actual+' made these rows. The '+other+' does the same step and was not run. '
      +'<button class=srclink onclick="verifyRerun()">Run both and compare</button></div>';
  }
  const context=m.sectionLabel
    ? '<div class=srccontext><span>'+esc(m.sectionLabel)+'</span><span class=srcsep>&rsaquo;</span><span>'+esc(m.desc||dispName(m))+'</span></div>'
    : '';
  return '<div class="sqlrow'+(SRCOPEN?' open':'')+'" id=sqlrow>'+context+note+body+'</div>';
}
// Re-asking is the only way to execute the other backend: an analysis revision is immutable,
// and `use` alone never reruns history. Scoped to ONE request so the conversation is not
// silently pinned to a slower backend afterwards.
function verifyRerun(){
  if(!question||!canFollowUp()) return;
  if(!confirm('Run this same calculation with BOTH Python and SQL and compare every step?\n\nIt asks the question again; the rest of the conversation keeps its normal setting.')) return;
  ONESHOT_USE='both';
  archiveTurn(); resetRun(); paint(); startRun();
}
// The main badge segment both opens AND closes the panel; re-render so its
// pressed state and label stay truthful.
function toggleSrc(){ SRCOPEN=!SRCOPEN; renderSheet(); }
function pickSrc(lang){ SRC=(lang==='sql'||lang==='both')?lang:'py'; SRC_PINNED=true; SRCOPEN=true; renderSheet(); }
// ONE floating menu at a time, anchored to its trigger button and kept on-screen;
// a mousedown anywhere outside dismisses it. Shared by the reference sheet's ⋮
// menu, the "+ Reference" popover ('above'), and the source-language caret.
let _popDoc=null;
function openPopMenu(btn, html, ev, place){
  if(ev) ev.stopPropagation(); closePopMenu();
  const el=document.createElement('div'); el.id='popmenu'; el.className='mmenu';
  el.innerHTML=html; document.body.appendChild(el);
  const r=btn.getBoundingClientRect();
  if(place==='above'){ el.style.left=Math.max(8,r.left)+'px'; el.style.top=Math.max(8,r.top-el.offsetHeight-6)+'px'; }
  else { el.style.left=Math.max(8, r.right-el.offsetWidth)+'px'; el.style.top=(r.bottom+4)+'px'; }
  _popDoc=e=>{ if(!el.contains(e.target)) closePopMenu(); };   // click OUTSIDE closes; clicks on a menu item run first
  setTimeout(()=>document.addEventListener('mousedown', _popDoc), 0);
}
function closePopMenu(){
  if(_popDoc){ document.removeEventListener('mousedown', _popDoc); _popDoc=null; }
  const m=document.getElementById('popmenu'); if(m) m.remove();
}
function tabTxt(s,names){ const t=s.result?'Result':flatName(s,names); return t.length>26?t.slice(0,24)+'…':t; }
function renderTabs(){
  // A5: group the strip by pipeline role — Sources · Reference · Steps · Result — so inputs and the answer are never
  // lost among the machine scratch sheets. The zone labels double as a non-color cue for sheet kind (E3).
  const sources=BOOK.filter(s=>s.cls==='input');
  const reference=BOOK.filter(s=>s.cls==='master');
  const result=BOOK.filter(s=>s.result);
  const steps=BOOK.filter(s=>(s.cls==='deriv'||s.cls==='ref')&&!s.result);
  const names=flatNames();
  const tab=s=>'<button class="wtab'+(s.id===ACTIVE?' active':'')+'" onclick="pick(\''+s.id+'\')" title="'+esc((s.result?'Result':flatName(s,names))+(s.cls==='master'&&!s.saved?' — unsaved reference':''))+'"><span class="dot '+s.cls+'"></span>'+esc(tabTxt(s,names))+(s.cls==='master'&&!s.saved?'<span class=unsaveddot title="unsaved" aria-label="unsaved"> •</span>':'')+'</button>';
  const zone=(label,arr,extra)=> (arr.length||extra) ? '<span class=tabzone>'+arr.map(tab).join('')+(extra||'')+'</span>' : '';   // grouped (subtle dividers) but no space-wasting labels
  const suggest = REFCANDS.length ? '<button class="wtab refsuggest" title="'+REFCANDS.length+' reference '+(REFCANDS.length===1?'table':'tables')+' not shown — click to add as a sheet" onclick="refSuggestMenu(this,event)">+ Reference</button>' : '';
  $('tabstrip').innerHTML = zone('Sources',sources) + zone('Reference',reference,suggest) + zone('Steps',steps) + zone('Result',result);
  showTab();
}
function pick(id){ AUTO=false; ACTIVE=id; paint(); }
function pickStep(id){ SRCOPEN=true; pick(id); }
// Google-Sheets-style paging for the tab strip (its native scrollbar is hidden).
function scrollTabs(d){ const t=$('tabstrip'); if(t) t.scrollBy({left:d*220,behavior:'smooth'}); }
// Paging, where the sheets are more than the strip holds: measured on the whole bar, so that hiding the arrows never brings
// them back.
function updateTabArrows(){
  const t=$('tabstrip'), l=$('tabL'), r=$('tabR'); if(!t||!l||!r)return;
  l.hidden=r.hidden=t.scrollWidth<=$('tabsbar').clientWidth;
  l.disabled=t.scrollLeft<=2;
  r.disabled=t.scrollLeft+t.clientWidth>=t.scrollWidth-2;
}
// The tab of the sheet in view stays in sight: as the strip is drawn, once the page's font widens the tabs, and as the
// window or the list of chats narrows the strip.
function showTab(){
  updateTabArrows();
  const a=document.querySelector('.wtab.active'); if(a&&a.scrollIntoView) a.scrollIntoView({inline:'nearest',block:'nearest'});
}

/* ---------------- rendering: the chat rail ---------------- */
// A share of a whole (the engine's unit "percent") reads as a percentage, to two decimals: 0.3 is 30%.
function fmtPercent(v){ const n=Number(v); return Number.isFinite(n)?(Math.round(n*10000)/100).toLocaleString('en-US')+'%':fmt(v,true); }
function resultSummary(){
  const r=(J&&J.result)||null; if(!r||!r.rows||!r.rows.length) return null;
  if(r.rows.length===1&&r.columns&&r.columns.length===1)
    return {k:r.columns[0],v:J.unit==='percent'?fmtPercent(r.rows[0][0]):fmt(r.rows[0][0],true),big:true};
  if(r.rows.length===1) return {k:'result',v:r.columns.map((c,i)=>c+': '+fmt(r.rows[0][i],true)).join('  ·  '),big:false};
  return {k:'result',v:r.rows.length+' rows — see the Result sheet',big:false};
}
// A derivation sheet as a shared rail step (lib/turn-renderer.js): its sentence, lineage and backend.
function railStep(s){ return {viewName:s.viewName||'',name:dispName(s),description:s.desc||dispName(s),inputs:s.inputs||[],sql:s.sql||'',
  sectionId:s.section||'',sectionLabel:s.sectionLabel||'',ran:sheetSource(s).ran}; }
function stepLink(s,index){
  const step=railStep(s);
  step.lineage=shared.stepLineage(step,BOOK.filter(x=>x.cls==='deriv').map(railStep),SHEETS.length===1?(SHEETS[0].name||'your data'):'your data');
  return shared.renderStepLink(step,index,{onclick:"pickStep('"+s.id+"')",attrs:'data-sheet="'+s.id+'"',
    title:'Open the “'+dispName(s)+'” sheet and its emitted source'+(step.lineage?' — built from: '+step.lineage:'')}); }
// The steps of the workbook at the left. The live turn's are its own alone: the sheets of the turn before it stay there,
// stale, until it draws one, and a turn with none ("chennai?" with no Chennai rows) would show that turn's steps.
function derivLinks(live){
  const steps=BOOK.filter(s=>s.cls==='deriv'&&!(live&&s.stale)).map((sheet,index)=>({
    source:sheet,index,label:sheet.desc||dispName(sheet),detail:sheet.desc||'',kind:sheet.op||'',isOutput:!!sheet.result,
    sectionId:sheet.section||'',sectionLabel:sheet.sectionLabel||'',sectionQuestion:sheet.sectionQuestion||'',
    sectionInputs:sheet.sectionInputs||[]}));
  return shared.renderReasoningTree(steps,item=>stepLink(item.source,item.index)); }
function liveAsks(){                                          // what the engine was asked this turn, as it read it
  const asks=CALLS.map(c=>c.read_as||c.question);
  return asks.length||!READ_AS?asks:[READ_AS];
}
// What a turn was read as, and its steps: listed where its workbook is the one at the left, else the name that opens it.
// They are closed until the person opens them, or its workbook by its name (STEPS_OPEN: that turn's key).
let STEPS_OPEN=null;
function reasoningHtml(key,q,read,analysis,live){
  const steps=ownsWorkbook(analysis,live)?derivLinks(live):'', name=analysisHeading(analysis);
  return shared.renderAsks(read,q)+(steps
    ?shared.renderReasoningPanel({titleHtml:name||'Reasoning steps',bodyHtml:steps,open:key===STEPS_OPEN})
    :name?'<div class=turn-analysis>'+name+'</div>':'');
}
// A failure's one way on. To ask again is the same turn's, under its key, so the answer takes the failed turn's place in
// the chat the server keeps (engine/conversations.py TurnStore.record). It reloaded the page, which drew the failure again
// as the answer (2026-12-24).
const SIGNED_OUT=/\bsign in required\b/i;                    // the service's words
function failureAction(){
  if(FAILWAY==='home') return {label:'New chat',attrs:'onclick="newConversation()"'};
  if(FAILWAY==='recalc') return {label:'Recalculate',attrs:'onclick="recalc()"'};
  return FAILWAY==='reload'||SIGNED_OUT.test(FAILMSG)||!question?{label:'Try again',attrs:'onclick="location.reload()"'}
    :shared.askAgainAction(FAILMSG,'onclick="askAgain()"');
}
function askAgain(){
  if(!(FAILMSG||SLOW)||!question)return;
  const key=TURN_KEY; resetRun(); TURN_KEY=key; AGAIN=true; paint(); toEnd(); startRun();
}
// Why a turn's workbook did not open, where its name was pressed: it stood under the last answer, out of sight.
function unopenedNote(key){ return ANALYSIS_ERROR&&ANALYSIS_ERROR.key===key?'<div class=turn-note role=alert>'+esc(ANALYSIS_ERROR.words)+'</div>':''; }
function turnHtml(){                                          // the CURRENT (live) turn's assistant block
  const notes=unopenedNote(TURN_KEY)
    +(SHEETS_NOTE?'<div class=turn-note>'+esc(SHEETS_NOTE)+'</div>':'');
  const unsaved=UNSAVED&&SETTLED&&!SAVE_ERROR?'<div class="turn-note after">'+esc(UNSAVED)+'</div>':'';
  return notes+(FAILMSG?shared.renderFailure(FAILMSG,failureAction()):turnBody()+unsaved);
}
// An answer's mark and its Retry (turn-renderer.js renderCheck): ``index`` is the archived turn's place in CHAT, none
// for the live turn; ``retrying``, its retry is out. The direct path asks no model, so it offers no Retry.
function checkMark(check,index,retrying){
  return shared.renderCheck(check,ORCH?'onclick="retryTurn('+(index==null?'':index)+')"':null,!!retrying,analysisHeading);
}
function archivedTurnHtml(t,index){                           // an earlier turn, from what it keeps
  if(t.failed) return shared.renderFailure(t.reply);
  return unopenedNote(keyOf(t))+(t.note?'<div class=turn-note>'+esc(t.note)+'</div>':'')+shared.renderAssistantTurn({
    reasoningHtml:reasoningHtml(keyOf(t),t.q,t.read||[],t.analysis),reply:t.reply,checkHtml:checkMark(t.check||null,index,t.retrying)});
}
// Retry (engine/retry.py: Gemini 4 Neon writes the query): the turn's question asked again with retry:true, in the
// background. The turn's icon loads, the question box stays open, and the retry's answer takes the turn's place in
// view, wherever the turn is by then (owner, 2026-11-27: "never ever wait for neon to show engine's answer ... the
// icon can change into retry loading"). It runs at once for an answer served very likely wrong (owedRetry), and on a
// click of the mark's Retry.
async function retryTurn(index){
  if(!ORCH)return;
  const held=index==null?null:CHAT[index];
  if(held?(held.retrying||held.failed||!held.q||!held.reply):(!SETTLED||FAILMSG||RETRYING||!CONV))return;
  const key=held?(held.key=held.key||newTurnKey()):TURN_KEY, cid=convId();
  const q=held?held.q:question, was=held?{reply:held.reply,check:held.check,analysis:held.analysis}
    :{reply:CONV,check:CHECK,analysis:TURN_ANALYSIS};
  if(held) held.retrying=true; else RETRYING=true;
  renderRail();
  let retried=null, asked=0, told=false;                      // when the retry was sent; whether its request brought its outcome
  try{
    const token=await window.ensureToken();
    // A retry asks again on the conversation's stored sheets and never sends the page's own: an edit not yet
    // recalculated stays the person's to send. Replaced since, it asks on the store's (storeSource), which the page
    // shows unless it holds such an edit.
    const send=async source=>{ asked=Date.now(); return fetch(CHAT_ENDPOINT,{method:'POST',
      headers:{'content-type':'application/json','Authorization':'Bearer '+token},
      body:JSON.stringify(Object.assign({message:q, history:shared.historyBefore(HISTORY,q,was.reply), retry:true, turnKey:key},
        source, executionRequestFields(null)))}); };
    const last=uploadRecord();
    let response=await send(last&&last.cid===cid&&last.sourceHash?{conversation_id:cid,source_hash:last.sourceHash}
      :await storeSource(token,{adopt:!EDITED}));
    if(response.status===409&&convId()===cid) response=await send(await storeSource(token,{adopt:!EDITED}));
    const j=await response.json().catch(()=>null);
    if(j&&j.reply&&!j.error){ const traces=Array.isArray(j.traces)?j.traces:[], last=traces[traces.length-1];
      retried={reply:j.reply, check:shared.turnCheck(traces), analysis:(last&&last.engine&&last.engine.analysis)||null,
        calls:traces.map(t=>({jobId:t.jobId,question:t.question,read_as:t.read_as}))}; }
    const kept=shared.keptRetry(j);                           // the server keeps a newer retry's answer: the turn's
    if(kept)retried={reply:kept.reply, check:kept.check, analysis:kept.analysis||null,
      calls:Array.isArray(kept.calls)?kept.calls:[]};
    told=!!j&&!!(j.reply||j.error);
  }catch(_){}
  if(!told&&asked&&Date.now()-asked>shared.TRACE_START_MS&&convId()===cid) retried=await keptRetryOf(key,was,cid);
  if(convId()!==cid)return;                                   // another chat is open by now
  const now=shared.revisedTurn(was,retried), at=CHAT.findIndex(t=>t.key===key);
  const book=now.replaced&&!now.withdrawn&&retried.analysis&&retried.analysis.slug?Object.assign({},retried.analysis):null;
  const own=ownsWorkbook(at>=0?CHAT[at].analysis:TURN_ANALYSIS,at<0);   // asked before the answer changes
  if(at>=0){ const t=CHAT[at]; t.retrying=false; t.reply=now.reply; t.check=now.check;
    if(now.replaced){ if(now.withdrawn||book)t.analysis=book; t.read=retried.calls.map(c=>c.read_as||c.question); } }
  else if(TURN_KEY===key&&SETTLED){ RETRYING=false; CHECK=now.check;
    if(now.replaced){ REVISED=true; CONV=REPLY=now.reply; CALLS=retried.calls; if(now.withdrawn||book)TURN_ANALYSIS=book; }
    if(now.withdrawn){ VIEWS=[]; J=null; EXEC=null; STATUS='Done'; } }
  else return;                                                // the turn is gone
  if(now.withdrawn&&own) withdrawReading();
  if(now.replaced){ REVISIONS.push({q:q,was:was.reply,now:now.reply}); HISTORY=revisedTranscript(HISTORY);
    try{ sessionStorage.setItem('pr_orch_history', JSON.stringify(HISTORY)); }catch(_){} }
  renderRail();
  if(SETTLED||FAILMSG) saveConvState();                       // a question still being answered is saved when it ends, whole
  // The workbook at the left follows its answer: the retry's stored analysis opens in place of the first reading's. While
  // another answer's is open it stays, and the turn's name opens the retry's.
  if(book&&own&&await loadAnalysis(book.analysis_id,book.revision)&&TURN_KEY===key){
    const n=BOOK.filter(s=>s.cls==='deriv').length; STATUS=n?answeredStatus(n):'Done'; renderRail(); }
}
// A retry whose request ended without its outcome (Hosting ends a request at 60 s; a written query can take longer) runs
// on, and the server keeps what it found beside the turn. The page called each of them unfinished (2026-12-24). A retry
// like the answer on the screen is the one before it, until the last look.
const RETRY_WAITS=[5000,10000,15000,30000,30000,60000,60000];
async function keptRetryOf(key,was,cid){
  for(let look=0;look<RETRY_WAITS.length;look++){
    await new Promise(done=>setTimeout(done,RETRY_WAITS[look]));
    if(convId()!==cid)return null;
    const read=await serverTurns(cid), turn=read&&Array.isArray(read.turns)?read.turns.find(t=>t&&t.key===key):null, kept=turn&&turn.retry;
    if(kept&&kept.reply&&(kept.reply!==was.reply||look===RETRY_WAITS.length-1))
      return {reply:kept.reply, check:kept.check||null, analysis:kept.analysis||null, calls:Array.isArray(kept.calls)?kept.calls:[]};
  }
  return null;
}
// An answer served very likely wrong is owed its retry (turn-renderer.js owesRetry): asked the moment the turn ends.
function owedRetry(){
  if(ORCH&&SETTLED&&!FAILMSG&&!RETRYING&&!REVISED&&!OWED&&shared.owesRetry(CHECK)){ OWED=true; retryTurn(); }
}
// The live turn: its answer with its steps and its mark, the reply as it is written, or what it is doing now. A step still
// being drawn is on the sheet at the left, so an orchestrated turn shows one line until the answer comes.
function turnBody(){
  if(CONV) return shared.renderAssistantTurn({reasoningHtml:ORCH?reasoningHtml(TURN_KEY,question,liveAsks(),TURN_ANALYSIS,true):'',reply:CONV,checkHtml:SETTLED?checkMark(CHECK,null,RETRYING):'',
    afterHtml:(!ORCH&&PRESENT?derivLinks(true):'')+(CONVPROP?'<button type=button class=turn-action onclick="runProposed()">Run “'+esc(CONVPROP)+'”</button>':'')});
  if(CONVPENDING) return shared.renderStatus(STATUS);
  // LIVE PROSE: an orchestrated turn streams its growing reply onto the turn's RTDB `reply` node (coalesced full-state
  // writes); settle() then swaps in the authoritative CONV text. The reply is the engine's answer, and its mark (CHECK,
  // streamed on the call's trace) is on screen with it.
  if(!SETTLED&&ORCH) return REPLY?shared.renderAnswer(REPLY,shared.renderCheck(CHECK,null,false,analysisHeading))
    :SLOW?shared.renderStatus('This is taking longer than usual…')+'<button type=button class=turn-action onclick="askAgain()">Ask again</button>'
    :shared.renderStatus(STATUS);
  if(ORCH) return STATUS?shared.renderStatus(STATUS):'';         // its saved workbook is being opened
  const looked=ORCH?'':BOOK.filter(s=>s.cls==='ref').map(s=>'<button type=button class=steplink data-sheet="'+s.id+'" onclick="pick(\''+s.id+'\')">'
    +'<span class=stx>Looked up '+esc(s.name)+'</span></button>').join('')+derivLinks(true);
  if(!SETTLED) return shared.renderStatus(STATUS)+looked;
  const result=resultSummary();
  return '<div class=statusline>&#10003; '+esc(STATUS)+'</div>'+looked
    +(result?'<div class=resultline><div class=rk>'+esc(result.k)+'</div><div class="rv'+(result.big?'':' small')+'">'+esc(result.v)+'</div></div>':'');
}
function turnReply(){                                         // the current turn's plain answer text (for the persisted snapshot)
  if(CONV) return CONV;
  const rs=resultSummary(); return rs?(rs.k==='result'?rs.v:rs.k+': '+rs.v):'';
}
function archiveTurn(){                                       // freeze the turn; its immutable workbook link remains usable
  // A failed turn keeps the words its page showed, as the server keeps it (orchestrator/server.py _failed_turn).
  CHAT.push({q:question, reply:FAILMSG?String(FAILMSG):turnReply()||answeredStatus(BOOK.filter(s=>s.cls==='deriv').length), failed:!!FAILMSG,
             analysis:TURN_ANALYSIS?Object.assign({},TURN_ANALYSIS):null, check:CHECK, read:liveAsks(), note:FAILMSG?null:SHEETS_NOTE,
             key:TURN_KEY, retrying:!FAILMSG&&!!CONV&&RETRYING});   // a retry still out finds the turn by its key
}
// An analysis belongs to one open conversation. The drawer can change it during either await.
function analysisRequest(){
  const cid=convId(),route=location.pathname+location.search,open=conversationLoad,run=RUN,load=++ANALYSIS_LOAD;
  const current=()=>run===RUN&&load===ANALYSIS_LOAD&&open===conversationLoad&&cid===convId()
    &&!linkUnopened()&&route===location.pathname+location.search;
  return {cid,current};
}
// A stored conversation with no render snapshot is a read. Never resubmit its prompt.
// The existing engine catalog is ordered by last update, oldest first (list_analyses).
async function recoverStoredAnalysis(){
  const {cid,current}=analysisRequest();
  const unavailable='No saved workbook could be opened. Your question was not run again.';
  recoveringAnalysis=true; STATUS='Opening this chat…'; renderRail();
  try{
    if(!SHEETS.length){fail('The saved sheets are unavailable. Your question was not run again.',{way:'home'});return;}
    const token=await window.ensureToken();
    if(!current())return;
    const response=await fetch(API_BASE+'/api/analyses?conversation_id='+encodeURIComponent(cid),
      {headers:{Authorization:'Bearer '+token}});
    if(!current())return;
    if(!response.ok)throw new Error('catalog unavailable');
    const data=await response.json();
    if(!current())return;
    const latest=Array.isArray(data&&data.analyses)&&data.analyses.at(-1);
    if(Array.isArray(data&&data.analyses)&&!data.analyses.length){
      // Never answered: its question waits in the box, unsent; nothing is asked without them, nothing retyped.
      const box=$('chatq'), asked=getQ();
      if(box&&!box.value&&asked)box.value=asked;
      fail(unavailable,{way:'reload'});return;
    }
    if(!latest||latest.stale||!/^a_[0-9a-f]{32}$/.test(latest.analysis_id)
        ||!Number.isInteger(latest.revision)||latest.revision<1||latest.revision>1000000){
      fail(unavailable,{way:'reload'});return;
    }
    HISTORY=[];SETTLED=true;DONE=true;STATUS='';
    await loadAnalysis(latest.analysis_id,latest.revision,{focusTurn:true,persist:false,recovering:true});
  }catch(_){if(current())fail(unavailable,{way:'reload'});}
  finally{recoveringAnalysis=false; if(!linkUnopened()&&cid===convId())renderRail();}
}
async function loadAnalysis(analysisId,revision,options){
  if(!(SETTLED||FAILMSG)||!convId()||!/^a_[0-9a-f]{32}$/.test(String(analysisId))
      ||!Number.isInteger(Number(revision))||Number(revision)<1||Number(revision)>1000000)return false;
  options=options||{};
  const oldStatus=STATUS,{cid,current}=analysisRequest();
  if(!current())return false;
  const wanted={analysis_id:analysisId,revision:Number(revision)}, turn=turnOf(wanted);
  const known=[TURN_ANALYSIS].concat(CHAT.map(turn=>turn.analysis)).find(item=>item&&item.analysis_id===analysisId);
  const opening=OPENING=analysisId+':'+revision;
  ANALYSIS_ERROR=null; STATUS='Opening '+analysisName(known)+'…'; renderRail();
  if(options.focusTurn&&turn)putTurn(turn,parseFloat(getComputedStyle($('rail')).paddingTop));   // where a chat's first turn stands
  try{
    const token=await window.ensureToken();
    if(!current())return false;
    const params='conversation_id='+encodeURIComponent(cid)+'&analysis_id='+encodeURIComponent(analysisId)
      +'&revision='+encodeURIComponent(revision);
    const response=await fetch(API_BASE+'/api/analysis?'+params,{headers:{Authorization:'Bearer '+token}});
    const payload=await response.json().catch(()=>null);
    if(!current())return false;
    if(!response.ok||!payload||!payload.response)throw new Error((payload&&payload.error)||'analysis unavailable');
    const answer=RESULT_WIRE.decode(payload.response), descriptor=payload.analysis||answer.analysis;
    if(!sameAnalysis(descriptor,wanted)||(answer.analysis&&!sameAnalysis(answer.analysis,wanted))||
        (payload.conversation_id&&payload.conversation_id!==cid)||(options.recovering&&descriptor.stale))
      throw new Error('different or stale analysis');
    if(Array.isArray(answer.views))answer.views=answer.views.map(v=>RESULT_WIRE.table(v));
    if(answer.result)answer.result=RESULT_WIRE.table(answer.result);
    const execution=noteExecution(answer.execution);
    BOOK=BOOK.filter(s=>s.cls==='input'||s.cls==='master');
    VIEWS=[]; RESOLVES=[]; J=answer;
    (answer.views||[]).forEach((view,index)=>{
      const item=Object.assign({},view,{execution:normalizedExecution(view.execution||execution)}); VIEWS.push(item);
      BOOK.push({id:'av_'+String(analysisId).slice(2,10)+'_'+revision+'_'+index, cls:'deriv',
        name:stepLabel(item), desc:stepDesc(item), cols:item.columns||[], rows:item.rows||[],
        sql:item.sql||'', python:item.python||'', execution:item.execution,columnProvenance:item.column_provenance||[],
        viewName:item.name||'',op:item.op||'',inputs:item.inputs||[],section:item.section||null,sectionLabel:item.section_label||'',
        sectionQuestion:item.section_question||'',sectionInputs:item.section_inputs||[],isOutput:!!item.is_output,
        logicalName:item.logical_name||'',computes:item.computes||'',lines:sheetLines(item)});
    });
    if(!VIEWS.length&&answer.sql&&answer.result){
      const result=answer.result;
      const view={name:'result',op:/\b(sum|count|avg|min|max)\s*\(/i.test(answer.sql)?'group_agg':'select',
        columns:result.columns||[],rows:result.rows||[],sql:answer.sql,column_provenance:result.column_provenance||[]};
      view.execution=execution; VIEWS.push(view);
      BOOK.push({id:'av_'+String(analysisId).slice(2,10)+'_'+revision+'_0',cls:'deriv',name:stepLabel(view),
        desc:stepDesc(view),cols:view.columns,rows:view.rows,sql:view.sql,python:view.python||'',execution,
        columnProvenance:view.column_provenance,viewName:view.name||'',op:view.op||'',inputs:view.inputs||[],isOutput:true});
    }
    const derivs=BOOK.filter(s=>s.cls==='deriv');
    const output=derivs.find(s=>s.isOutput)||derivs[derivs.length-1];
    if(output){
      if(answer.result){ output.cols=answer.result.columns||output.cols; output.rows=answer.result.rows||output.rows;
        output.columnProvenance=answer.result.column_provenance||output.columnProvenance||[]; }
      output.result=true; ACTIVE=output.id;
    } else ACTIVE=(BOOK.find(s=>s.cls==='input')||BOOK[0]||{}).id||null;
    VIEWED_ANALYSIS=Object.assign({},descriptor); ANALYSIS_ERROR=null;
    // What the question was read as is kept with its workbook, not with the turn the server keeps.
    const read=answer.read_as?[String(answer.read_as)]:[], held=CHAT.find(t=>sameAnalysis(t.analysis,descriptor));
    if(held&&!(held.read&&held.read.length))held.read=read;
    if(sameAnalysis(TURN_ANALYSIS,descriptor)&&!liveAsks().length)CALLS=read.map(question=>({question}));
    if(options.focusTurn&&!turn){                             // a chat whose turns were not kept: this answer alone
      const linked=payload.turn&&typeof payload.turn==='object'?payload.turn:{};
      const linkedQuestion=String(linked.question||payload.question||answer.question||'').trim();
      const summary=resultSummary();
      const linkedReply=String(linked.reply||'').trim()||(summary
        ? (summary.k==='result'?summary.v:(summary.k+': '+summary.v))
        : 'This analysis is shown in the workbook.');
      CHAT=[]; question=linkedQuestion||question; TURN_ANALYSIS=Object.assign({},descriptor);
      TURN_KEY=newTurnKey(); RETRYING=false; REVISED=false; OWED=true;   // another turn is on screen: no retry still out is its, and opened again it is not retried by itself
      CHECK=answer.check||null; CALLS=read.map(question=>({question})); CONV=linkedReply; setHeaderTitle(question);
    }
    if(options.steps||options.focusTurn)STEPS_OPEN=turn||TURN_KEY;
    AUTO=false; STATUS=oldStatus; OPENING='';
    if(options.recovering) SHEETS_NOTE='This is the latest saved workbook. The chat’s earlier answers could not be restored.';
    // Its steps unfold under its answer, and another's fold: the answer opened stays where the person sees it.
    const top=turn&&turnTop(turn); paint(); if(turn)putTurn(turn,top);
    if(options.persist!==false)saveConvState();return true;
  }catch(error){
    if(!current())return false;
    if(options.recovering){fail('The saved workbook could not be opened. Your question was not run again.',{way:'reload'});return false;}
    STATUS=oldStatus; ANALYSIS_ERROR={key:turn||TURN_KEY,words:'Could not open that workbook. Please try again.'}; renderRail();
    console.error('analysis load failed',error&&error.name||'Error');
    return false;
  }finally{ if(OPENING===opening){ OPENING=''; markOpened(); } }
}
let THREAD=null;                                              // the chat on screen (turn-renderer.js createThread)
function toEnd(){ if(THREAD)THREAD.toEnd(); }
// A turn of the chat by its key (one saved before turns had keys is its own), the last turn that names an analysis (its
// answer's, or in its mark that of the answer a retry replaced), and where a turn stands below the top of the rail.
const keyOf=t=>t.key||t;
const namesAnalysis=(analysis,own,check)=>sameAnalysis(analysis,own)||sameAnalysis(analysis,check&&check.first&&check.first.analysis);
function turnOf(analysis){
  if(namesAnalysis(analysis,TURN_ANALYSIS,CHECK))return TURN_KEY;
  const held=CHAT.slice().reverse().find(t=>!t.failed&&namesAnalysis(analysis,t.analysis,t.check)); return held?keyOf(held):null;
}
function turnTop(key){
  const at=CHAT.findIndex(t=>keyOf(t)===key);
  return $('thread').children[at<0?CHAT.length:at].getBoundingClientRect().top-$('rail').getBoundingClientRect().top;
}
function putTurn(key,top){ $('rail').scrollTop+=turnTop(key)-top; }
function renderRail(){
  const box=$('thread');
  if(box){
    THREAD=THREAD||shared.createThread(box,$('rail'));
    const parts=CHAT.map((t,index)=>({key:keyOf(t),html:shared.renderTurn({question:t.q,assistantHtml:archivedTurnHtml(t,index)})}));
    if(!awaitsQuestion()) parts.push({key:TURN_KEY,html:question?shared.renderTurn({question,assistantHtml:turnHtml()})
      :'<div class=turn-pair><div class="turn ai">'+turnHtml()+'</div></div>'});   // a page holding no conversation asks nothing
    if(SAVE_ERROR) parts.push({key:'save',html:shared.renderFailure(SAVE_ERROR,{label:'Save again',attrs:'onclick="saveAgain()"'})});
    THREAD.draw(parts); markOpened();
  }
  // A follow-up needs the conversation_id (arrives with the response), so a NEW conversation keeps send
  // disabled until it lands — otherwise the follow-up would POST conversation_id:null and orphan into a fresh
  // server conversation (splitting the thread + never updating the /reason/<id> URL). ORCH is NOT exempt:
  // its history is client-side, but server-side grouping + the shareable URL still need the id threaded.
  const btn=$('chatsend'); if(btn) btn.disabled=!canFollowUp();
}
// Which sheet is open, and which workbook, is marked on what is drawn, not written into the turns: opening a sheet changes
// no turn, so the chat stays where the person was reading. Every click on a step took them to the end of it (2026-12-24).
function markOpened(){
  const viewed=VIEWED_ANALYSIS?VIEWED_ANALYSIS.analysis_id+':'+VIEWED_ANALYSIS.revision:'';
  $('thread').querySelectorAll('[data-sheet],[data-analysis]').forEach(link=>{
    const on=link.dataset.sheet?link.dataset.sheet===ACTIVE:link.dataset.analysis===viewed;
    link.classList.toggle('on',on);
    if(on) link.setAttribute('aria-current','true'); else link.removeAttribute('aria-current');
    if(link.dataset.analysis){ link.disabled=!SETTLED&&!FAILMSG;   // a running question's steps are being drawn there
      link.setAttribute('aria-busy',String(link.dataset.analysis===OPENING)); } });
}
function writeSourceInfo(info){try{sessionStorage.setItem(SS.SOURCE_INFO,JSON.stringify(Object.assign({},info,{cid:convId()})));}catch(_){}}
function sourceStatusInfo(){const info=typeof currentSourceInfo==='function'?currentSourceInfo():{};if(!info.kind&&typeof sourceKind==='function')info.kind=sourceKind(SHEETS);return info;}
// The line above the chat, there only when it has something to say: the sheets changed after the answer on screen, or
// their recalculation failed. Its button recalculates. A failure that offers Recalculate itself needs no second one.
function renderSourceStatus(){
  const line=$('railhead'),button=$('syncstate');if(!line||!button)return;
  const state=SOURCE_RECALC_ERROR?'error':RECALCULATING||(!SETTLED&&!FAILMSG)?'checking':EDITED||sourceStatusInfo().stale?'stale':'current';
  button.className='turn-action syncstate '+state;
  // a page holding no conversation has no answer to recalculate
  line.hidden=button.hidden=linkUnopened()||(!!FAILMSG&&FAILWAY==='recalc')||!(state==='stale'||state==='error');
  $('syncnote').textContent=state==='error'?'The recalculation failed.':'The data changed after this answer.';
  button.onclick=recalc;
}
function markSourceAnswerCurrent(){const info=sourceStatusInfo();info.stale=false;writeSourceInfo(info);EDITED=false;RECALCULATING=false;SOURCE_RECALC_ERROR=false;}
function paint(){ renderTabs(); renderSheet(); renderRail(); renderSourceStatus(); }
const SHEETS_KEPT_CHANGING='The sheets changed again while this was asked (in another tab, on another device or in the sidebar). Ask again to answer on the latest sheets.';
function fail(m,options){ unsentInputs(); FAILMSG=String(m||'something went wrong'); FAILWAY=(options&&options.way)||''; STATUS='failed'; SLOW=false;
  const kept=runningQuestion(); if(kept&&kept.key===TURN_KEY) keepRunning(kept.id,{failed:FAILMSG,way:FAILWAY});   // a reload says so too
  // One whose reason is that it has to be worded another way is in the empty question box as well, to be reworded.
  const box=$('chatq'); if(box&&!box.value&&!FAILWAY&&!shared.askAgainAction(FAILMSG,'')) box.value=question||'';
  if(RECALCULATING){RECALCULATING=false;SOURCE_RECALC_ERROR=true;}paint(); }

/* ---------------- the run (streaming + fallbacks) ---------------- */
const ENDPOINT=API_BASE+WB.endpoint;
function seedInputs(){
  SHEETS.forEach((s,i)=>addSheet({id:'in'+i, cls:'input', si:i, name:s.name, ...inputOf(s)}));
  stampBaseline();                                            // pristine baseline -> undo back to it clears the Recalculate nag
  ACTIVE=BOOK.length?BOOK[0].id:null; paint();
}
// The input sheets drawn again from SHEETS, now the store's (workbook-conversations.js storeSource): in place, the
// workbook's other sheets kept, the store's values the new baseline.
function adoptStoredInputs(){
  const others=BOOK.filter(s=>s.cls!=='input');
  const inputs=SHEETS.map((s,i)=>Object.assign(BOOK.find(b=>b.cls==='input'&&b.si===i)||{id:'in'+i, cls:'input', si:i}, {name:s.name, ...inputOf(s)}));
  BOOK=inputs.concat(others);
  // Each step back holds the whole sheet it was made on: undone here, it put this tab's older sheet over the other's
  // edit, and the next question sent it (2026-12-24).
  const kept=steps=>steps.filter(step=>others.some(s=>s.id===step.sid));
  UNDO=kept(UNDO); REDO=kept(REDO);
  if(!BOOK.some(s=>s.id===ACTIVE)) ACTIVE=BOOK.length?BOOK[0].id:null;
  EDITED=false; stampBaseline(); dropInputEdits(); EDIT_BASE=null; paint();
}
/* ---- editable sheets: a proper TWO-MODE spreadsheet (Excel / Google Sheets model). A cell is either
   SELECTED (navigate mode — arrows move; Shift+arrows/drag/Shift+click extend a multi-cell range;
   a typed char overwrites; Enter/F2/double-click edits; Delete clears the range; Ctrl+C/X/V copy/cut/
   paste ranges; Ctrl+D/R fill down/right; Ctrl+A select all; Ctrl+Z/Y undo/redo) or in EDIT mode
   (caret in the cell — Enter/Tab commit + move, Escape cancels). Input sheets ("what-if" -> Recalculate)
   + master data are editable; the rest read-only. */
// A cell as drawn, found by its place: searching the page for each cell of a selection froze the tab for ten seconds at
// 2,000 rows (Ctrl+A, 2026-12-24). A sheet draws its first MAX_RENDER_ROWS lines.
function cellEl(sid,r,c){ const body=document.querySelector('#sheetcard table.wb tbody'), row=body&&body.rows[r], el=row&&row.cells[c+1];
  return el&&el.dataset.sid===sid?el:null; }
const onGrid=()=>{ const a=document.activeElement; return !!(a&&a.classList&&a.classList.contains('wbc')); };   // the keyboard and the clipboard are the grid's
function editable(sh){ return !!sh&&(sh.cls==='input'||sh.cls==='master')&&!embedded(); }
function sheetEditable(sid){ return editable(BOOK.find(s=>s.id===sid)); }   // read-only sheets navigate + copy, but never edit
function markDirtySheet(sh){ if(!sh)return; if(sh.cls==='input'){ sh._edited=null; if(!EDITED){ EDITED=true; renderSourceStatus(); } keepInputEdits(); } else if(sh.cls==='master'){
  sh.dirty=true; const b=document.querySelector('.msave'); if(b)b.classList.add('dirty'); saveConvState(); } }
function lastDataRow(sh){ return Math.max(0,(sh.rows||[]).length-1); }   // ranges/fills stop here; the trailing "new record" row is never multi-selected
function cellVal(sh,r,c){ return (sh.rows[r]&&sh.rows[r][c]!=null)?sh.rows[r][c]:''; }
// The Recalculate bar reflects whether input data differs from what was last computed. refreshDirty recomputes it after
// every edit, undo and redo, so returning to the pristine baseline clears the nag: typed back as well as undone, since a
// reload keeps the edit and not its undo history (restoreInputEdits). Returns whether it could compare. Each input sheet
// keeps whether it differs from its baseline (`_edited`, null until compared): a forward edit draws at once with the
// sign and leaves its sheet to be compared in idle time beside the kept record's write (settleDirty), as an undo or a
// restore compares them all; comparing every sheet on each edit cost 71 ms an edit on a 23 MB sheet (TripAdvisor). A
// question, a run and a Recalculate settle the comparison first, so whether they carry an edit is exact. An edit
// is the page's own fact (EDITED), never written into the store's word on the answer (the source record's `stale`,
// workbook-conversations.js storeSaysStale): an edit wrote stale there, and its undo left "Answer is stale" (the
// thirteenth outside review, 2026-12-17).
function inputSig(sh){ return JSON.stringify([sh.cols||[], sh.rows||[]]); }   // boundary-unambiguous signature for the dirty check
function stampBaseline(){ BOOK.forEach(s=>{ if(s.cls==='input'){ s._base=inputSig(s); s._edited=false; } }); }
function settleDirty(){ const inputs=BOOK.filter(s=>s.cls==='input'); if(!inputs.length||!inputs.every(s=>s._base!=null))return false;
  inputs.forEach(s=>{ if(s._edited==null) s._edited=inputSig(s)!==s._base; });
  const was=EDITED; EDITED=inputs.some(s=>s._edited); if(EDITED!==was) renderSourceStatus(); return true; }
function refreshDirty(){ const inputs=BOOK.filter(s=>s.cls==='input'); if(!inputs.length||!inputs.every(s=>s._base!=null))return false;
  inputs.forEach(s=>{ s._edited=null; }); settleDirty(); renderSourceStatus(); keepInputEdits(); return true; }
// An input edit not yet recalculated is the person's, and outlives a reload of the page: the edited sheets are kept for
// this conversation (SHEET_HANDOFF under inputEditsName, beside the sheets the conversation stores under SS.TABLES), and a
// reload draws them over the stored ones with "Answer is stale. Recalculate" (restoreInputEdits). A reload drew the
// stored sheets and the edit was gone, with no word of it (the review, 2026-12-17). Undone to the stored values, the
// record goes; a turn that sends the edit keeps it until the store has taken it (acceptedInputs): an upload that failed
// left the edit on the page as sent, its record already gone, and a reload lost it (2026-12-20). Each conversation of
// this tab keeps its own record, named by its account and conversation: another account's or conversation's edit never
// shows, opening another conversation leaves this one's in place for when it is opened again (the one record of before
// went when another conversation opened, with no word), and New chat and sign-out drop every record (shared.js
// forgetInputEdits). Only the edited sheets are written, after the edit is drawn, in idle time and one write after
// another, and at once when the page is left (pagehide): a reload just after an edit, or just after its undo, found the
// record before it. A write the tab's storage refuses drops the record, so a reload never draws an older edit, and a
// sheet is written whole or not at all (SHEET_HANDOFF.put).
// Capture the conversation when editing. The drawer can switch conversations before a
// delayed save or undo runs. Reject writes from a previous account or before New chat
// cleared the tab's records (INPUT_EDITS_DROPPED).
let editKeepTimer=null, editKeepOwed=null, editWrite=Promise.resolve();
// An input sheet as the page draws it: its rows, the line of the sheet's text each is (`lines`), and the sheet they came
// `from`. editedSheet writes the rows back as {data, import}, and what the engine reads a table by goes with the edit
// (engine/tables.py table_grid): the blank lines that set its blocks apart, how far a label is indented, the lines over
// its header, what its number formats show beside its numbers, and which row of the file each row is. Written from the rows alone, the blank lines were gone at the first
// cell typed, and with a row added or deleted the record no longer fitted: every question after it was refused ("table
// import row map does not match its CSV rows", 2026-12-24).
function inputOf(sheet){ const {cols,rows,lines}=parseCSV(sheet.data); return {cols,rows,lines,from:{lines:lines.slice(),import:sheet.import}}; }
function editedSheet(s){
  const {lines:were,import:record}=s.from, map=(record&&record.sourceRows&&record.sourceRows.ranges)||[], levels=(record&&record.indentLevels)||[];
  const shown=((record&&record.besideNumbers)||[]).map(([column,before,after,runs])=>({runs,at:0,kept:[column,before,after,[]]}));
  const blank=s.cols.map(()=>'').join(','), out=[s.cols.map(csvCell).join(',')], ranges=[], indentLevels=[];
  let line=0, row=0, run=0, level=0, count=0, typed=false;
  s.rows.forEach((cells,i)=>{
    const at=s.lines[i], known=at!==undefined;                // a row typed here is no line of the sheet, and stands under all that are
    if(known){ for(;line<at;line++){ if(were[row]===line)row++; else out.push(blank); } line=at+1; row++; }   // a deleted row's line goes, a blank one stays
    if(!cells.some(v=>v!=null&&String(v).trim()!=='')){ out.push(blank); return; }
    const place=out.length-1; out.push(cells.map(csvCell).join(','));
    if(known&&map.length){
      while(run+1<map.length&&map[run+1][0]<row)run++;
      const source=map[run][1]+row-1-map[run][0], last=ranges[ranges.length-1];
      if(last&&last[1]+last[2]===source)last[2]++; else ranges.push([count,source,1]);
    }
    if(known){
      while(level<levels.length&&levels[level][0]+levels[level][2]<=at)level++;
      if(level<levels.length&&levels[level][0]<=at){ const by=levels[level][1], last=indentLevels[indentLevels.length-1];
        if(last&&last[1]===by&&last[0]+last[2]===place)last[2]++; else indentLevels.push([place,by,1]); }
      for(const one of shown){
        while(one.at<one.runs.length&&one.runs[one.at][0]+one.runs[one.at][1]<=at)one.at++;
        if(one.at===one.runs.length||one.runs[one.at][0]>at)continue;
        const runs=one.kept[3], last=runs[runs.length-1];
        if(last&&last[0]+last[1]===place)last[1]++; else runs.push([place,1]);
      }
    }
    typed=typed||!known; count++;
  });
  while(out.length>1&&out[out.length-1]===blank)out.pop();
  const data=out.join('\n'); if(!record)return {data,import:record};
  const {sourceRows,sourceRange,indentLevels:_were,besideNumbers:_of,...kept}=record;
  const besideNumbers=shown.map(one=>one.kept).filter(([,,,runs])=>runs.length);
  // The place of its rows on the file's sheet: none is named once a row or a column stands here that the file has not.
  const placed=sourceRows&&!typed&&s.cols.length===record.columnBindings.length?{sourceRange,sourceRows:{encoding:'ranges',count,ranges}}:{};
  return {data,import:{...kept,...placed,...(indentLevels.length?{indentLevels}:{}),...(besideNumbers.length?{besideNumbers}:{}),dataRows:count}};
}
function editOwner(){ const of=editsOf(convId()); return of?{of,dropped:INPUT_EDITS_DROPPED}:null; }
function keepInputEdits(){ clearTimeout(editKeepTimer); editKeepOwed=editKeepOwed||editOwner();
  editKeepTimer=setTimeout(()=>(window.requestIdleCallback||(work=>setTimeout(work,0)))(()=>{ if(editKeepOwed){ settleDirty(); storeInputEdits(); } },{timeout:1000}),300); }
if(typeof window.addEventListener==='function')window.addEventListener('pagehide',()=>{ if(editKeepOwed){ settleDirty(); storeInputEdits(); } });
function editsOf(cid){ return window.__uid&&cid?window.__uid+' '+cid:''; }
function storeInputEdits(){
  const owner=editKeepOwed||editOwner(); editKeepOwed=null;
  if(!owner)return;
  const of=owner.of, cid=of.slice(of.indexOf(' ')+1);
  const mine=()=>owner.dropped===INPUT_EDITS_DROPPED&&!!window.__uid&&of.startsWith(window.__uid+' ');
  const sending=()=>!!UNSENT&&UNSENT.cid===cid;                // the edit is on its way to the store: its record stays
  if(!mine())return;
  if(!EDITED){ if(!sending()){ clearTimeout(editKeepTimer); forgetInputEdits(of); } return; }
  const edited=BOOK.filter(s=>s.cls==='input'&&s._edited&&s.si!=null&&SHEETS[s.si]).map(s=>({si:s.si,name:storedName(s.si),...editedSheet(s)}));
  editWrite=editWrite.then(()=>SHEET_HANDOFF.put(inputEditsName(of),edited,{current:()=>(EDITED||sending())&&mine()}))
    .catch(()=>forgetInputEdits(of));
}
function dropInputEdits(){ clearTimeout(editKeepTimer); editKeepOwed=null; const of=editsOf(convId()); if(of)forgetInputEdits(of); }
function heldInputEdits(cid){
  try{ const of=editsOf(cid), name=of&&inputEditsName(of);
    return !!of&&(!!sessionStorage.getItem(name)||SHEET_HANDOFF.waiting(name)||sessionStorage.getItem(SS.EDITS_OF)===of); }
  catch(_){ return false; }
}
async function restoreInputEdits(){
  const cid=convId(), of=editsOf(cid);
  if(!of)return;
  await tidyInputEdits(of);
  if(!heldInputEdits(cid))return;                               // another conversation's record stays its own
  const kept=await SHEET_HANDOFF.get(inputEditsName(of)).catch(()=>null);
  if(!Array.isArray(kept)||convId()!==cid)return;
  kept.forEach(k=>{ const si=keptSheet(k), sh=si<0?null:BOOK.find(s=>s.cls==='input'&&s.si===si);
    if(sh&&typeof k.data==='string')Object.assign(sh,inputOf(k)); });
  refreshDirty(); paint();
}
// Records this tab holds that are not this account's go: another account's edit is never drawn. The one record a page
// from before 2026-12-20 kept (SS.EDITS, named by SS.EDITS_OF) becomes its conversation's own when that conversation
// opens: a tab open across the release would otherwise lose an edit it holds (DECISIONS.md: removed after 2027-01-20).
async function tidyInputEdits(of){
  const mine=window.__uid+' ', foreign=[];
  let owner=null;
  try{
    owner=sessionStorage.getItem(SS.EDITS_OF);
    for(let i=0;i<sessionStorage.length;i++){ const key=sessionStorage.key(i)||'', name=key.replace(/:idb$/,'');
      if(name.startsWith(SS.EDITS+' ')&&!name.slice(SS.EDITS.length+1).startsWith(mine))foreign.push(name); }
  }catch(_){ return; }
  await Promise.all([...new Set(foreign)].map(name=>SHEET_HANDOFF.clear(name).catch(()=>{})));
  if(!owner||(owner.startsWith(mine)&&owner!==of))return;      // the old record of another conversation of this account waits for it
  if(owner===of){ const kept=await SHEET_HANDOFF.get(SS.EDITS).catch(()=>null);
    if(Array.isArray(kept)&&!await SHEET_HANDOFF.put(inputEditsName(of),kept).catch(()=>false))return; }
  try{ sessionStorage.removeItem(SS.EDITS_OF); }catch(_){}
  await SHEET_HANDOFF.clear(SS.EDITS).catch(()=>{});
}
// The sheet a kept edit was made on is the one of its name in the store: the conversation's sheets can come back in
// another order (the sidebar sends the tab in view first, and reopening the chat from the drawer draws the store's copy),
// and an edit is never drawn on another sheet. The edit of a sheet moved since was dropped, and the person's edit with it.
function keptSheet(k){
  if(SHEETS[k.si]&&storedName(k.si)===k.name)return k.si;
  const named=SHEETS.map((s,i)=>storedName(i)===k.name?i:-1).filter(i=>i>=0);
  return named.length===1?named[0]:-1;
}
function selRect(){ if(!SEL)return null; const a=(ANCH&&ANCH.sid===SEL.sid)?ANCH:SEL;   // the normalized selection rectangle on SEL's sheet
  return {sid:SEL.sid, r0:Math.min(SEL.r,a.r), r1:Math.max(SEL.r,a.r), c0:Math.min(SEL.c,a.c), c1:Math.max(SEL.c,a.c)}; }
function applySelHi(){                                        // repaint the highlight in place (no full re-render) — for fast arrow/drag select
  document.querySelectorAll('#sheetcard td.wbc.sel,#sheetcard td.wbc.insel').forEach(x=>x.classList.remove('sel','insel'));
  if(!SEL)return; const rc=selRect();
  for(let r=rc.r0;r<=rc.r1&&r<MAX_RENDER_ROWS;r++)for(let c=rc.c0;c<=rc.c1;c++){ const el=cellEl(rc.sid,r,c); if(el) el.classList.add((r===SEL.r&&c===SEL.c)?'sel':'insel'); }
}
function focusActive(){ if(!SEL)return; const el=cellEl(SEL.sid,SEL.r,SEL.c); if(el){ el.focus({preventScroll:true}); el.scrollIntoView({block:'nearest',inline:'nearest'}); } }
function selCell(sid,r,c,extend){                            // set the ACTIVE cell (navigate mode); extend=true keeps the anchor -> a range
  commitEdit();
  const sh=BOOK.find(s=>s.id===sid); if(!sh)return; const nc=(sh.cols||[]).length; if(nc===0)return;
  const editable=(sh.cls==='input'||sh.cls==='master');
  if(c<0)c=0; if(c>=nc)c=nc-1; r=Math.max(0,Math.min(r,MAX_RENDER_ROWS-1));   // a cell that is drawn: past the last of them the keys went nowhere
  AUTO=false;                                                // the person is at work on this sheet: an answer's steps no longer take its place
  if(!editable){ const maxr=lastDataRow(sh); if(r>maxr)r=maxr; }   // read-only: never move past (or grow) the existing data
  if(extend&&SEL&&SEL.sid===sid){ const maxr=lastDataRow(sh); if(r>maxr)r=maxr; SEL={sid:sid,r:r,c:c}; if(!ANCH||ANCH.sid!==sid)ANCH={sid:sid,r:r,c:c}; }   // a RANGE never spans the new-record row
  else { SEL={sid:sid,r:r,c:c}; ANCH={sid:sid,r:r,c:c}; }
  let el=cellEl(sid,SEL.r,SEL.c);
  if(!el&&editable){ while(sh.rows.length<=SEL.r) sh.rows.push(sh.cols.map(()=>'')); paint(); el=cellEl(sid,SEL.r,SEL.c); }   // grow into a new row (editable only)
  else applySelHi();
  if(el){ el.focus({preventScroll:true}); el.scrollIntoView({block:'nearest',inline:'nearest'}); }
}
function beginEdit(ch){                                       // enter edit mode on the active cell (ch = typed char overwrites)
  if(!SEL||!sheetEditable(SEL.sid))return; ANCH={sid:SEL.sid,r:SEL.r,c:SEL.c};   // read-only sheets are never editable
  document.querySelectorAll('#sheetcard td.wbc.insel').forEach(x=>x.classList.remove('insel'));
  const el=cellEl(SEL.sid,SEL.r,SEL.c); if(!el)return;
  el.dataset.orig=el.textContent; el.contentEditable='true'; el.classList.add('editing'); INEDIT=true;
  if(ch!=null) el.textContent=ch;
  el.focus();
  try{ const rg=document.createRange(); rg.selectNodeContents(el); rg.collapse(false); const s=getSelection(); s.removeAllRanges(); s.addRange(rg); }catch(_){}
}
function commitEdit(){                                        // write the edit to the model + leave edit mode
  if(!INEDIT||!SEL)return; INEDIT=false; const el=cellEl(SEL.sid,SEL.r,SEL.c), sh=BOOK.find(s=>s.id===SEL.sid);
  if(!el)return; el.contentEditable='false'; el.classList.remove('editing');
  if(sh){ const v=(el.textContent||'').replace(/\n/g,' ');
    const grew=SEL.r>=sh.rows.length;                          // typing into the trailing "new record" row appends a real row
    const old=(sh.rows[SEL.r]&&sh.rows[SEL.r][SEL.c]!=null)?sh.rows[SEL.r][SEL.c]:'';
    if(old!==v){ pushUndo(SEL.sid); while(sh.rows.length<=SEL.r) sh.rows.push(sh.cols.map(()=>'')); sh.rows[SEL.r][SEL.c]=v;
      if(sh.cellAI) sh.cellAI.delete(SEL.r+','+SEL.c);         // B3: editing an autofilled cell promotes it to user-entered
      markDirtySheet(sh);
      if(grew) paint(); }                                      // re-render so a fresh new-record row appears below (Access datasheet behavior)
    el.title=v; }
  drawOwed();
}
function cancelEdit(){                                        // discard the edit, restore the original
  if(!INEDIT||!SEL)return; INEDIT=false; const el=cellEl(SEL.sid,SEL.r,SEL.c);
  if(el){ el.textContent=el.dataset.orig!=null?el.dataset.orig:''; el.contentEditable='false'; el.classList.remove('editing'); el.focus(); }
  drawOwed();
}
/* ---- undo / redo: a bounded stack of per-sheet row snapshots (these tables are small). Each mutating op
   calls pushUndo(sid) with the PRE-state; undo swaps in that state and banks the current one for redo. */
function snap(sid){ const sh=BOOK.find(s=>s.id===sid); if(!sh)return null; return {sid:sid, cols:sh.cols.slice(), rows:sh.rows.map(r=>r.slice()), lines:sh.lines&&sh.lines.slice(), from:sh.from, sel:SEL&&{sid:SEL.sid,r:SEL.r,c:SEL.c}, anch:ANCH&&{sid:ANCH.sid,r:ANCH.r,c:ANCH.c}}; }
function pushUndo(sid,was){ const s=was||snap(sid); if(s){ UNDO.push(s); if(UNDO.length>UNDOCAP)UNDO.shift(); REDO.length=0; } }
function applyState(s){ const sh=BOOK.find(x=>x.id===s.sid); if(!sh)return; sh.cols=s.cols.slice(); sh.rows=s.rows.map(r=>r.slice()); sh.lines=s.lines&&s.lines.slice(); sh.from=s.from; ACTIVE=s.sid; AUTO=false;
  SEL=s.sel?{sid:s.sel.sid,r:s.sel.r,c:s.sel.c}:null; ANCH=s.anch?{sid:s.anch.sid,r:s.anch.r,c:s.anch.c}:(SEL&&{sid:SEL.sid,r:SEL.r,c:SEL.c});
  if(sh.cls==='master') markDirtySheet(sh); else refreshDirty(); }   // recompute the recalc bar from baseline so undo-to-pristine clears it
function undo(){ if(!UNDO.length)return; const s=UNDO.pop(); REDO.push(snap(s.sid)); applyState(s); paint(); focusActive(); }
function redo(){ if(!REDO.length)return; const s=REDO.pop(); UNDO.push(snap(s.sid)); applyState(s); paint(); focusActive(); }
function clearRange(){                                        // Delete/Backspace -> blank every cell in the selection
  if(!SEL||!sheetEditable(SEL.sid))return; const rc=selRect(); const sh=BOOK.find(s=>s.id===rc.sid); if(!sh)return;
  let changed=false;                                          // scan first (read-only) so undo snapshots the true pre-state
  for(let r=rc.r0;r<=rc.r1&&!changed;r++){ if(!sh.rows[r])continue; for(let c=rc.c0;c<=rc.c1;c++){ if(sh.rows[r][c]!==''&&sh.rows[r][c]!=null){ changed=true; break; } } }
  if(!changed)return; pushUndo(rc.sid);
  for(let r=rc.r0;r<=rc.r1;r++){ if(!sh.rows[r])continue; for(let c=rc.c0;c<=rc.c1;c++) sh.rows[r][c]=''; }
  markDirtySheet(sh); paint(); focusActive();
}
function fillDown(){ const rc=selRect(); if(!rc||rc.r1===rc.r0||!sheetEditable(rc.sid))return; const sh=BOOK.find(s=>s.id===rc.sid); if(!sh)return;
  const rmax=Math.min(rc.r1,lastDataRow(sh)); if(rmax<=rc.r0)return;        // never grow past real data (no phantom row)
  let changed=false; for(let c=rc.c0;c<=rc.c1&&!changed;c++){ const src=cellVal(sh,rc.r0,c); for(let r=rc.r0+1;r<=rmax;r++)if(cellVal(sh,r,c)!==src){changed=true;break;} }
  if(!changed)return; pushUndo(rc.sid);                                     // no-op fills must not push undo / wipe redo
  for(let c=rc.c0;c<=rc.c1;c++){ const src=cellVal(sh,rc.r0,c); for(let r=rc.r0+1;r<=rmax;r++)sh.rows[r][c]=src; }
  markDirtySheet(sh); paint(); focusActive(); }
function fillRight(){ const rc=selRect(); if(!rc||rc.c1===rc.c0||!sheetEditable(rc.sid))return; const sh=BOOK.find(s=>s.id===rc.sid); if(!sh)return;
  const rmax=Math.min(rc.r1,lastDataRow(sh));
  let changed=false; for(let r=rc.r0;r<=rmax&&!changed;r++){ const src=cellVal(sh,r,rc.c0); for(let c=rc.c0+1;c<=rc.c1;c++)if(c<sh.cols.length&&cellVal(sh,r,c)!==src){changed=true;break;} }
  if(!changed)return; pushUndo(rc.sid);
  for(let r=rc.r0;r<=rmax;r++){ if(!sh.rows[r])continue; const src=cellVal(sh,r,rc.c0); for(let c=rc.c0+1;c<=rc.c1;c++)if(c<sh.cols.length)sh.rows[r][c]=src; }
  markDirtySheet(sh); paint(); focusActive(); }
function selectAll(){ if(!SEL)return; const sh=BOOK.find(s=>s.id===SEL.sid); if(!sh)return; ANCH={sid:SEL.sid,r:0,c:0}; SEL={sid:SEL.sid,r:lastDataRow(sh),c:(sh.cols||[]).length-1}; applySelHi(); focusActive(); }
function selectRow(){ if(!SEL)return; const sh=BOOK.find(s=>s.id===SEL.sid); if(!sh)return; ANCH={sid:SEL.sid,r:SEL.r,c:0}; SEL={sid:SEL.sid,r:SEL.r,c:(sh.cols||[]).length-1}; applySelHi(); focusActive(); }
function selectCol(){ if(!SEL)return; const sh=BOOK.find(s=>s.id===SEL.sid); if(!sh)return; ANCH={sid:SEL.sid,r:0,c:SEL.c}; SEL={sid:SEL.sid,r:lastDataRow(sh),c:SEL.c}; applySelHi(); focusActive(); }
function sheetKey(ev){                                        // the mode controller (fires when a grid cell has focus)
  if(!SEL||!onGrid()||ev.isComposing||ev.keyCode===229)return;   // the Enter that accepts a word being composed is the word's
  const sh=BOOK.find(s=>s.id===SEL.sid); if(!sh)return; const k=ev.key;
  const altgr=!!(ev.getModifierState&&ev.getModifierState('AltGraph'));      // AltGr (Ctrl+Alt on Windows) makes @ { } [ ] € etc. — NOT a shortcut
  const ctrl=(ev.ctrlKey||ev.metaKey)&&!ev.altKey&&!altgr;
  if(INEDIT){
    if(k==='Enter'&&!ev.shiftKey){ ev.preventDefault(); commitEdit(); selCell(SEL.sid,SEL.r+1,SEL.c); }
    else if(k==='Tab'){ ev.preventDefault(); commitEdit(); selCell(SEL.sid,SEL.r,SEL.c+(ev.shiftKey?-1:1)); }
    else if(k==='Escape'){ ev.preventDefault(); cancelEdit(); }
    return;                                                  // everything else edits the text (caret keys, etc.)
  }
  if(ctrl){                                                  // command shortcuts (Ctrl+C/X/V ride their own clipboard events)
    const lk=k.toLowerCase();
    if(lk==='z'&&!ev.shiftKey){ ev.preventDefault(); undo(); return; }
    if(lk==='y'||(lk==='z'&&ev.shiftKey)){ ev.preventDefault(); redo(); return; }
    if(lk==='a'){ ev.preventDefault(); selectAll(); return; }
    if(lk==='d'){ ev.preventDefault(); fillDown(); return; }
    if(lk==='r'){ ev.preventDefault(); fillRight(); return; }
    if(k===' '){ ev.preventDefault(); selectCol(); return; }
    return;                                                  // leave Ctrl+C/X/V for the copy/cut/paste handlers
  }
  if(k==='ArrowUp'){ ev.preventDefault(); selCell(SEL.sid,SEL.r-1,SEL.c,ev.shiftKey); }
  else if(k==='ArrowDown'){ ev.preventDefault(); selCell(SEL.sid,SEL.r+1,SEL.c,ev.shiftKey); }
  else if(k==='ArrowLeft'){ ev.preventDefault(); selCell(SEL.sid,SEL.r,SEL.c-1,ev.shiftKey); }
  else if(k==='ArrowRight'){ ev.preventDefault(); selCell(SEL.sid,SEL.r,SEL.c+1,ev.shiftKey); }
  else if(k===' '&&ev.shiftKey){ ev.preventDefault(); selectRow(); }
  else if(k==='Tab'){ ev.preventDefault(); selCell(SEL.sid,SEL.r,SEL.c+(ev.shiftKey?-1:1)); }
  else if(k==='Enter'||k==='F2'){ ev.preventDefault(); beginEdit(); }
  else if(k==='Delete'||k==='Backspace'){ ev.preventDefault(); clearRange(); }
  else if(k==='Escape'){ SEL=null; ANCH=null; document.querySelectorAll('#sheetcard td.wbc.sel,#sheetcard td.wbc.insel').forEach(x=>x.classList.remove('sel','insel')); }
  else if(k.length===1&&!(ev.altKey&&!ev.ctrlKey)){ ev.preventDefault(); beginEdit(k); }   // type to overwrite (AltGr chars pass; plain Alt+key doesn't)
}
function serializeRange(){ const rc=selRect(); const sh=BOOK.find(s=>s.id===rc.sid); if(!sh)return '';   // selection -> TSV (Excel/Sheets paste-in format)
  const lines=[]; for(let r=rc.r0;r<=rc.r1;r++){ const cells=[]; for(let c=rc.c0;c<=rc.c1;c++)cells.push((sh.rows[r]&&sh.rows[r][c]!=null)?String(sh.rows[r][c]):''); lines.push(cells.join('\t')); } return lines.join('\n'); }
function cellCopy(ev){ if(!SEL||INEDIT||!onGrid())return; if(ev.clipboardData){ ev.clipboardData.setData('text/plain', serializeRange()); ev.preventDefault(); } }
function cellCut(ev){ if(!SEL||INEDIT||!onGrid()||!sheetEditable(SEL.sid))return; if(ev.clipboardData){ ev.clipboardData.setData('text/plain', serializeRange()); ev.preventDefault(); clearRange(); } }
// Excel, Google Sheets and this grid's own copy all put TSV on the clipboard (TAB = column, NEWLINE = row); a cell
// containing a tab/newline/quote is wrapped in double quotes, with "" for a literal quote. Parse in ONE quote-aware
// pass so an in-cell line break isn't torn into two rows, and a literal comma stays literal (never a delimiter).
function parseClipboard(txt){
  txt=txt.replace(/\r\n/g,'\n').replace(/\r/g,'\n');
  const rows=[]; let row=[],cur='',q=false,any=false;
  for(let i=0;i<txt.length;i++){ const ch=txt[i];
    if(q){ if(ch==='"'){ if(txt[i+1]==='"'){cur+='"';i++;} else q=false; } else cur+=ch; }
    else if(ch==='"'){ q=true; any=true; }
    else if(ch==='\t'){ row.push(cur); cur=''; any=true; }
    else if(ch==='\n'){ row.push(cur); rows.push(row); row=[]; cur=''; any=false; }
    else { cur+=ch; any=true; }
  }
  if(any||cur!==''||row.length){ row.push(cur); rows.push(row); }
  return rows;
}
function cellPasteEvent(ev){                                  // paste a TSV block from Excel/Sheets -> REPLACES the selected cells
  if(!SEL||!onGrid()||!sheetEditable(SEL.sid))return; const cd=ev.clipboardData||window.clipboardData; const txt=cd&&cd.getData('text'); if(txt==null||txt==='')return;
  if(INEDIT&&!/[\t\n]/.test(txt))return;                     // single value while editing -> let the browser paste into the caret
  ev.preventDefault(); if(INEDIT)cancelEdit(); INEDIT=false;
  const rc=selRect(); const sh=BOOK.find(s=>s.id===rc.sid); if(!sh)return;
  const grid=parseClipboard(txt); if(!grid.length)return;
  const single=grid.length===1&&grid[0].length===1;
  const blockW=single?(rc.c1-rc.c0+1):grid.reduce((m,g)=>Math.max(m,g.length),0);
  const needCols=single?(rc.c1+1):(rc.c0+blockW);            // grow columns to fit rather than silently dropping the overflow
  let changed=false;                                         // no-op guard: a paste that changes nothing must not push undo / wipe redo / nag Recalculate
  if(single){ const v=String(grid[0][0]); for(let r=rc.r0;r<=rc.r1&&!changed;r++)for(let c=rc.c0;c<=rc.c1;c++){ if(r>=sh.rows.length||cellVal(sh,r,c)!==v){changed=true;break;} } }
  else { for(let ri=0;ri<grid.length&&!changed;ri++)for(let ci=0;ci<grid[ri].length;ci++){ const r=rc.r0+ri,c=rc.c0+ci; if(r>=sh.rows.length||c>=sh.cols.length||cellVal(sh,r,c)!==String(grid[ri][ci])){changed=true;break;} } }
  if(!changed)return;
  pushUndo(rc.sid);
  while(sh.cols.length<needCols){ let n=sh.cols.length+1; while(sh.cols.some(c=>String(c).trim().toLowerCase()==='column '+n))n++;
    sh.cols.push('column '+n); sh.rows.forEach(rw=>{ while(rw.length<sh.cols.length)rw.push(''); }); }
  if(single){                                                // one value pasted over a range -> fill the whole selection with it
    const v=String(grid[0][0]);
    for(let r=rc.r0;r<=rc.r1;r++){ while(sh.rows.length<=r)sh.rows.push(sh.cols.map(()=>'')); for(let c=rc.c0;c<=rc.c1;c++)sh.rows[r][c]=v; }
  } else {                                                   // a block -> anchor at the top-left of the selection, replacing outward
    grid.forEach((cells,ri)=>{ const r=rc.r0+ri; while(sh.rows.length<=r)sh.rows.push(sh.cols.map(()=>''));
      cells.forEach((v,ci)=>{ const c=rc.c0+ci; if(c<sh.cols.length)sh.rows[r][c]=String(v); }); });
    ANCH={sid:rc.sid,r:rc.r0,c:rc.c0}; SEL={sid:rc.sid,r:rc.r0+grid.length-1,c:Math.min(sh.cols.length-1,rc.c0+blockW-1)};   // select the pasted block
  }
  markDirtySheet(sh); paint(); focusActive();
}
function delRow(sid,r){
  const sh=BOOK.find(s=>s.id===sid); if(!sh||!sh.rows[r]||!sheetEditable(sid))return;
  pushUndo(sid); sh.rows.splice(r,1); if(sh.lines)sh.lines.splice(r,1); markDirtySheet(sh);
  if(SEL&&SEL.sid===sid){                                     // keep the selection rectangle, shifted up for the removed row (Excel behavior)
    if(SEL.r>r)SEL.r--; SEL.r=Math.min(SEL.r,Math.max(0,sh.rows.length-1));
    if(ANCH&&ANCH.sid===sid){ if(ANCH.r>r)ANCH.r--; ANCH.r=Math.min(ANCH.r,Math.max(0,sh.rows.length-1)); }
    else ANCH={sid:sid,r:SEL.r,c:SEL.c};
  }                                                           // SEL on another sheet -> leave it (and ANCH) untouched
  paint(); focusActive();                                     // restore grid focus so keyboard nav / copy-paste keep working
}
function wireGrid(){                                          // one delegated set of listeners on the (stable) sheet container
  const sc=$('sheetcard'); if(!sc||sc._wired)return; sc._wired=true;
  sc.addEventListener('mousedown', ev=>{ const td=ev.target.closest('td.wbc'); if(!td)return;
    if(INEDIT&&SEL&&td===cellEl(SEL.sid,SEL.r,SEL.c))return;  // click inside the editing cell -> place caret
    const ext=ev.shiftKey&&SEL&&SEL.sid===td.dataset.sid;
    selCell(td.dataset.sid,+td.dataset.r,+td.dataset.c,ext);
    if(!INEDIT)DRAG=true;                                     // begin a drag-select
  });
  sc.addEventListener('mouseover', ev=>{ if(!DRAG||INEDIT)return; const td=ev.target.closest('td.wbc'); if(!td||td.dataset.sid!==SEL.sid)return;
    selCell(td.dataset.sid,+td.dataset.r,+td.dataset.c,true); });
  document.addEventListener('mouseup', ()=>{ DRAG=false; });
  sc.addEventListener('dblclick', ev=>{ const td=ev.target.closest('td.wbc'); if(td){ selCell(td.dataset.sid,+td.dataset.r,+td.dataset.c); beginEdit(); } });
  sc.addEventListener('keydown', sheetKey);
  sc.addEventListener('copy', cellCopy);
  sc.addEventListener('cut', cellCut);
  sc.addEventListener('paste', cellPasteEvent);
  sc.addEventListener('focusout', ev=>{ if(INEDIT){ const to=ev.relatedTarget; if(!to||!to.classList||!to.classList.contains('wbc')) commitEdit(); } });
}
// The copy the sheets a turn sends were edited from: each sheet's stored name and CSV as SHEETS held them before the person's
// edit went in, the copy the upload record names. Read when the store refuses a sync as moved since (mergeMovedSheets),
// and kept until the turn's question is taken on the sheets it sent (sentEditBase) or the page takes the store's
// (adoptStoredInputs): a client that names no base (the sidebar, or a page from before base_hash) can sync an older copy
// between the turn's upload and its question, and the edit's own base then says which cells were the person's, where
// the upload's would have dropped them for the other copy's.
let EDIT_BASE=null;
function sentEditBase(){ EDIT_BASE=null; }
let SHEETS_NOTE=null;                                        // what the live turn's sheets took from another copy, shown above it
// The page's sheets as the store last took them, while an edit written into SHEETS is on its way: the store taking the
// upload makes the edit its own (acceptedInputs), and an upload that fails puts them back with the edit shown as not
// sent (unsentInputs, from fail), its record kept for a reload.
let UNSENT=null;
function syncInputsToSheets(){                                // serialize edited input sheets back to SHEETS before a run
  const cid=convId();
  settleDirty(); if(editKeepOwed)storeInputEdits();           // the record holds the edit the turn sends, written now
  if(!EDIT_BASE||EDIT_BASE.cid!==cid) EDIT_BASE={cid, sheets:SHEETS.map((s,i)=>({name:storedName(i),data:s.data}))};
  if(!UNSENT||UNSENT.cid!==cid) UNSENT={cid, sheets:SHEETS.map(s=>({...s}))};
  BOOK.forEach(s=>{ if(s.cls==='input'&&s._edited!==false&&s.si!=null&&SHEETS[s.si])Object.assign(SHEETS[s.si],editedSheet(s)); });   // a sheet nobody touched stays as it came
}
// The store took the page's sheets (workbook-conversations.js uploadedSource): they are the conversation's copy in this
// tab now, and the record of the edit they carry goes, unless the person edited again since.
function acceptedInputs(cid){
  if(!UNSENT||(UNSENT.cid&&UNSENT.cid!==cid))return;
  UNSENT=null;
  SHEET_HANDOFF.put(SS.TABLES,SHEETS).catch(()=>{});
  if(!EDITED)dropInputEdits();
}
function unsentInputs(){
  const was=UNSENT; if(!was||(was.cid&&was.cid!==convId()))return;
  UNSENT=null;
  SHEETS.splice(0,SHEETS.length,...was.sheets);
  BOOK.forEach(s=>{ if(s.cls==='input'&&s.si!=null&&SHEETS[s.si]) s._base=inputSig(parseCSV(SHEETS[s.si].data)); });
  refreshDirty();
}
// The person's edit merged into the sheets the store holds now, when another tab, device or the sidebar stored other
// sheets since the page's copy (the sync's 409: workbook-conversations.js syncSheets). Each cell the person changed goes
// on the stored sheets and every other cell stays theirs (mergeSheet), so neither copy's changes are lost: the page draws
// the result, names what came from the other copy above the answer (SHEETS_NOTE), and the turn sends it on the stored
// sheets' hash. A cell both copies changed, or an edited sheet whose columns or rows the other copy changed, holds: the
// page draws the person's cells over the stored sheets, names what they would replace and ends the turn (an error marked
// `held`), and Recalculate sends them. An edited sheet the stored copy no longer has holds the page's whole copy, which
// Recalculate sends in place of the stored one. A tab holding an older copy sent it whole, and the other tab's cells went
// back without a word to either (the e97ce2b5 gate, 2026-12-18).
const NOTE_CELLS=6;                                          // the cells a note names; the rest are counted
async function mergeMovedSheets(token,cid){
  const stored=await storedSheets(token,cid), base=EDIT_BASE&&EDIT_BASE.cid===cid?EDIT_BASE.sheets:null;
  if(!base){ await takeStoredSheets(cid,stored); return; }   // no edit of the person's in the copy sent: the store's stands
  const mine=SHEETS.map((s,i)=>({name:s.name,stored:storedName(i),data:s.data,import:s.import}));
  const one=(list,name)=>{ const hits=list.filter(s=>s.name===name); return hits.length===1?hits[0]:null; };
  const at=(rows,r,c)=>rows[r]&&rows[r][c]!=null?String(rows[r][c]):'';
  const there=[], held=[], edits=[], gone=[];
  const cell=(name,cols,r,c)=>name+', '+(cols[c]||'column '+(c+1))+', row '+(r+1);
  for(const m of mine){
    const b=one(base,m.stored), t=one(stored.tables,m.stored);
    if(b&&b.data===m.data){                                   // not edited here: the stored sheet stands, its changes named
      if(!t||t.data===b.data) continue;
      const seen=mergeSheet(parseCSV(b.data),parseCSV(b.data),parseCSV(t.data));
      if(seen.held){ there.push(m.name+(seen.held==='columns'?': other columns':': rows removed')); continue; }
      seen.changed.forEach(d=>there.push(cell(m.name,seen.cols,d.r,d.c)+': '+(d.from||'(empty)')+' → '+(d.to||'(empty)')));
      if(seen.added>0) there.push(m.name+': '+seen.added+' row'+(seen.added===1?'':'s')+' added');
      continue; }
    if(!t){ gone.push(m.name); continue; }
    const merged=b?mergeSheet(parseCSV(b.data),parseCSV(m.data),parseCSV(t.data)):{held:'columns'};
    edits.push({stored:m.stored, mine:m, merged:merged.held?null:merged});
    if(merged.held){ held.push(m.name+(merged.held==='columns'?': other columns there than in your copy'
      :': the rows there are not the rows of your copy (rows added, removed or reordered there, or another cell of a row you edited changed there)'));
      continue; }
    merged.changed.forEach(d=>there.push(cell(m.name,merged.cols,d.r,d.c)+': '+(d.from||'(empty)')+' → '+(d.to||'(empty)')));
    if(merged.added>0) there.push(m.name+': '+merged.added+' row'+(merged.added===1?'':'s')+' added');
    merged.both.forEach(d=>held.push(cell(m.name,merged.cols,d.r,d.c)+': '+(d.theirs||'(empty)')+' there, '+(d.mine||'(empty)')+' here'));
  }
  stored.tables.forEach(t=>{ if(!mine.some(m=>m.stored===t.name)) there.push((t.display_name||t.name)+': a sheet added'); });
  const listed=items=>items.slice(0,NOTE_CELLS).join('; ')+(items.length>NOTE_CELLS?'; and '+(items.length-NOTE_CELLS)+' more':'');
  const asHeld=note=>Object.assign(new Error(note),{held:true});
  if(gone.length){                                            // the page keeps its whole copy, sent in place of the stored one
    try{sessionStorage.setItem(SS.UPLOADED,JSON.stringify({cid,sourceHash:stored.source_hash,fingerprint:'',names:mine.map(m=>m.stored)}));}catch(_){}
    storeSaysStale(cid,true);
    throw asHeld('Not sent: another tab, device or the sidebar stored other sheets since your copy, without '+gone.join(', ')
      +'. Your sheets are kept here; Recalculate sends them in place of theirs.');
  }
  await takeStoredSheets(cid,stored);                         // the stored sheets drawn: the baseline the person's cells now differ from
  UNSENT=null;
  edits.forEach(e=>{ const sh=BOOK.find(s=>s.cls==='input'&&s.si!=null&&SHEETS[s.si]&&storedName(s.si)===e.stored);
    if(sh) Object.assign(sh,e.merged?{cols:e.merged.cols,rows:e.merged.rows}:inputOf(e.mine)); });
  refreshDirty(); paint();                                    // the person's cells, kept across a reload (keepInputEdits)
  if(held.length) throw asHeld('Not sent: another tab, device or the sidebar changed what you edited since your copy. '
    +listed(held)+'. Your values are kept here; Recalculate sends them in place of theirs.');
  syncInputsToSheets(); EDITED=false; stampBaseline();
  if(there.length) SHEETS_NOTE='Sent with what another tab, device or the sidebar changed since your copy: '+listed(there)+'.';
  paint();
}
// The sheets a page holds are the store's until the person edits them there: a turn that carries the person's own edit
// sends it, and one that does not asks on the store's sheets when they were replaced since (startTurn's 409).
let RECALC_EDIT=false;
function recalc(){                                            // re-run the last question on the edited data (auto-composed; no retyping)
  if(!SETTLED&&!FAILMSG) return;                             // one run at a time
  settleDirty(); RECALC_EDIT=EDITED;
  syncInputsToSheets();                                      // serialize the edits INTO SHEETS before the run (recalc clears EDITED, so startTurn can't)
  RECALCULATING=true;SOURCE_RECALC_ERROR=false;EDITED=false;stampBaseline();renderSourceStatus();
  const q=LASTQ||question; if(!q) return;
  question=q; try{ sessionStorage.setItem(SS.Q,q); }catch(_){}
  resetRun(); paint(); startRun();
}

/* ---- MASTER DATA: the user's own reference tables for private entities (product, rep, region...) that the
   world model doesn't know. Stored per-user server-side (/api/master), so they're shared across every
   conversation. Unresolved text columns surface here as empty sheets to fill and reuse. ---- */
let MSEEN=new Set();                                          // master/unresolved names already surfaced (no dupes)
const referenceKey=(name,cols)=>String((cols&&cols[0])||name||'').trim().toLowerCase();
function dropStale(){                                         // the live turn draws its own sheets: the workbook is its from here
  VIEWED_ANALYSIS=TURN_ANALYSIS;
  if(!BOOK.some(s=>s.stale))return;
  BOOK=BOOK.filter(s=>!s.stale);
  if(!BOOK.some(s=>s.id===ACTIVE)) ACTIVE=BOOK.length?BOOK[0].id:null;
}
// The retry of the answer whose workbook is at the left found that the sheet cannot answer the question
// (turn-renderer.js revisedTurn: withdrawn). The first reading's steps and result are then no answer's and leave the
// workbook with it: a filter step that kept one row and a result of 1 stood beside "The spreadsheet does not include a
// country column" (2026-12-22). The person's own sheets and saved reference data stay.
function withdrawReading(){
  BOOK=BOOK.filter(s=>s.cls==='input'||s.cls==='master'); VIEWED_ANALYSIS=null;
  if(!BOOK.some(s=>s.id===ACTIVE)) ACTIVE=BOOK.length?BOOK[0].id:null;
  paint();
}
function appendView(v,execution=null,executionKey=null){
  v=RESULT_WIRE.table(v);
  dropStale();
  const key=executionKey||v.executionKey||null;
  const item=Object.assign({},v,{execution:normalizedExecution(execution||v.execution||(key&&EXEC_BY_KEY.get(key))),executionKey:key});
  VIEWS.push(item); J=J||{}; J.views=VIEWS; if(item.sql&&!J.sql)J.sql=item.sql;
  const label=stepLabel(item);                               // short logical name (never v1/step_1/b2)
  STATUS=stepStatus(item);
  addSheet({id:'v'+RUN+'_'+VIEWS.length, cls:'deriv', name:label, desc:stepDesc(item), cols:item.columns||[], rows:item.rows||[], sql:item.sql||'', python:item.python||'',
    execution:item.execution,executionKey:item.executionKey,columnProvenance:item.column_provenance||[],
    viewName:item.name||'',op:item.op||'',inputs:item.inputs||[],section:item.section||null,sectionLabel:item.section_label||'',
    sectionQuestion:item.section_question||'',sectionInputs:item.section_inputs||[],isOutput:!!item.is_output,
    logicalName:item.logical_name||'',computes:item.computes||'',lines:sheetLines(item)});
}
function appendResolve(r){
  if(r.columns)r=RESULT_WIRE.table(r);
  dropStale();
  RESOLVES.push(r);
  STATUS='Looking up '+(r.column||'the world')+'…';
  if(!r.unconnected&&r.columns)
    addSheet({id:'r'+RUN+'_'+RESOLVES.length, cls:'ref', name:(r.wtable||'world'), cols:r.columns||[], rows:r.rows||[], columnProvenance:r.column_provenance||[]});
  else paint();
}
function markDone(){ if(SETTLED)return; DONE=true; clearTimeout(doneTimer); doneTimer=setTimeout(finalize,400); }
function finalize(){
  if(SETTLED)return; settle();
  if(TRANSPORT_ERROR){recoverTransport();return;}
  if(!VIEWS.length){                                          // delegated (no composition) — synthesize the single result sheet
    const r=(J&&J.result)||{};
    appendView({name:'result',op:'group_agg',label:'result',sql:(J&&J.sql)||'',columns:r.columns||[],rows:r.rows||[],column_provenance:r.column_provenance||[]},
      (J&&J.execution)||EXEC);
  } else if(J&&J.result&&Array.isArray(J.result.rows)){       // the declared output view's table is the authoritative final answer
    const lv=VIEWS.find(v=>v.is_output)||VIEWS[VIEWS.length-1];
    const derivs=BOOK.filter(s=>s.cls==='deriv'), lm=derivs.find(s=>s.isOutput)||derivs[derivs.length-1];
    lv.columns=J.result.columns||lv.columns; lv.rows=J.result.rows;   // an empty result ([]) legitimately shows "no rows"
    if(lm){ lm.cols=lv.columns; lm.rows=lv.rows; }
  }
  const derivs=BOOK.filter(s=>s.cls==='deriv'), output=derivs.find(s=>s.isOutput)||derivs[derivs.length-1];
  derivs.forEach(s=>{s.result=false;});
  if(output){ output.result=true; if(AUTO) ACTIVE=output.id; }
  const n=BOOK.filter(s=>s.cls==='deriv').length;
  STATUS=answeredStatus(n);
  markSourceAnswerCurrent();
  surfaceUnresolved();                                        // offer master-data sheets for text columns not in the world model
  paint();
  if(PRESENT) tryPresent();                                   // real answer + human phrasing -> Gemini presents it (derivation stays in the panel)
  else saveConvState();                                       // (present path re-saves once Gemini's reply lands) persist a restorable snapshot
}
// Route a REAL answer through Gemini to present it in words. RTDB delivers result/present/status on separate
// nodes with NO cross-node ordering guarantee, so this is called from several triggers (onPresent, finalize,
// onResult, the HTTP body) and only fires once BOTH the derivation has settled in the panel AND a concrete
// answer is in hand — otherwise it no-ops and a later trigger retries. Never sends a null answer to Gemini.
function tryPresent(){
  if(!PRESENT||CONV||CONVPENDING||!SETTLED)return;            // not flagged / already presenting / derivation not final yet
  const ans=(J&&J.result)||(HTTPJ&&HTTPJ.result)||null;      // prefer the streamed result, fall back to the atomic HTTP body
  if(!ans||!ans.columns)return;                              // no answer in hand yet -> a later trigger will retry
  conversationalReply({question:question, present:true, answer:ans, sql:(J&&J.sql)||(HTTPJ&&HTTPJ.sql)||null});
}
function renderFromJSON(j,executionKey=null){
  if(j.clarify){ conversationalReply(Object.assign({question:question},j)); return; }
  if(j.error){ fail(j.error); settle(); return; }
  j=RESULT_WIRE.decode(j);
  if(Array.isArray(j.views))j.views=j.views.map(v=>RESULT_WIRE.table(v));
  if(j.result)j.result=RESULT_WIRE.table(j.result);
  const wasSettled=SETTLED;
  if(executionKey){
    BOOK=BOOK.filter(s=>s.cls!=='deriv'||s.executionKey!==executionKey);
    VIEWS=VIEWS.filter(v=>v.executionKey!==executionKey);
  }
  if(!BOOK.some(s=>s.id===ACTIVE))AUTO=true;
  SETTLED=false; FAILMSG=null; TRANSPORT_ERROR=null;
  const execution=noteExecution(executionOf(j),executionKey);
  J=j; noteDatasetSemantics(j.dataset_semantics); noteAnalysis(j.analysis); noteReading(j.read_as);
  (j.views||[]).forEach(v=>appendView(v,execution,executionKey));
  if(j.present) PRESENT=true;                                 // flag BEFORE finalize so it triggers the present reply
  DONE=true; finalize();
  if(wasSettled)saveConvState();
}
// While it plans, a turn grounds text columns against the world ("Looking up loan…"), and each match
// streams in as a reference sheet. A lookup the finished derivation never joined is not part of the
// answer: the bank-marketing leads showed two "city" sheets (yes/no columns matched a town) beside a
// count that used no reference data (Chrome gate, 2026-10-01).
function dropUnusedLookups(){
  if(!VIEWS.length||VIEWS.some(v=>v&&(v.op==='world_join'||v.op==='world_filter')))return;
  const prefix='r'+RUN+'_', before=BOOK.length;
  BOOK=BOOK.filter(s=>!(s.cls==='ref'&&String(s.id).startsWith(prefix)));
  if(BOOK.length===before)return;
  if(!BOOK.some(s=>s.id===ACTIVE)){ const out=BOOK.find(s=>s.result); ACTIVE=(out||BOOK[0]||{}).id||null; }
  paint();
}
function settle(){ SETTLED=true; clearTimeout(doneTimer); if(UNSUB){try{UNSUB();}catch(_){}UNSUB=null;} dropUnusedLookups(); renderRail(); renderSourceStatus(); }   // the source chip leaves "checking" with the turn
// Answer a clarify / non-data question IN THE RAIL (no page redirect). Try the Gemini fallback
// (POST /api/converse); if it isn't deployed yet or errors, degrade to a payload-based "did you mean".
async function conversationalReply(c){
  const present=!!(c&&c.present);
  settle();                                                  // stop the reasoning stream for this turn
  if(present){ PRESENT=true; }                               // present: KEEP the derivation sheets in the panel
  else{                                                      // fallback: drop THIS turn's abandoned sheets, but KEEP the previous turn's
    BOOK=BOOK.filter(s=>s.cls==='input'||s.cls==='master'||s.stale);   // keep the user's tables + master data (drop the derivation, stale)
    if(!BOOK.some(s=>s.id===ACTIVE)){ const last=BOOK.filter(s=>s.stale).pop(); ACTIVE=(last&&last.id)||(BOOK.length?BOOK[0].id:null); }
  }
  CONV=null; CONVPROP=(c&&c.proposed)||null; CONVPENDING=true; STATUS=present?'Putting it in context…':'Thinking…'; renderRail();
  let reply=null;
  try{
    const token=await window.ensureToken();
    const body={question:c.question,
      clarify:c.clarify?{proposed:c.proposed||null,original_sql:c.original_sql||null,bindings:c.bindings||null,
        reason:c.reason||null,unmet:c.unmet||null,calculations:c.calculations||null,
        currency:c.currency||null}:null,
      error:c.error||null, conversation_id:convId()};
    if(present){body.answer=c.answer||((J&&J.result)||null);body.calculations=(J&&J.calculations)||[];body.unit=J&&J.unit;}
    const res=await fetch(API_BASE+'/api/converse',{method:'POST',
      headers:{'content-type':'application/json','Authorization':'Bearer '+token},
      body:JSON.stringify(body)});
    if(res.ok){ const j=await res.json().catch(()=>null); reply=j&&j.reply; }
  }catch(_){}
  CONVPENDING=false;
  if(present&&!reply){                                        // present + Gemini unavailable -> degrade to the raw result with a clean header
    CONV=null; const n=BOOK.filter(s=>s.cls==='deriv').length; STATUS=answeredStatus(n);
  } else {
    CONV=reply||clarifyFallbackText(c);
  }
  renderRail();
  saveConvState();                                            // persist the presented/clarified answer so a reload restores it
}
function clarifyFallbackText(c){
  const p=(c&&c.proposed)||'';
  let t = (c&&c.reason) ? (String(c.reason)+'. ') :
    (p ? ('Did you mean “'+p+'”? ') : 'I couldn’t map that to a query over your sheets. ');
  if(p&&c&&c.reason)t+='Try “'+p+'”. ';
  t += 'Rephrase it as a question about your data — a total, count, average, or filter — or tap a step in the trace panel to see how a value was derived.';
  return t;
}
function runProposed(){ if(!CONVPROP)return; const p=CONVPROP; archiveTurn(); question=p;
  try{ sessionStorage.setItem(SS.Q,p); }catch(_){}; resetRun(); paint(); startRun(); }

/* ---------------- orchestrated run (Gemini front-door via /chat) ---------------- */
// One turn = one POST /chat. Gemini receives bounded wording context and schema metadata to request engine calls; each call is
// announced on the turn's RTDB node with its REWRITTEN question, and the engine streams that call's trace
// under its own jobId (rendered by the same appendView/appendResolve as the direct path). The turn's answer
// is rendered directly from the engine result (shown in the rail); the derivation (every call's steps) stays in the panel.
const HIT_ERROR='the assistant hit an error', NO_RESPONSE='the assistant did not respond — please try again',
  NO_ANSWER='no answer came back — please try again';
// The question being asked, kept in this tab until it is answered: {cid, key: the turn's, id: its request's live trace
// (none when nothing was sent, or what was sent was refused), question, failed, way: how it failed}. A page reloaded
// meanwhile picks it up (resumeTurn). It showed the chat without the question, or asked it as if new (2026-12-24).
function keepRunning(id,more){ const cid=convId();
  if(cid) try{ sessionStorage.setItem(SS.RUNNING,JSON.stringify(Object.assign({cid,key:TURN_KEY,id:id||null,question},more))); }catch(_){} }
function runningQuestion(){ try{ const kept=JSON.parse(sessionStorage.getItem(SS.RUNNING)||'null');
  return kept&&kept.cid&&kept.cid===convId()&&kept.key&&kept.question?kept:null; }catch(_){ return null; } }
function dropRunning(){ try{ sessionStorage.removeItem(SS.RUNNING); }catch(_){} }
function heard(){ HEARD=Date.now(); if(SLOW){ SLOW=false; renderRail(); } }
// A question is never cut short by a clock of the page's own: it runs as long as the chat service lets it (its request
// limit, LONGEST_MS). One nothing is heard of for QUIET_MS says it is taking longer, with a way to ask it again; and once
// its request is no longer open, the turns the server keeps are read every LOOK_MS, for an end the trace never showed. The
// page stopped listening after three minutes, and spun without end once anything at all had arrived (2026-12-24).
// A page with no live trace (lib/embedded.js) reads them every few seconds: the kept turn is all it learns the end from.
// So is its failure, unless the turn kept is the one asked again under its key.
const followsTrace=()=>!!(window.__uid&&window.subscribeTurn);
let AGAIN=false;
const QUIET_MS=180000, LOOK_MS=60000, LONGEST_MS=3600000, WATCH_MS=5000;
function watchTurn(run){
  const began=Date.now(), every=followsTrace()?LOOK_MS:WATCH_MS; let looked=began; HEARD=began; SLOW=false;
  const look=()=>{ if(RUN!==run||SETTLED||FAILMSG)return;
    const now=Date.now(), quiet=now-HEARD;
    if(now-began>=LONGEST_MS){ fail('the assistant is taking too long — please try again in a moment'); return; }
    if(quiet>=QUIET_MS&&!SLOW){ SLOW=true; renderRail(); }
    if(!(ATTEMPT&&ATTEMPT.pending)&&quiet>=every&&now-looked>=every){ looked=now; takeKept(run).then(kept=>{
      if(!followsTrace()&&!AGAIN&&RUN===run&&!SETTLED&&!FAILMSG&&kept&&kept.status==='failed'&&kept.reply) fail(kept.reply); }); }
    setTimeout(look,WATCH_MS); };
  setTimeout(look,WATCH_MS);
}
// The turn the server keeps under a key, as a reload draws it (turn-renderer.js keptTurn), or null.
async function keptUnderKey(key){
  const read=await serverTurns(convId()), turn=read&&Array.isArray(read.turns)?read.turns.find(t=>t&&t.key===key):null;
  return turn?shared.keptTurn(turn):null;
}
// Takes the kept answer as the turn's, where there is one. Returns the kept turn, a failed one included.
async function takeKept(run){
  const kept=await keptUnderKey(TURN_KEY);
  if(RUN===run&&!SETTLED&&kept&&kept.status!=='failed'&&kept.reply) keptAnswerTurn({},kept);
  return kept;
}
// The end of a turn whose words did not reach this page: the server keeps each turn a moment after its trace ends.
const KEPT_WAITS=[0,1000,2000,4000,8000];
async function endFromServer(run,why){
  if(ENDING===run)return; ENDING=run;
  let kept=null;
  try{ for(const wait of KEPT_WAITS){
      if(wait) await new Promise(done=>setTimeout(done,wait));
      if(RUN===run&&!SETTLED) kept=await takeKept(run);
      if(RUN!==run||SETTLED)return;
      if(REPLY&&wait) break; } }                              // its words streamed, and its turn is not kept
  finally{ if(ENDING===run) ENDING=0; }
  if(REPLY) markTurnDone(); else fail((kept&&kept.status==='failed'&&kept.reply)||why||NO_ANSWER);
}
function retire(a){ if(ATTEMPT===a) ATTEMPT=null; if(a&&a.unsub){ try{a.unsub();}catch(_){} a.unsub=null; } }
// A trace's error while its request is out waits for the request's own answer: a 409 starts the next attempt, and any other
// answer is the turn's. The service's words come apart from the status, before it or after it: they are the reason shown.
function attemptFailed(a,why){
  const words=why&&why!==HIT_ERROR?String(why):'';
  if(a.pending){ a.erred=words||a.erred||HIT_ERROR; return; }
  if(words||!FAILMSG) fail(words||HIT_ERROR);
}
// The trace says the turn ended. Its words are here, or on the request still out, or with the server; a turn picked up
// after a reload is always read from the server, whole: its trace comes back in pieces, and in another order.
function traceDone(a){ a.done=true; if(REPLY&&!a.resumed) markTurnDone(); else if(!a.pending) endFromServer(RUN); }
// Each request of a turn (its first, the one after a 409) is a trace of its own with its own subscription, and only the
// current one's events count: the chat service ends a refused request's trace with an error, which failed the turn the
// next one was answering (the 2026-12-15 review).
function followAttempt(a,uid,run){
  const mine=()=>ATTEMPT===a&&RUN===run, live=()=>mine()&&!SETTLED;
  a.unsub=window.subscribeTurn(uid,a.id,{
    onStatus:st=>{ if(!mine())return; a.began=true; heard(); if(!live())return;
      if(st==='done') traceDone(a); else if(st==='error') attemptFailed(a); },
    onCall:(k,c)=>{ if(!live()||!c||!c.jobId||SEEN_CALL.has(c.jobId))return; SEEN_CALL.add(c.jobId); heard(); addCall(uid,c); },
    onReply:t=>{ if(!mine())return; heard(); if(t!=null) REPLY=t;   // ""=a tool round reclaimed its streamed preamble
      if(SETTLED)return; if(a.done) traceDone(a); else renderRail(); },
    onConversation:cid=>{ if(mine()) setConversation(cid); },   // stable conversation id -> persist + reflect in the URL
    onError:e=>{ if(live()) attemptFailed(a,e); },
  });
}
// The chat was deleted in another tab or on another device: its question starts a new one, on the same sheets. The page
// keeps the earlier answers it shows; their saved workbooks went with the chat. It failed every later question
// (2026-12-24).
function leaveDeletedChat(){
  if(embedded()) throw Object.assign(new Error(CHAT_GONE),{way:'reload'});   // the site it is embedded in opens it again
  ['pr_conversation_id','pr_conv_state',SS.UPLOADED,SS.SOURCE_INFO,SS.RUNNING].forEach(k=>{ try{ sessionStorage.removeItem(k); }catch(_){} });
  try{ history.replaceState({},'','/reason'+executionQuery()); }catch(_){}
  CHAT.forEach(t=>{ t.analysis=null; });
  if(EDIT_BASE) EDIT_BASE.cid=null;
  if(UNSENT) UNSENT.cid=null;
}
function uploadingSheets(){ if(SETTLED||FAILMSG)return; STATUS='Sending your sheets…'; renderRail(); }   // workbook-conversations.js syncSheets
async function startTurn(){
  const myRun=++RUN, turnKey=TURN_KEY; READ_AS=null;   // every request of the turn names it by one key
  const live=()=>RUN===myRun&&!SETTLED;
  settleDirty(); const ownEdit=EDITED||RECALC_EDIT; RECALC_EDIT=false;   // the turn carries the person's own edit of the sheets
  LASTQ=question; if(EDITED){ syncInputsToSheets(); EDITED=false; renderSourceStatus(); } stampBaseline();   // pick up any input-cell edits; re-baseline what we're about to compute
  let token;
  try{ token=await window.ensureToken(); }
  catch(e){ if(RUN===myRun) fail(e&&e.message||e,{way:'reload'}); return; }
  const uid=window.__uid;
  const streaming=followsTrace();
  const newId=()=>(crypto&&crypto.randomUUID)?crypto.randomUUID():(Date.now()+'-'+Math.random().toString(36).slice(2));
  const parseBody=async r=>{ const t=await r.text(), j=t.trim().charAt(0)==='{'?JSON.parse(t):null;
    if(r.ok)return j;
    // The chat service's own refusal ends the turn (turn-renderer.js endingFailure): surface its error instead of
    // returning null, which reads as "proxy timeout, keep waiting" and once masked a 413 as an endless spinner.
    const ending=shared.endingFailure(r.status,j);
    return ending?{error:ending,code:(j&&j.code)||''}:null; };
  // The sheets the question is asked on. A chat deleted meanwhile takes no sheets: they start a new one.
  const sheetsOf=async read=>{ try{ return await read(); }
    catch(e){ if(!e||!e.missing||RUN!==myRun)throw e; leaveDeletedChat(); return uploadedSource(token,question,true); } };
  const unsent=(e,what)=>{ if(RUN===myRun) fail((e&&e.message)||what,{way:e&&e.held?'recalc':(e&&e.way)||''}); };
  let source;
  try{ source=await sheetsOf(()=>uploadedSource(token,question)); }
  catch(e){ unsent(e,'the sheets could not be uploaded'); return; }
  if(RUN!==myRun)return;
  STATUS='Understanding your question…'; renderRail();
  if(streaming) UNSUB=()=>retire(ATTEMPT);
  // One request of the turn, with its live trace: the trace is the PRIMARY completion path, since Firebase Hosting ends a
  // request at 60 s while the turn runs on, and its answer then lands on the trace alone. The question names the
  // conversation's stored sheets. A 409 means they were replaced since (another tab, device or the sidebar synced newer
  // ones), a 404 that the chat was deleted: neither request ran, and what its trace says is not the turn's.
  const send=async()=>{ const a=ATTEMPT={id:newId(),pending:true,began:false,erred:null,done:false}, sentAt=Date.now();
    if(streaming) followAttempt(a,uid,myRun);
    keepRunning(a.id); heard();
    let r=null,j=null;
    try{ r=await fetch(CHAT_ENDPOINT,{method:'POST',
      headers:{'content-type':'application/json','Authorization':'Bearer '+token},
      body:JSON.stringify(Object.assign({message:question, history:HISTORY, turnId:a.id, turnKey},
        source, executionRequestFields(ONESHOT_USE)))}); j=await parseBody(r); }catch(_){}
    const moved=!!r&&r.status===409, gone=!!j&&j.code==='conversation_not_found';
    if(RUN!==myRun){ a.pending=false; return {a,j}; }
    if(moved||gone){ retire(a); keepRunning(null); }
    else if(r&&r.ok) sentEditBase();                          // the question was taken on the sheets the turn sent
    a.pending=false;
    a.cut=r?r.status===504:Date.now()-sentAt>shared.TRACE_START_MS;   // the gateway or the network ended it, and the turn runs on
    return {a,j,moved,gone}; };
  // Refused for its sheets, the question is asked once more: a turn carrying the person's own edit uploads the page's
  // sheets, any other asks on the store's, which the page then shows (storeSource); it uploaded its own older copy over the
  // newer one (by code read, 2026-12-17). Once more only: sheets that moved again meanwhile end the turn, and the page
  // holds the store's copy it read, never asking on in a loop while another tab, device or the sidebar keeps syncing.
  const ENDED={};                                             // the turn already ended with its own word
  const asked=async()=>{ let sent=await send();
    if(RUN===myRun&&(sent.moved||sent.gone)){
      try{ if(sent.gone) leaveDeletedChat();
        source=await sheetsOf(()=>sent.gone||ownEdit?uploadedSource(token,question,true):storeSource(token)); }
      catch(e){ unsent(e,'the sheets could not be read'); return ENDED; }
      if(RUN!==myRun)return ENDED;
      STATUS='Understanding your question…'; renderRail();
      sent=await send();
      if(RUN===myRun&&(sent.moved||sent.gone)){ fail(SHEETS_KEPT_CHANGING); return ENDED; }
    }
    // the trace said the request failed while it was out, and the request brought no word of its own
    if(!sent.j&&sent.a.erred&&sent.a===ATTEMPT&&live()) attemptFailed(sent.a,sent.a.erred);
    return sent.j; };
  // No answer came with the request. The service's own refusal ends the turn with its words: they were drawn as the
  // answer, with a warning sign before them, and saved as one (2026-12-24). A request that failed without them is left to
  // the live trace while the trace shows the turn began (turn-renderer.js TRACE_START_MS): Cloud Run's 503 or 429 with no
  // instance starts no turn.
  const unanswered=error=>{ const a=ATTEMPT;
    if(error) fail(error);
    else if(a&&a.done) endFromServer(myRun);
    else if(!streaming){                                      // watchTurn takes the answer the server keeps
      if(!(a&&a.cut)) setTimeout(()=>{ if(live()&&!FAILMSG) fail(NO_RESPONSE); },1000); }   // a page being left cuts its request, and is gone by then
    else if(!(a&&a.began)) setTimeout(()=>{ if(live()&&!FAILMSG&&!(ATTEMPT&&ATTEMPT.began)) fail(NO_RESPONSE); }, shared.TRACE_START_MS); };
  // The request's own body ({reply, traces, history}): the authoritative history, and the end of a turn with no trace.
  asked().catch(()=>null).then(j=>{ if(RUN!==myRun||REVISED||j===ENDED)return;   // a body later than the retry's answer has nothing to add
    if(j&&j.conversation_id) setConversation(j.conversation_id);
    const kept=j?shared.keptAnswer(j,question):null;
    if(kept){ keptAnswerTurn(j,kept); return; }               // the server keeps another answer under this turn's key
    if(!j||(j.error&&!j.reply)){ if(!SETTLED) unanswered(j&&j.error); return; }
    const check=shared.turnCheck(j.traces);
    // A body of another run than the one the page followed live (a request delivered twice, the server keeping this
    // run's answer: a later revision of its analysis, or no key): its sheets and mark are the turn's, in place of the
    // streamed run's, so a turn never holds two runs' sheets.
    if(shared.anotherRun(j.traces,CALLS)){ const streamed=new Set(CALLS.map(c=>c.jobId));
      BOOK=BOOK.filter(s=>s.cls!=='deriv'||!streamed.has(s.executionKey)); VIEWS=VIEWS.filter(v=>!streamed.has(v.executionKey));
      CALLS=[]; if(!RETRYING&&!OWED) CHECK=check; }
    if(shared.endedInFailure(j.traces)){ endInFailure(j.reply); return; }   // the next question is read without the failed one
    if(Array.isArray(j.history)){ HISTORY=revisedTranscript(j.history); HTTPHIST=true; }
    if(check&&!RETRYING&&!OWED){ CHECK=check; if(SETTLED){ renderRail(); saveConvState(); } }   // never over a retry's outcome
    if(Array.isArray(j.traces)) j.traces.forEach(t=>{ const engine=t.engine||{};
      const call=CALLS.find(c=>c.jobId===t.jobId);              // a call the live trace never showed is the body's
      if(!call){ SEEN_CALL.add(t.jobId); CALLS.push({jobId:t.jobId,question:t.question,read_as:t.read_as}); } else if(t.read_as) call.read_as=t.read_as;
      noteDatasetSemantics(engine.dataset_semantics); noteAnalysis(engine.analysis);
      noteExecution(engine.execution,t.jobId); });            // metadata even when views streamed live
    const unsaved=shared.unsavedReason(j.traces); if(unsaved!==UNSAVED){ UNSAVED=unsaved; renderRail(); }
    if(EXEC&&BOOK.some(s=>s.cls==='deriv')) paint();
    if(Array.isArray(j.traces)){ try{renderTurnFromHTTP(j);}catch(error){fail('The answer data could not be loaded.',{way:'reload'});return;}
      if(SETTLED){ const n=BOOK.filter(s=>s.cls==='deriv').length; if(n){ STATUS=answeredStatus(n); renderRail(); } saveConvState(); } }   // body landed AFTER 'done' settled: refresh the settled status + re-persist so a reload restores the real derivation
    takeBodyReply(j.reply);
    if(!SETTLED) markTurnDone();
    else{ if(EXEC) saveConvState();                           // late HTTP metadata upgrades the durable per-sheet provenance
      owedRetry(); }                                          // the mark came with the body, after the turn ended
  });
  watchTurn(myRun);
}
// A question this tab asked and holds no answer to: the page was reloaded, or another chat was opened, while it ran or
// after it failed. One the server may be answering is followed, never asked again; one that was not sent is asked now, and
// one that failed for want of a sign-in, which this page has; one that failed otherwise says so, with its way to ask again.
function resumeTurn(kept,restored){
  if(restored&&question&&TURN_KEY!==kept.key) archiveTurn();
  question=kept.question; try{ sessionStorage.setItem(SS.Q,question); }catch(_){}
  if(!restored) setHeaderTitle(question);
  resetRun(); TURN_KEY=kept.key; LASTQ=question; STATUS='Waiting for the answer…'; paint(); toEnd();
  const signedOut=SIGNED_OUT.test(kept.failed)||(kept.way==='reload'&&!kept.id);   // startTurn: no token, so nothing was sent
  if(kept.failed&&!signedOut){ fail(kept.failed,{way:kept.way==='recalc'?'recalc':''}); return; }
  if(kept.failed||!kept.id){ startRun(); return; }
  const run=++RUN, uid=window.__uid;
  ATTEMPT={id:kept.id,pending:false,began:false,erred:null,done:false,resumed:true};
  if(!followsTrace()){ watchTurn(run); return; }
  UNSUB=()=>retire(ATTEMPT);
  followAttempt(ATTEMPT,uid,run);
  setTimeout(()=>{ if(RUN===run&&!SETTLED&&!FAILMSG&&!(ATTEMPT&&ATTEMPT.began)) endFromServer(run,NO_RESPONSE); }, shared.TRACE_START_MS);
  watchTurn(run);
}
function addCall(uid,c){                                      // an engine call Gemini made this turn — stream its trace into the panel
  CALLS.push(c);
  STATUS='Reading as: “'+c.question+'”…'; renderRail();
  if(!uid||!window.subscribeRun)return;
  const sub=window.subscribeRun(uid,c.jobId,{
    onTransportError:message=>{ TRANSPORT_ERROR=message; STATUS=message; renderRail(); },
    onDatasetSemantics:noteDatasetSemantics,
    onAnalysis:noteAnalysis,
    onExecution:e=>{ if(!e)return; noteExecution(e,c.jobId); paint(); },
    onView:(k,v)=>{ if(!v)return; heard(); const id=c.jobId+'/'+k; if(SEEN.has(id))return; appendView(v,null,c.jobId); SEEN.add(id); },
    onResolve:(k,r)=>{ if(!r||typeof r!=='object'||!r.column)return; heard(); const id=c.jobId+'/'+k; if(SEEN_R.has(id))return; SEEN_R.add(id); appendResolve(r); },
    // reconcile this call's last view with its authoritative result rows (calls stream sequentially, so the
    // most recent deriv sheet is this call's last step). The answer + any clarify are synthesized into REPLY.
    onResult:r=>{ if(!r)return; r=RESULT_WIRE.table(r);
      if(!BOOK.some(s=>s.cls==='deriv'&&!s.stale)) dropStale();   // a data result with no fresh derivation of its own -> retire the prior turn's stale steps; NEVER graft this answer onto them
      const last=BOOK.filter(s=>s.cls==='deriv'&&!s.stale&&s.executionKey===c.jobId).pop();
      if(last){ if(r.columns&&r.columns.length)last.cols=r.columns; last.rows=r.rows; last.columnProvenance=r.column_provenance||last.columnProvenance||[]; last.result=true; if(last.id===ACTIVE)paint(); } else paint(); },
    onCheck:v=>{ CHECK=v; renderRail(); },
    onStatus:status=>{ heard(); c.failed=status==='error'; }, onClarify:()=>{}, onPresent:()=>{}, onError:()=>{},
  });
  callSubs.push(sub);
}
function renderTurnFromHTTP(j){                               // fallback: no RTDB -> build the derivation from the /chat body's traces
  // Validate the complete response BEFORE retiring any streamed sheets. A partial
  // stream is not evidence that all stages arrived. Replace by call identity, not
  // by global last-view position, so retries cannot graft results onto another call.
  j=RESULT_WIRE.decode(j);
  (j.traces||[]).forEach(t=>{
    const eng=t.engine||{};
    if(Array.isArray(eng.views))eng.views=eng.views.map(v=>RESULT_WIRE.table(v));
    if(eng.answer)eng.answer=RESULT_WIRE.table(eng.answer);
  });
  const keys=new Set((j.traces||[]).map(t=>t.jobId).filter(Boolean));
  TRANSPORT_ERROR=null; FAILMSG=null;
  BOOK=BOOK.filter(s=>s.cls!=='deriv'||!keys.has(s.executionKey));
  VIEWS=VIEWS.filter(v=>!keys.has(v.executionKey));
  if(!BOOK.some(s=>s.id===ACTIVE))AUTO=true;
  let rendered=false;
  (j.traces||[]).forEach(t=>{ noteDatasetSemantics((t.engine||{}).dataset_semantics); });
  (j.traces||[]).forEach(t=>{ const eng=t.engine||{};
    noteAnalysis(eng.analysis); const execution=noteExecution(eng.execution,t.jobId);
    if(Array.isArray(eng.views)&&eng.views.length){ eng.views.forEach(v=>{ appendView(v,execution,t.jobId); rendered=true; }); }   // composed query: the full view stack
    else if(eng.sql&&eng.answer&&Array.isArray(eng.answer.rows)){                                                  // typed-AST own-data path returns one SQL + answer, no view stack -> surface it as a single step so the SQL + result are visible
      const agg=/\b(sum|count|avg|min|max)\s*\(/i.test(eng.sql);
      appendView({op:agg?'group_agg':'select', label:'result', columns:eng.answer.columns||[], rows:eng.answer.rows, sql:eng.sql,
        column_provenance:eng.answer.column_provenance||[]},execution,t.jobId); rendered=true; }
    if(eng.answer&&Array.isArray(eng.answer.rows)){
      J=J||{}; J.result=eng.answer; J.unit=eng.unit; if(eng.sql)J.sql=eng.sql;
      const last=BOOK.filter(s=>s.cls==='deriv'&&!s.stale&&s.executionKey===t.jobId).pop();
      if(last){ last.cols=eng.answer.columns||last.cols; last.rows=eng.answer.rows;
        last.columnProvenance=eng.answer.column_provenance||last.columnProvenance||[]; last.result=true; }
    }
  });
  if(!rendered && (j.traces||[]).some(t=>Array.isArray(((t.engine||{}).result||{}).rows))) dropStale();   // a data answer with no derivation at all -> don't leave the prior turn's stale steps showing as this answer's
  if(rendered)paint();                                       // result promotion happens after appendView's last paint
}
// The /chat body's reply is the turn's final text. A streamed reply can end on a stale prefix when a slow
// RTDB write lands after the final one (a first reply was saved as "Your rest", 2026-10-01), so the body's
// reply wins, and a turn that already settled is shown and saved again with it.
function takeBodyReply(reply){
  if(typeof reply!=='string'||!reply||reply===REPLY)return;
  REPLY=reply;
  if(SETTLED&&!FAILMSG){ CONV=REPLY; renderRail(); saveConvState(); }
}
// The answer the server keeps under this turn's key, where the turn's reply says it refused this run's (turn-renderer.js
// keptAnswer: a request delivered twice, the Chrome gate of 417f2d07, 2026-12-17): the turn is the kept answer as a
// reload draws it, its reply, mark, history and workbook. The live trace drew the kept run's sheets where it named the
// kept workbook; any other gives way to the kept one.
function keptAnswerTurn(j,kept){
  const book=kept.analysis||null, list=Array.isArray(j.history)?j.history:null;
  const answered=items=>{ const out=(items||[]).slice(), last=out[out.length-1];   // the turn's own answer ends the transcript
    if(last&&last.role==='assistant') out[out.length-1]={role:'assistant',content:kept.reply}; return out; };
  if(list){ HISTORY=revisedTranscript(answered(list)); HTTPHIST=true; } else if(SETTLED) HISTORY=answered(HISTORY);
  // a turn picked up after a reload saw its trace again in pieces: its workbook is opened whole
  const drawn=sameAnalysis(book,TURN_ANALYSIS)&&!(ATTEMPT&&ATTEMPT.resumed);
  REPLY=kept.reply; if(!RETRYING&&!OWED) CHECK=kept.check||null;
  if(kept.calls) CALLS=kept.calls.slice();
  if(book) TURN_ANALYSIS=Object.assign({},book);
  if(!SETTLED){ CALLS.forEach(c=>{ c.failed=false; }); markTurnDone(); }
  else { CONV=REPLY; try{ sessionStorage.setItem('pr_orch_history', JSON.stringify(HISTORY)); }catch(_){}
    renderRail(); saveConvState(); owedRetry(); }
  if(book&&!drawn) loadAnalysis(book.analysis_id,book.revision);
}
// The engine call the turn ended on failed: the server keeps the turn as failed, with these words, and a reload shows it
// so. The page drew them as the answer (2026-12-24).
function endInFailure(words){
  if(SETTLED) keepRunning(ATTEMPT&&ATTEMPT.id);               // drawn as the answer already, and its record dropped
  CONV=null; fail(words||NO_ANSWER);
}
function markTurnDone(){                                      // the turn finished: settle, show its answer in the rail
  if(SETTLED)return;
  if(!REPLY){ if(!(ATTEMPT&&ATTEMPT.pending)) endFromServer(RUN); return; }   // it ended, and its words are still to come
  if(CALLS.length&&CALLS[CALLS.length-1].failed){ endInFailure(REPLY); return; }
  callSubs.forEach(u=>{try{u();}catch(_){}}); callSubs=[];
  // A recalculation ends with its turn. The control stayed "Recalculating with the latest data", disabled, after the
  // answer had come (Chrome, 2026-12-17): the turn's save brings the store's word on the answer (storeSaysStale).
  RECALCULATING=false; SOURCE_RECALC_ERROR=false;
  FAILMSG=null; FAILWAY=''; SLOW=false; dropRunning();        // an answer that came after all takes a failure's place
  CONV=REPLY;
  settle();
  // If the /chat body was lost to the proxy timeout, the answer came via RTDB — reconstruct this turn's
  // transcript client-side so the NEXT follow-up still has context.
  if(!HTTPHIST) HISTORY=HISTORY.concat([{role:'user',content:question},{role:'assistant',content:REPLY}]);
  try{ sessionStorage.setItem('pr_orch_history', JSON.stringify(HISTORY)); }catch(_){}   // survive a reload of THIS conversation
  if(TRANSPORT_ERROR){recoverTransport();return;}
  const n=BOOK.filter(s=>s.cls==='deriv').length;
  STATUS = n?answeredStatus(n):'Done';
  surfaceUnresolved();                                        // offer master-data sheets for unresolved text columns
  renderRail();
  saveConvState();                                            // persist a renderable snapshot so a reload restores this turn
  owedRetry();                                                // an answer very likely wrong: its retry starts now, in the background
}

// A step's rows did not come over the live trace whole (firebase-init.js watch): the answer stands, and its saved
// workbook is opened in place of the streamed steps. The answer gave way to an error until they were back, and stayed so
// when they could not be read (2026-12-24).
async function recoverTransport(){
  const run=RUN, book=TURN_ANALYSIS; TRANSPORT_ERROR=null;
  STATUS=answeredStatus(BOOK.filter(s=>s.cls==='deriv').length); renderRail(); owedRetry();
  if(book&&await loadAnalysis(book.analysis_id,book.revision))return;
  if(RUN!==run)return;
  ANALYSIS_ERROR=null;
  if(!CONV){ fail('Some result tables could not be recovered. Your question was not run again.',{way:'reload'}); return; }
  SHEETS_NOTE='Some of this answer’s tables could not be loaded. Reload the page to open them.'; paint();
}

async function startRun(){
  // The page now shows this question, not the analysis its link opened on: a reload opened the link again, without it.
  if(urlAnalysis()) try{ history.replaceState({},'',location.pathname+executionQuery()); }catch(_){}
  if(ORCH) keepRunning(null);
  try{ await autosaveRefs(); }                                // reference state is part of this turn: never reason against a stale saved copy
  catch(e){ fail('Your reference data could not be saved, so the question was not asked. '+shared.failureText(e)); return; }
  if(ORCH) return startTurn();                                // orchestrated front door; ?chat=0 falls through to the direct path below, which uses no external LLM
  const myRun=++RUN; READ_AS=null;                           // supersede guard: an old run's async callbacks must not paint
  const live=()=>RUN===myRun&&!SETTLED;
  settleDirty(); const ownEdit=EDITED||RECALC_EDIT; RECALC_EDIT=false;   // the run carries the person's own edit of the sheets
  LASTQ=question; if(EDITED){ syncInputsToSheets(); EDITED=false; renderSourceStatus(); } stampBaseline();   // pick up any input-cell edits; re-baseline what we're about to compute
  let token;
  try{ token=await window.ensureToken(); }
  catch(e){ if(RUN===myRun) fail(e&&e.message||e,{way:'reload'}); return; }
  const uid=window.__uid;
  const jobId=(crypto&&crypto.randomUUID)?crypto.randomUUID():(Date.now()+'-'+Math.random().toString(36).slice(2));
  // (1) kick off the job FIRE-AND-FORGET: on the streaming path the answer arrives via RTDB, not this
  // response. Keep the parsed-body promise so both fallbacks can await it (body reads exactly once).
  const parseBody=async r=>{ try{ if(!r)return null; const txt=await r.text(); return (r.ok&&txt.trim().charAt(0)==='{')?JSON.parse(txt):null; }catch(_){ return null; } };
  let source;
  try{ source=await uploadedSource(token,question); }
  catch(e){ if(RUN===myRun) fail((e&&e.message)||'the sheets could not be uploaded',{way:e&&e.held?'recalc':''}); return; }
  // One body for the job and every re-send of it: the engine answers a repeated jobId only for the same
  // input, and a re-send rebuilt after the stream had named the new conversation was refused 409 (2026-10-04).
  // The body names the conversation's stored sheets. A 409 that names a source hash means they were replaced
  // since: a run carrying the person's own edit uploads the page's sheets, any other takes the store's (storeSource),
  // and asks once more, with that one new body.
  let requestBody=JSON.stringify(Object.assign({question:question,jobId:jobId}, source, executionRequestFields(ONESHOT_USE)));
  const send=()=>fetch(ENDPOINT,{method:'POST',headers:{'content-type':'application/json','Authorization':'Bearer '+token},
                                 body:requestBody});
  let resent=false;
  const ask=async()=>{ const r=await send();
    if(r.ok) sentEditBase();                                  // the question was taken on the sheets the run sent
    if(r.status!==409||resent)return r;
    const refused=await r.clone().json().catch(()=>null);
    if(!refused||!('source_hash' in refused))return r;
    resent=true;
    try{ source=ownEdit?await uploadedSource(token,question,true):await storeSource(token); }
    catch(e){ if(RUN===myRun) fail((e&&e.message)||'the sheets could not be read',{way:e&&e.held?'recalc':''}); return null; }
    requestBody=JSON.stringify(Object.assign({question:question,jobId:jobId}, source, executionRequestFields(ONESHOT_USE)));
    const again=await send();
    if(again.status===409){ if(RUN===myRun) fail(SHEETS_KEPT_CHANGING); return null; }   // asked once more only
    if(again.ok) sentEditBase();
    return again; };
  const httpPromise=ask().then(parseBody).catch(()=>null);
  // Persist the server-authoritative conversation_id — GUARDED to this turn (RUN===myRun) so a slow
  // earlier turn can't clobber a later one — and re-render so the follow-up send button re-enables.
  httpPromise.then(j=>{ if(RUN===myRun&&j&&j.conversation_id){ setConversation(j.conversation_id); renderRail(); } });   // setConversation (not a bare sessionStorage write) so the URL becomes /reason/<id> + a snapshot can save
  // The answer's mark comes with it (the engine's check, one of four levels).
  httpPromise.then(j=>{ if(RUN!==myRun||!j||!j.check)return; CHECK=j.check; renderRail(); if(SETTLED)saveConvState(); });
  // The HTTP body is ATOMIC (result+present+sql together) — the race-free source for present. Stash it and
  // (re)attempt present; tryPresent no-ops until the derivation has settled, so this can't pre-empt streaming.
  httpPromise.then(j=>{ if(RUN!==myRun||!j)return; HTTPJ=j; noteAnalysis(j.analysis); noteExecution(executionOf(j),jobId);
    try{renderFromJSON(j,jobId);}catch(error){fail('The answer data could not be loaded.',{way:'reload'});}
  });
  // (2) live trace -> sheets appear as the engine works.
  if(uid&&window.subscribeRun){
    UNSUB=window.subscribeRun(uid,jobId,{
      onDatasetSemantics:noteDatasetSemantics,
      onAnalysis:noteAnalysis,
      onExecution:e=>{ if(RUN!==myRun||!e)return; noteExecution(e,jobId); paint(); },
      onConversation:c=>{ if(RUN!==myRun||!c)return; setConversation(c); renderRail(); },   // arrives early via the stream — persist + reflect in the URL (mirrors the orchestrated path), reliable even if the HTTP body is lost
      onStatus:st=>{ if(!live())return;
        if(st==='resolving'&&!VIEWS.length&&!RESOLVES.length){ STATUS='Resolving to the world…'; renderRail(); }
        else if(st==='running'&&!VIEWS.length&&!RESOLVES.length){ STATUS=WB.runningMsg; renderRail(); }
        else if(st==='done') markDone(); },
      onResolve:(k,r)=>{ if(!live()||!r||typeof r!=='object'||!r.column||SEEN_R.has(k))return; SEEN_R.add(k); appendResolve(r); if(DONE)markDone(); },
      onView:(k,v)=>{ if(!live()||!v||SEEN.has(k))return; SEEN.add(k); appendView(v,null,jobId); if(DONE)markDone(); },
      onResult:r=>{ if(RUN!==myRun)return; J=J||{}; J.result=RESULT_WIRE.table(r); if(live()){ if(DONE)markDone(); } else if(PRESENT){ tryPresent(); } },
      onTransportError:message=>{ if(RUN!==myRun)return; TRANSPORT_ERROR=message;STATUS=message;renderRail(); },
      onClarify:c=>{ if(!live())return; conversationalReply(Object.assign({question:question,clarify:true},c)); },
      onPresent:()=>{ if(RUN!==myRun)return; PRESENT=true; tryPresent(); },   // real answer, human phrasing -> present it (no-ops until settled + answer in hand)
      onError:e=>{ if(!live())return; fail(e||'the model reported an error'); settle(); },
    });
  }
  // (2b) EARLY FALLBACK: the POST body only arrives when the job is COMPLETE — if it lands and the
  // stream has shown no life shortly after, streaming is unavailable; render the JSON now.
  httpPromise.then(async j=>{
    if(!j||!live()||DONE)return;
    await new Promise(res=>setTimeout(res,3000));             // grace: a merely-lagging stream still wins
    if(!live()||DONE||VIEWS.length||RESOLVES.length)return;
    renderFromJSON(j,jobId);
  });
  // (3) SAFETY NET: if RTDB never reports within ~90s, await/re-drive the POST (cold-start retries).
  setTimeout(async()=>{
    if(!live()||DONE||VIEWS.length)return;
    let j=null;
    for(let a=0;a<5&&!j&&live()&&!DONE;a++){
      try{
        j=a===0?await httpPromise:await ask().then(parseBody);
        if(j)break;
      }catch(_){}
      if(a<4&&live()){ STATUS=WB.warmupMsg; renderRail(); await new Promise(res=>setTimeout(res,4000)); }
    }
    if(!live()||DONE||VIEWS.length)return;
    if(!j){ fail('the model is taking too long to start — please try again in a moment'); return; }
    renderFromJSON(j,jobId);
  },90000);
}

/* ---------------- chat: follow-up questions re-run the workbook ---------------- */
function resetRun(){
  if(UNSUB){try{UNSUB();}catch(_){}UNSUB=null;} clearTimeout(doneTimer);
  // Keep the previous turn's derivation/reference sheets, marked "stale", rather than dropping them now: a
  // data query retires them when it makes its own first sheet (dropStale); a conversational/meta follow-up
  // (answered by Gemini, no sheets of its own) leaves the last derivation on screen — it's usually the subject.
  BOOK.forEach(s=>{ if(s.cls!=='input'&&s.cls!=='master') s.stale=true; });   // master data persists like the user's own tables
  J=null; VIEWS=[]; RESOLVES=[]; SETTLED=false; DONE=false; FAILMSG=null;TRANSPORT_ERROR=null;
  CONV=null; CONVPENDING=false; CONVPROP=null; PRESENT=false; HTTPJ=null; EXEC=null; SRCOPEN=false; SRC_PINNED=false; SRC='py';
  EXEC_BY_KEY=new Map();
  CALLS=[]; SEEN_CALL=new Set(); REPLY=null; HTTPHIST=false; CHECK=null;  // orchestrated turn state (HISTORY persists across turns)
  RETRYING=false; REVISED=false; OWED=false; TURN_KEY=newTurnKey();   // a new live turn: a retry still out belongs to the archived one
  TURN_ANALYSIS=null; ANALYSIS_ERROR=null; SHEETS_NOTE=null; FAILWAY=''; STEPS_OPEN=null;
  SLOW=false; OPENING=''; UNSAVED=''; AGAIN=false;
  callSubs.forEach(u=>{try{u();}catch(_){}}); callSubs=[];
  SEEN=new Set(); SEEN_R=new Set(); AUTO=true;
  STATUS='Understanding your question…'; if(!BOOK.some(s=>s.id===ACTIVE)) ACTIVE=BOOK.length?BOOK[0].id:null;
}
function sendChat(){
  const box=$('chatq'); const q=(box&&box.value||'').trim();
  if(!q||!canFollowUp())return;                               // one run at a time, into this page's own conversation (the send button's gate)
  ONESHOT_USE=null;                                           // an ordinary question returns to the deployment default
  if(!awaitsQuestion()) archiveTurn();
  firstQuestionAsked();
  box.value='';
  question=q; try{ sessionStorage.setItem(SS.Q,q); }catch(_){}
  resetRun(); paint(); toEnd();
  if(box) box.focus();                                        // keep the cursor in the chat box for rapid follow-ups
  startRun();
}
function wireChat(){
  const box=$('chatq'), btn=$('chatsend');
  if(btn) btn.onclick=sendChat;
  if(box) box.addEventListener('keydown',e=>{ if(shared.sendsQuestion(e)){ e.preventDefault(); sendChat(); } });
  const t=$('tabstrip'); if(t){ t.addEventListener('scroll',updateTabArrows); new ResizeObserver(()=>requestAnimationFrame(showTab)).observe(t); }
  if(document.fonts) document.fonts.addEventListener('loadingdone',showTab);
  bindConversationList();
  if(typeof setDrawer==='function')setDrawer(false);
}

/* ---- header title = the conversation's opening question (truncates with … via CSS) ---- */
function setHeaderTitle(q){ const el=$('htitle'); if(el){ el.textContent=q; el.title=q; } document.title='Prereasoner · '+(q.length>40?q.slice(0,40)+'…':q); }

/* ---- conversations drawer (backed by the engine's chat schema; ownership-scoped) ---- */
// The turns the server kept for an open chat (engine/conversations.py TurnStore), merged into this session's snapshot
// (withKeptTurns). A read that fails or takes past TURNS_READ_MS leaves the snapshot as it is: the chat opens as saved.
// The read brings the store's word on the chat's sheets too ({source_hash, stale}: `store`), or null.
const TURNS_READ_MS=4000;
async function serverTurns(cid){
  if(!cid)return null;
  const ctl=typeof AbortController==='function'?new AbortController():null;
  const timer=setTimeout(()=>{ if(ctl)ctl.abort(); },TURNS_READ_MS);
  try{
    const token=await window.ensureToken();
    const r=await fetch(API_BASE+'/api/conversation/turns?id='+encodeURIComponent(cid),
      {headers:{Authorization:'Bearer '+token},signal:ctl?ctl.signal:undefined});
    const j=r.ok?await r.json():null;
    return j&&j.conversation_id===cid?j:null;
  }catch(_){return null;}
  finally{clearTimeout(timer);}
}
async function withServerTurns(st,cid){
  try{ if(sessionStorage.getItem('pr_turns_read')===cid){ sessionStorage.removeItem('pr_turns_read'); return {st,store:null}; } }catch(_){}
  const j=await serverTurns(cid);
  if(!j)return {st,store:null};
  const store=typeof j.source_hash==='string'&&typeof j.stale==='boolean'?{source_hash:j.source_hash,stale:j.stale}:null;
  return {st:withKeptTurns(st,j.turns,cid),store};
}
// A reload in the tab that held the chat draws the sheets the tab keeps and the store's word on the answer. Where another
// tab, device or the sidebar synced newer sheets since (the store's hash is not the one this tab uploaded or opened), the
// page opens the store's copy, once: it drew its own older copy as current, and a question asked on it was refused
// (Chrome, 2026-12-17). A page holding the person's edit not yet recalculated keeps it (heldInputEdits): it is theirs to
// send. Returns whether the page reloads.
async function openedStoreCopy(cid,store){
  storeSaysStale(cid,store.stale);
  const last=uploadRecord();
  if(!store.source_hash||(last&&last.cid===cid&&last.sourceHash===store.source_hash)||heldInputEdits(cid))return false;
  const once=cid+':'+store.source_hash;
  try{ if(sessionStorage.getItem('pr_store_opened')===once)return false; sessionStorage.setItem('pr_store_opened',once); }catch(_){ return false; }
  if(await loadConversation(cid)!==200)return false;
  location.reload(); return true;
}
async function run(){
  FAILMSG=null; FAILWAY='';                                   // the sign-in came after all (reason.html signInCode)
  if(!ownChat()){ await forgetChat(); question=''; SHEETS.length=0; }   // another account's: this page opens its address as a new tab would
  // Nothing to open and nothing to ask (the bare address, in a new tab): the home page. The page asked a question of its
  // own about tables of its own, and saved that as the person's chat (2026-12-24).
  if(!urlConvId()&&!(question&&(SHEETS.length||SHEET_HANDOFF.waiting(SS.TABLES)))){ location.replace('/'+executionQuery()); return; }
  // Deep link: landing on /reason/<id> in a session that isn't that conversation -> load it, then reload so
  // the module-level SHEETS/question pick it up. (A normal home->reason flow has no id in the URL.)
  const linkedAnalysis=urlAnalysis();
  if(urlConvId()) STATUS='Opening this chat…';
  if(linkUnopened()){
    const status=await loadConversation(urlConvId());
    if(status===null)return;   // the user selected another chat while the request was pending
    if(status===200){location.reload();return;}
    // Not opened: this page shows nothing of the session's previous conversation (its question, its sheets) and asks
    // nothing (canFollowUp), so a follow-up typed here cannot go into it.
    question=''; SHEETS.length=0; bindConversationList();
    if(embedded()) fail(status===404?CHAT_GONE:status===401?PAGE_ENDED:'This chat could not be loaded. Check your connection, then try again.',{way:'reload'});
    else if(status===404){
      // Deleted, or never this account's (the server answers both alike): the session forgets the conversation it held.
      ['pr_conversation_id','pr_conv_state','pr_orch_history'].forEach(k=>{ try{ sessionStorage.removeItem(k); }catch(_){} });
      fail('This chat was not found. It may have been deleted, or belong to another account.',{way:'home'});
    }else fail('This conversation could not be loaded. Check your connection, then try again.',{way:'reload'});
    return;
  }
  // Sheets too large for sessionStorage wait in IndexedDB (SHEET_HANDOFF); without them there is nothing to analyze.
  if(SHEET_HANDOFF.waiting(SS.TABLES)){
    const handed=await SHEET_HANDOFF.get(SS.TABLES).catch(()=>null);
    if(!handed||!handed.length){
      // The browser dropped its copy: the chat's sheets are the server's too, read again once (2026-12-24).
      const cid=convId(); let tried=null;
      try{ tried=sessionStorage.getItem('pr_sheets_reread'); if(cid) sessionStorage.setItem('pr_sheets_reread',cid); }catch(_){}
      if(cid&&tried!==cid){ const status=await loadConversation(cid); if(status===null)return; if(status===200){ location.reload(); return; } }
      fail('Your sheets could not be read in this browser. Attach them again.',{way:'home'}); return;
    }
    try{ sessionStorage.removeItem('pr_sheets_reread'); }catch(_){}
    SHEETS.push(...handed);
  }
  // A reopened conversation's sheets are its stored snapshot until the user edits them: fingerprint them now.
  try{ await settleUploadRecord(); }catch(_){}
  // restore ORCH context ONLY when resuming an existing conversation (same guard the snapshot restore uses
  // below) — a fresh conversation must never inherit another conversation's transcript.
  try{ if(convId()){ const h=sessionStorage.getItem('pr_orch_history'); if(h){ const a=JSON.parse(h); if(Array.isArray(a)) HISTORY=a; } } }catch(_){}
  wireChat(); wireGrid(); setHeaderTitle(question); seedInputs(); if(!embedded()) MASTER_READY=loadMaster();
  window.addEventListener('beforeunload', e=>{ if(BOOK.some(s=>s.cls==='master'&&s.dirty)){ e.preventDefault(); e.returnValue=''; } });  // guard unsaved master edits
  // RESTORE the saved snapshot (turns + derived sheets + result) instead of re-running the model. Only when it
  // belongs to THIS conversation; otherwise fall through to a fresh run (a brand-new conversation, or no snapshot yet).
  let restored=false;
  try{ const s=sessionStorage.getItem('pr_conv_state'); let st=s?JSON.parse(s):null;
    // The chat's turns are the server's: another tab or device, or a turn that settled after its page went, may have
    // added one since this session saved its snapshot (loadConversation merged them when it opened the chat).
    if(urlConvId()&&convId()===urlConvId()){ const read=await withServerTurns(st,convId()); st=read.st;
      if(read.store&&await openedStoreCopy(convId(),read.store))return; }
    if(st&&st.cid&&st.cid===convId()){
    restored=restoreConvState(st);
    if(!restored){
      // The latest turn that made an analysis: a snapshot whose last turn was a clarification or an
      // error has none of its own, and the page stopped at "needs recovery" with every earlier
      // answer still on the server (2026-10-04).
      const analysis=st.viewedAnalysis||(Array.isArray(st.turns)?st.turns:[]).slice().reverse()
        .map(turn=>turn&&turn.analysis).find(Boolean);
      // An incompatible snapshot must not trigger another paid model run or
      // silently replace dirty reference data. Recover only durable derivations.
      // A chat the server holds turns of that this snapshot does not show opens with them all, and the latest turn's
      // analysis when one made any (its sheets are not this snapshot's).
      const local=(st.sheets||[]).filter(item=>item.cls==='master');
      if((analysis||st.behind)&&restoreConvState({...st,behind:false,compacted:false,sheets:local})){
        if(analysis&&!linkedAnalysis)await loadAnalysis(analysis.analysis_id,analysis.revision); restored=true;
      }else{fail('This chat could not be drawn as it was saved. It is kept as it is.',{way:'reload'});return;}
    }
  } }catch(error){fail('This chat could not be drawn as it was saved. It is kept as it is.',{way:'reload'});return;}
  await restoreInputEdits();                                  // the person's edit not yet recalculated, over the stored sheets
  if(linkedAnalysis){
    // The chat opens at the answer the link names, its workbook at the left, its steps under it. It showed that answer
    // alone, without its mark, what it was read as or the rest of the chat ("Open full analysis", 2026-12-25). The link is
    // enough where nothing of the chat was kept: the opening question is never asked again (and billed) to open one.
    if(!restored){SETTLED=true;DONE=true;STATUS='';}
    const drawn=await loadAnalysis(linkedAnalysis.analysis_id,linkedAnalysis.revision,{focusTurn:true,persist:false});
    if(drawn===false&&!restored&&ANALYSIS_ERROR){ ANALYSIS_ERROR=null; fail('That workbook could not be opened.',{way:'reload'}); }
    return;
  }
  const running=ORCH?runningQuestion():null;
  if(running){
    if(!((TURN_KEY===running.key&&SETTLED&&!FAILMSG)||CHAT.some(t=>t.key===running.key&&!t.failed))){ resumeTurn(running,restored); return; }
    dropRunning();                                            // answered while the page was away: its answer is on the screen
  }
  if(!restored){
    if(embedded()) awaitQuestion();
    else if(urlConvId())await recoverStoredAnalysis();
    else startRun();  // A fresh Home submission can already have a pre-synced id in sessionStorage.
  }
  if(embedded()) takeNewerSheets();
}
try{ fetch(ENDPOINT,{method:'GET',cache:'no-store'}).catch(()=>{}); }catch(_){}   // pre-warm the scale-to-zero backend
