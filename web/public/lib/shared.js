// shared.js — helpers shared by every page. CLASSIC script (not a module) so the pages'
// inline <script> blocks can call these directly: load it with <script src="lib/shared.js">
// BEFORE any inline script that uses it.

// Where the pages talk to the engine. '' = same origin, i.e. the /api/** rewrite in
// firebase.json (Firebase Hosting -> the "prereasoner-api" Cloud Run service).
// LOCAL DEV: the Firebase Hosting emulator proxies /api/** to the DEPLOYED Cloud Run
// service, not to localhost — so to test against a locally running engine, run once
// in the browser console:  localStorage.setItem('pr_api_base','http://localhost:8080')
// (the engine sends permissive CORS). Remove the key to return to same-origin.
// SECURITY: the override is honored ONLY on localhost. In production the destination is always
// same-origin, so a signed-in user's Firebase ID token can never be redirected to an off-origin
// host by a stray localStorage write (mirrors the dev-host gate in firebase-init.js / config.js).
const API_BASE = ((location.hostname === 'localhost' || location.hostname === '127.0.0.1')
  && localStorage.getItem('pr_api_base')) || '';

// A URL-selected deterministic backend is a request preference, never a mutable global setting.
// The short browser names are intentionally the public contract: sql, py, and both.
const EXECUTION_USE = (()=>{
  const raw=(new URLSearchParams(location.search).get('use')||'').trim().toLowerCase();
  if(raw==='sql')return 'sql';
  if(raw==='py'||raw==='python')return 'py';
  if(raw==='both'||raw==='verify')return 'both';
  return raw || null; // Let request validation reject unknown modes instead of silently ignoring them.
})();
function executionQuery(search=''){
  const params=new URLSearchParams(search);
  if(EXECUTION_USE)params.set('use',EXECUTION_USE);
  const query=params.toString();
  return query ? '?'+query : '';
}
// `override` serves a ONE-OFF backend choice (the workbook's "run both and compare").
// It is deliberately not written back to EXECUTION_USE, so the conversation returns to the
// deployment default on the next turn instead of silently pinning itself to one backend.
function executionRequestFields(override){ const use=override||EXECUTION_USE; return use ? {use} : {}; }

// sessionStorage keys — the only state handed between pages (tables, question, clarify payload).
const SS = {
  TABLES: 'pr_world_tables',          // JSON [{name,data}] — every attached sheet, CSV text
  Q: 'pr_world_q',                    // the question being asked
  PENDING_SHEETS: 'pr_pending_sheets',// JSON [{name,data}] — Google Sheets import -> home
  PENDING_Q: 'pr_pending_q',          // the typed prompt preserved across the Sheets picker round-trip
  RETURN_TO: 'pr_return_to',          // home route (/, /sheets, /excel, /csv) the picker returns to
  HOME_DRAFT: 'pr_home_draft',        // attachments preserved across the sign-in redirect
  AUTH_ACTION: 'pr_auth_action',      // ask | google-sheets — resumed after redirect
  ENTRY_ROUTE: 'pr_entry_route',      // landing route New chat returns to
  SOURCE_INFO: 'pr_source_info',      // source hash/kind for the result freshness control
  UPLOADED: 'pr_uploaded',            // {cid, sourceHash, fingerprint} of the sheets the conversation stores
  EDITS: 'pr_input_edits',            // JSON [{si,name,data}] — the person's input edits not yet recalculated, one a conversation (inputEditsName)
  EDITS_OF: 'pr_input_edits_of'       // "<uid> <conversation id>" of the one record a page from before 2026-12-20 kept under EDITS
};

// The attached sheets (SS.TABLES, SS.HOME_DRAFT, SS.PENDING_SHEETS) travel between this tab's pages in
// sessionStorage when they fit. It holds about 5 MB, and a 9 MB upload was answered with the demo tables
// instead (2026-10-05). Sheets that do not fit wait in IndexedDB under this tab's key; sessionStorage keeps
// the key as `<name>:idb`. A day-old entry is removed on the next store.
const SHEET_HANDOFF = (() => {
  const DB = 'prereasoner-handoff', STORE = 'sheets', DAY_MS = 24 * 3600 * 1000;
  const marker = name => name + ':idb';
  function quota(error){ return !!error && (error.name === 'QuotaExceededError' || error.code === 22 || error.code === 1014); }
  function open(){
    return new Promise((resolve, reject) => {
      const request = indexedDB.open(DB, 1);
      request.onupgradeneeded = () => request.result.createObjectStore(STORE);
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  }
  async function transact(mode, work){
    const db = await open();
    try {
      return await new Promise((resolve, reject) => {
        const transaction = db.transaction(STORE, mode), request = work(transaction.objectStore(STORE));
        transaction.oncomplete = () => resolve(request && request.result);
        transaction.onerror = transaction.onabort = () => reject(transaction.error);
      });
    } finally { db.close(); }
  }
  function tabKey(name){
    let tab = sessionStorage.getItem('pr_tab_id');
    if (!tab) { tab = Date.now().toString(36) + Math.random().toString(36).slice(2); sessionStorage.setItem('pr_tab_id', tab); }
    return tab + ':' + name;
  }
  async function clear(name){
    const key = sessionStorage.getItem(marker(name));
    sessionStorage.removeItem(name); sessionStorage.removeItem(marker(name));
    if (key) await transact('readwrite', store => store.delete(key));
  }
  // The sheet pointer and conversation metadata change together. Keep the prior values until
  // a complete copy is available, even when storing a large workbook asynchronously.
  async function put(name, tables, {current=()=>true, fields={}}={}){
    const pointer=marker(name);
    function publish(text,key){
      if(!current())return false;
      const next={[name]:text,[pointer]:key,...fields};
      const previous=new Map(Object.keys(next).map(k=>[k,sessionStorage.getItem(k)]));
      function assign(entries){
        for(const [k,v] of entries) if(v==null) sessionStorage.removeItem(k);
        for(const [k,v] of entries) if(v!=null) sessionStorage.setItem(k,v);
      }
      try{assign(Object.entries(next));}
      catch(error){
        for(const k of previous.keys()) sessionStorage.removeItem(k);
        assign(previous);
        throw error;
      }
      const old=previous.get(pointer);
      if(old&&old!==key)transact('readwrite',store=>store.delete(old)).catch(()=>{});
      return true;
    }
    try{return publish(JSON.stringify(tables),null);}
    catch(error){if(!quota(error))throw error;}
    const key=tabKey(name)+':'+crypto.randomUUID(),now=Date.now();
    await transact('readwrite',store=>{
      store.openCursor().onsuccess=event=>{
        const cursor=event.target.result;
        if(!cursor)return;
        if(!cursor.value||!(now-cursor.value.at<DAY_MS))cursor.delete();
        cursor.continue();
      };
      return store.put({tables,at:now},key);
    });
    let accepted=false;
    try{accepted=publish(null,key);return accepted;}
    finally{if(!accepted)await transact('readwrite',store=>store.delete(key)).catch(()=>{});}
  }
  // The stored sheets, or null when none were handed over.
  async function get(name){
    const raw = sessionStorage.getItem(name);
    if (raw) { try { const tables = JSON.parse(raw); if (Array.isArray(tables)) return tables; } catch (_) {} }
    const key = sessionStorage.getItem(marker(name));
    if (!key) return null;
    const value = await transact('readonly', store => store.get(key));
    return value && Array.isArray(value.tables) ? value.tables : null;
  }
  // Whether sheets wait in IndexedDB (read them with `get`).
  function waiting(name){ return !sessionStorage.getItem(name) && !!sessionStorage.getItem(marker(name)); }
  return {put, get, clear, waiting};
})();

// The person's input edits not yet recalculated (workbook.js storeInputEdits), one record for each account's conversation
// in this tab, named "<SS.EDITS> <uid> <conversation id>". `of` ("<uid> <conversation id>") drops that conversation's
// record; with none, every record of the tab goes (New chat, sign-out), the one a page from before 2026-12-20 kept too.
// How many times every record of the tab went: a write owed from before is refused (workbook.js storeInputEdits).
let INPUT_EDITS_DROPPED = 0;
function inputEditsName(of){ return SS.EDITS + ' ' + of; }
function forgetInputEdits(of){
  if (!of) INPUT_EDITS_DROPPED++;
  const names = new Set(of ? [inputEditsName(of)] : [SS.EDITS]);
  try {
    if (!of) {
      sessionStorage.removeItem(SS.EDITS_OF);
      for (let i = 0; i < sessionStorage.length; i++) {
        const name = (sessionStorage.key(i) || '').replace(/:idb$/, '');
        if (name.startsWith(SS.EDITS + ' ')) names.add(name);
      }
    }
  } catch (_) {}
  return Promise.all([...names].map(name => SHEET_HANDOFF.clear(name).catch(() => {})));
}

// HTML-escape for TEXT NODES (& < >). NOT safe inside an attribute value — use escAttr there.
function esc(s){return (s==null?'':s+'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}
// HTML-escape for a double-quoted ATTRIBUTE value: also neutralize " (and ') so a crafted cell/name
// can't break out of e.g. title="…" and inject an event handler (attribute-injection XSS).
function escAttr(s){return esc(s).replace(/"/g,'&quot;').replace(/'/g,'&#39;');}

// Quote-aware CSV parse: "Dominguez, Mcmillan and Donovan" is ONE cell.
function parseCSV(t){
  const rows=[];let row=[],cur='',q=false;t=(t||'').replace(/\r/g,'');
  for(let i=0;i<t.length;i++){const ch=t[i];
    if(q){ if(ch==='"'){ if(t[i+1]==='"'){cur+='"';i++;} else q=false; } else cur+=ch; }
    else if(ch==='"')q=true;
    else if(ch===','){row.push(cur);cur='';}
    else if(ch==='\n'){row.push(cur);if(row.some(x=>x.trim()!==''))rows.push(row);row=[];cur='';}
    else cur+=ch;}
  row.push(cur);if(row.some(x=>x.trim()!==''))rows.push(row);
  return {cols:(rows[0]||[]).map(s=>s.trim()),rows:rows.slice(1)};}

// The SQL table name the server derives from a sheet's file name (for token colouring).
function slug(n,i){return ((n||'').replace(/\.csv$/i,'').replace(/[^0-9A-Za-z_]+/g,'_').replace(/^_+|_+$/g,'').toLowerCase())||('t'+i);}

// Split SQL on whitespace but keep "quoted identifiers" / 'literals' (which may contain spaces).
function sqlTokens(sql){
  const toks=[];let cur='',q=null;
  for(const ch of (sql||'')){ if(q){cur+=ch;if(ch===q)q=null;} else if(ch==='"'||ch==="'"){q=ch;cur+=ch;} else if(/\s/.test(ch)){if(cur){toks.push(cur);cur='';}} else cur+=ch; }
  if(cur)toks.push(cur);return toks;
}

// Human labels for the engine's view ops (the decomposition breadcrumb).
const OPLBL={filter:'filter',time_filter:'time filter',having:'having',join:'join',world_join:'world',world_filter:'world filter',group_agg:'aggregate',yoy:'YoY growth',running:'running total',divide:'ratio',share:'share',topn:'top-N',sort:'sort'};
function oplabel(op){return OPLBL[op]||op;}

// UI constants: the transport play/pause icons and the small "reasoning" spinner.
const PLAY='<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor"><polygon points="6,4 6,20 20,12"/></svg>';
const PAUSE='<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="5" width="4" height="14"/><rect x="14" y="5" width="4" height="14"/></svg>';
const SPINNER='<span class=spin></span>';
