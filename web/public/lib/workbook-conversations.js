// workbook-conversations.js — conversation URL, history drawer, and persisted workbook snapshots.
// Classic script loaded before workbook.js; functions resolve workbook state from the shared global environment.

function convId(){ try{ return sessionStorage.getItem('pr_conversation_id')||null; }catch(_){ return null; } }
function urlConvId(){ const m=(location.pathname||'').match(/\/(?:reason|embed)\/(c_[0-9a-f]{32})/i); return m?m[1]:null; }
// The address names a conversation this session does not hold: its link is being opened, or could not be. Such a page
// holds no conversation, so nothing is asked on it (a deleted conversation's link kept the session's previous
// conversation, and the follow-ups typed there went into it, 2026-12-14).
function linkUnopened(){ const id=urlConvId(); return !!id&&id!==convId(); }
// Whether the chat this tab holds is the signed-in account's. One asked on the home page before anybody signed in is
// whoever's signs in for it. The tab outlives a sign-in: the page drew one person's chat to the next (2026-12-24).
function ownChat(){
  const uid=window.__uid; let owner=null;
  try{ owner=sessionStorage.getItem(SS.OWNER); if(uid&&!owner)sessionStorage.setItem(SS.OWNER,uid); }catch(_){}
  return !uid||!owner||owner===uid;
}
// A follow-up attaches to this page's conversation: one whose id has landed (a new conversation's arrives with its first
// answer, else the follow-up would start another), or one whose last turn failed and is asked again.
let recoveringAnalysis=false;
function canFollowUp(){ return !recoveringAnalysis&&!linkUnopened()&&!(FAILWAY==='home'&&urlConvId())&&!!((SETTLED&&convId())||FAILMSG); }
function urlAnalysis(){
  try{
    const params=new URLSearchParams(location.search),id=params.get('analysis_id')||'',raw=params.get('revision')||'';
    const revision=Number(raw);
    return /^a_[0-9a-f]{32}$/.test(id)&&/^\d+$/.test(raw)&&Number.isInteger(revision)
      &&revision>=1&&revision<=1000000 ? {analysis_id:id,revision} : null;
  }catch(_){return null;}
}
function sourceKind(tables){
  const kinds=(tables||[]).map(t=>(t&&t.source&&t.source.kind)||(t&&t.import&&t.import.source)||'');
  if(kinds.some(k=>/^google-sheets/.test(k)))return 'google-sheets';
  if(kinds.some(k=>k==='example'))return 'example';
  if(kinds.some(k=>k==='excel'||k==='xlsx'))return 'excel';
  return kinds.some(Boolean)?kinds.find(Boolean):'upload';
}
// The source record names its conversation, and whether its answer is stale is the store's word (the response's
// `stale`: engine/conversations.py _answer_stale). The record held hashes the tab kept across conversations: arriving
// home after one and asking, the next one's snapshot carried the first one's hash, and 75 of the gate account's 86
// conversations offered "Answer is stale. Recalculate" (the eleventh outside review, 2026-12-17).
function conversationSourceFields(j){
  const info={cid:j.conversation_id,kind:sourceKind(j.tables),stale:!!j.stale};
  // A fresh fingerprint will be computed from the actual workbook after opening.
  const uploaded=j.source_hash?JSON.stringify({cid:j.conversation_id,sourceHash:j.source_hash,fingerprint:'',names:storedNames(j.tables)}):null;
  return {[SS.SOURCE_INFO]:JSON.stringify(info),[SS.UPLOADED]:uploaded};
}

/* ---- upload once (2026-10-02): the sheets go to the conversation when they change; a question names
   them by conversation and source hash instead of carrying every row ---- */
async function sheetsFingerprint(){
  const bytes=new TextEncoder().encode(JSON.stringify(SHEETS.map(s=>{
    const origin=s.import&&s.import.sourceRows?s.import:null;
    return [s.name,s.data,origin?[origin.sourceSheet,origin.sourceRange,origin.sourceRows,
      (origin.columnBindings||[]).map(b=>[b.name,b.column]),origin.titles||null]:null];
  })));
  const hash=await crypto.subtle.digest('SHA-256',bytes);
  return Array.from(new Uint8Array(hash),b=>b.toString(16).padStart(2,'0')).join('');
}
function uploadRecord(){try{return JSON.parse(sessionStorage.getItem(SS.UPLOADED)||'null');}catch(_){return null;}}
// The sheets a conversation stores as the page holds them: each called what its person called it. The store's own name for
// it stays in the upload record (storedName): a chat opened again showed "Q3 Sales" as "q3_sales" (2026-12-25).
function ownSheets(tables){ return (tables||[]).map(({display_name,...sheet})=>({...sheet,name:display_name||sheet.name})); }
function storedNames(tables){ return (tables||[]).map(sheet=>sheet.name); }
// The name the store keeps the page's sheet `at` by, which is the engine's name for it: "Q3 Sales" is "q3_sales" there.
// The upload record holds it, from the store's sheets or from the upload's answer. Compared by the page's own name, an
// edit kept for "Orders" found no sheet when its chat was opened again, and another tab's edit of it was overwritten
// (2026-12-24).
function storedName(at){
  const last=uploadRecord(), names=last&&last.cid===convId()&&last.names;
  return names&&names.length===SHEETS.length?names[at]:(SHEETS[at]||{}).name;
}
// A reopened conversation's sheets, as the page loaded them, are its stored snapshot.
async function settleUploadRecord(){
  const last=uploadRecord();
  if(!last||last.fingerprint||last.cid!==convId())return;
  last.fingerprint=await sheetsFingerprint();
  try{sessionStorage.setItem(SS.UPLOADED,JSON.stringify(last));}catch(_){}
}
// The one upload of the sheets to a conversation (a new one when cid is empty); the engine prepares them as it
// answers, so the home page sends them when they are picked and the first question finds them prepared. The upload names
// the stored sheets the page's copy came from (its upload record: the copy it opened, adopted or last sent), and a store
// another tab, device or the sidebar has synced since refuses it, 409 with the stored hash (`movedTo`): a tab holding an
// older copy sent it whole over the newer one, and the other tab's cells went back without a word (the e97ce2b5 gate,
// 2026-12-18). uploadedSource then merges the person's edit into the stored sheets (workbook.js mergeMovedSheets).
async function syncSheets(token,cid,question,fingerprint){
  if(typeof uploadingSheets==='function')uploadingSheets();
  const last=uploadRecord(),base=cid&&last&&last.cid===cid&&last.sourceHash?last.sourceHash:'';
  // the body measured as sent (upload-limits.js syncBody: its bytes against syncBytes, gzip-compressed where the browser
  // compresses, against requestBytes): refused here, in words, before the engine refuses the whole body
  const {body,headers}=await globalThis.syncBody(
    JSON.stringify(Object.assign({id:cid||'',question:question||'',tables:SHEETS},base?{base_hash:base}:{})),
    limit=>new Error('the sheets are larger than one upload holds ('+limit/1048576+' MB); remove a table or some of its rows'));
  const r=await fetch(API_BASE+'/api/conversation/sync',{method:'POST',
    headers:Object.assign({'content-type':'application/json','Authorization':'Bearer '+token},headers),
    body});
  const j=await r.json().catch(()=>({}));
  if(r.status===409&&j.source_hash)throw Object.assign(new Error('The sheets changed again in another tab, on another '
    +'device or in the sidebar while yours were sent. Ask again to send yours with their changes.'),{movedTo:j.source_hash});
  if(!r.ok||!j.conversation_id||!j.source_hash)
    throw Object.assign(new Error(j.error||'the sheets could not be uploaded — please try again'),{missing:!!cid&&r.status===404});   // the chat was deleted
  try{sessionStorage.setItem(SS.UPLOADED,JSON.stringify({cid:j.conversation_id,sourceHash:j.source_hash,fingerprint,names:j.names}));}catch(_){}
  return {conversation_id:j.conversation_id,source_hash:j.source_hash,stale:j.stale};
}
async function uploadedSource(token,question,force){
  const fingerprint=await sheetsFingerprint(),cid=convId(),last=uploadRecord();
  if(!force&&last&&last.cid===cid&&last.sourceHash&&last.fingerprint===fingerprint){
    if(typeof acceptedInputs==='function')acceptedInputs(cid);
    return {conversation_id:cid,source_hash:last.sourceHash};
  }
  if(embedded())return storeSource(token);                    // the site it is embedded in sends the sheets, never the page
  let source;
  try{ source=await syncSheets(token,cid,question,fingerprint); }
  catch(e){
    if(!e||!e.movedTo||typeof mergeMovedSheets!=='function')throw e;
    // The store moved since the page's copy: the person's edit is merged into the stored sheets and sent on their hash,
    // asked once more only (a second refusal ends the turn with its own words). A merge that would put the person's
    // cells over the other copy's changes ends the turn instead, saying so (`held`), and Recalculate sends them.
    await mergeMovedSheets(token,cid);
    source=await syncSheets(token,cid,question,await sheetsFingerprint());
  }
  setConversation(source.conversation_id);
  if(typeof acceptedInputs==='function')acceptedInputs(source.conversation_id);   // the store took the page's edit
  storeSaysStale(source.conversation_id,source.stale);      // the sync says at once what a reload would
  return {conversation_id:source.conversation_id,source_hash:source.source_hash};
}
// The sheets conversation convId() stores, which a question names when the page's copy was replaced since (another tab,
// device or the sidebar synced newer ones): a question asked on the page's older copy was refused, and the page
// uploaded that copy over the newer one (by code read, 2026-12-17). With `adopt` (the default) the page takes them as
// its own, shown in place of its input sheets, and its upload record names them; without (the page holds the person's
// edit, which stays theirs to send) only the hash is read. Draws the store's word on the answer either way.
async function storeSource(token,{adopt=true}={}){
  const cid=convId(),j=await storedSheets(token,cid);
  if(adopt)await takeStoredSheets(cid,j);
  storeSaysStale(cid,!!j.stale);
  return {conversation_id:cid,source_hash:j.source_hash};
}
// The sheets conversation `cid` stores, as GET /api/conversation gives them: {source_hash, tables, stale, ...}.
async function storedSheets(token,cid){
  const r=await fetch(API_BASE+'/api/conversation?id='+encodeURIComponent(cid),{headers:{Authorization:'Bearer '+token}});
  const j=r.ok?await r.json().catch(()=>null):null;
  if(!j||j.conversation_id!==cid||!j.source_hash||!Array.isArray(j.tables))
    throw Object.assign(new Error('the chat’s sheets could not be read — please try again'),{missing:r.status===404});
  if(convId()!==cid)throw new Error('another conversation is open');
  return j;
}
// The page takes stored sheets `j` as its own: shown in place of its input sheets, the copy its upload record names.
async function takeStoredSheets(cid,j){
  SHEETS.splice(0,SHEETS.length,...ownSheets(j.tables));
  try{sessionStorage.setItem(SS.UPLOADED,JSON.stringify({cid,sourceHash:j.source_hash,fingerprint:'',names:storedNames(j.tables)}));}catch(_){}
  if(typeof adoptStoredInputs==='function')adoptStoredInputs();
  await settleUploadRecord();
  await SHEET_HANDOFF.put(SS.TABLES,SHEETS,{current:()=>convId()===cid}).catch(()=>{});
}
// One sheet's three copies, each {cols, rows} as parseCSV reads them: `base`, the copy the person edited; `mine`, the
// person's copy now; `theirs`, the store's now. Every cell the person changed goes on theirs, every other cell stays
// theirs, and rows the person added follow theirs' rows. `changed` lists the cells only the other copy changed (the page
// says what came from it), `both` the cells both changed (the person's kept: the page then shows them before sending),
// `added` the rows the other copy added. {held:'columns'} when the columns differ on any side, {held:'rows'} when either
// side removed rows or a row the person edited is not proved the same record there.
// Only merge at the original position if all untouched cells still match and at least one
// is nonempty. A unique sequence number can stay put while the adjacent records are sorted.
// Never guess a moved row from a partial value match.
function mergeSheet(base,mine,theirs){
  const same=(a,b)=>a.length===b.length&&a.every((v,i)=>v===b[i]),n=base.rows.length,w=base.cols.length;
  if(!same(base.cols,mine.cols)||!same(base.cols,theirs.cols))return {held:'columns'};
  if(mine.rows.length<n||theirs.rows.length<n)return {held:'rows'};
  const at=(rows,r,c)=>rows[r]&&rows[r][c]!=null?String(rows[r][c]):'';
  const edited=[];
  for(let r=0;r<n;r++)for(let c=0;c<w;c++)if(at(mine.rows,r,c)!==at(base.rows,r,c)){edited.push(r);break;}
  const inPlace=r=>{                                           // every cell of row r the person left alone the same there
    let held=false;
    for(let c=0;c<w;c++){
      const b=at(base.rows,r,c);
      if(at(mine.rows,r,c)!==b)continue;
      if(at(theirs.rows,r,c)!==b)return false;
      if(b)held=true;
    }
    return held;
  };
  if(!edited.every(inPlace))return {held:'rows'};
  const rows=theirs.rows.map(row=>row.slice()),changed=[],both=[];
  for(let r=0;r<n;r++)for(let c=0;c<w;c++){
    const b=at(base.rows,r,c),m=at(mine.rows,r,c),t=at(theirs.rows,r,c);
    if(m===b){ if(t!==b)changed.push({r,c,from:b,to:t}); continue; }
    if(t!==b&&t!==m)both.push({r,c,theirs:t,mine:m});
    while(rows[r].length<c)rows[r].push('');
    rows[r][c]=m;
  }
  for(let r=n;r<mine.rows.length;r++)rows.push(mine.rows[r].slice());
  return {cols:theirs.cols.slice(),rows,changed,both,added:theirs.rows.length-n};
}
// The store's word on whether conversation `cid`'s shown answer is stale (a save's, a sync's or an open's `stale`:
// engine/conversations.py _answer_stale), kept in the page's own conversation's record: a word about another
// conversation is not this page's, and never changes or clears its record. The page's own sign of an edit not yet
// synced (workbook.js EDITED) stands beside it.
function storeSaysStale(cid,stale){
  if(typeof stale!=='boolean'||!cid||cid!==convId())return;
  const record=currentSourceInfo(),info=record.cid===cid?record:{};
  info.cid=cid;info.stale=stale;
  try{sessionStorage.setItem(SS.SOURCE_INFO,JSON.stringify(info));}catch(_){}
  if(typeof renderSourceStatus==='function')renderSourceStatus();
}
// A conversation reads only its own record: one another conversation of this tab wrote says nothing of it.
function currentSourceInfo(){try{const info=JSON.parse(sessionStorage.getItem(SS.SOURCE_INFO)||'{}')||{};return info.cid&&info.cid===convId()?info:{};}catch(_){return {};}}
// Give the live conversation a stable, shareable URL: /reason/<conversationId>. Persists the id + rewrites the
// address bar in place (no reload) so refresh, back/forward, and copy-link all land on THIS conversation.
function setConversation(cid){
  if(!cid||typeof cid!=='string') return;
  try{ sessionStorage.setItem('pr_conversation_id', cid); }catch(_){}
  if(urlConvId()!==cid){ try{ history.replaceState({}, '', '/reason/'+cid+executionQuery()); }catch(_){} }
  const b=$('chatsend'); if(b) b.disabled=!canFollowUp();   // now that the id landed, a follow-up can safely attach to this conversation
}
async function listConversations(before){
  try{ const tk=await window.ensureToken();
    const url=API_BASE+'/api/conversations?limit=50'+(before?'&before='+encodeURIComponent(before):'');
    const r=await fetch(url,{headers:{Authorization:'Bearer '+tk}});
    if(!r.ok) throw new Error('Could not load your chats.'); const j=await r.json();
    return {conversations:j.conversations||[],next_cursor:j.next_cursor||null};
  }catch(error){ return {conversations:[],next_cursor:null,error:window.PrereasonerTurnRenderer.failureText(error)}; }
}
// Home history, the workbook drawer and a direct link all load through the same owner.
let conversationLoad=0;
if(typeof window.addEventListener==='function')window.addEventListener('pagehide',()=>{conversationLoad++;});
async function loadConversation(id){
  const attempt=++conversationLoad, route=location.pathname+location.search;
  const current=()=>attempt===conversationLoad&&route===location.pathname+location.search;
  try{
    const token=await window.ensureToken();
    if(!current())return null;
    const r=await fetch(API_BASE+'/api/conversation?id='+encodeURIComponent(id),{headers:{Authorization:'Bearer '+token}});
    if(!r.ok)return current()?r.status:null;
    const j=await r.json();
    if(!current())return null;
    if(!j||j.conversation_id!==id||(j.state&&j.state.cid&&j.state.cid!==id))return 0;
    const st=withKeptTurns(j.state||null,j.turns,id);
    // The read is marked done only when the server's turns came with the chat and were merged (turn-renderer.js
    // mergedTurns): Home loaded no renderer and marked it done, so the reason page skipped its own read and a chat
    // opened from Home's history lacked a turn asked in another tab (the outside review of 238f100d, 2026-12-16).
    const merged=Array.isArray(j.turns)&&!!(window.PrereasonerTurnRenderer&&window.PrereasonerTurnRenderer.mergedTurns);
    const fields={...conversationSourceFields(j),[SS.OWNER]:window.__uid||(embedded()?'embedded':null),[SS.Q]:j.question||'',
      pr_conv_state:st?JSON.stringify(st):null,pr_orch_history:null,pr_conversation_id:id,pr_turns_read:merged?id:null};
    const stored=await SHEET_HANDOFF.put(SS.TABLES,ownSheets(j.tables),{current,fields});
    return stored&&current()?200:null;
  }catch(_){return current()?0:null;}
}
async function openConversation(id){
  const item=document.querySelector('.convitem[data-cid="'+id+'"]');
  conversationListError('');if(item)item.classList.add('loading');
  const status=await loadConversation(id);
  if(item)item.classList.remove('loading');
  if(status===null)return;
  if(status===200){location.href='/reason/'+id+executionQuery();return;}
  // Why it did not open: a click that failed changed nothing on the screen (2026-12-24).
  if(status===404){ if(item)item.remove(); conversationListError('That chat is no longer here. It may have been deleted.',null); }
  else conversationListError('That chat did not open. Check your connection, then try again.',()=>openConversation(id));
}
// What this tab keeps of the chat it shows, beside its sheets and its question: another chat starts without it.
const CHAT_KEYS=['pr_conversation_id','pr_orch_history','pr_conv_state','pr_turns_read','pr_store_opened','pr_sheets_reread',
  SS.RUNNING,SS.SOURCE_INFO,SS.OWNER];
// The whole chat dropped from this tab: a new one starts, or the person signs out.
function forgetChat(){
  try{ [...CHAT_KEYS,SS.Q,SS.UPLOADED].forEach(k=>sessionStorage.removeItem(k)); }catch(_){}
  return Promise.all([SHEET_HANDOFF.clear(SS.TABLES).catch(()=>{}),forgetInputEdits()]);
}
function newConversation(){
  ++conversationLoad;
  let route='/';try{const saved=sessionStorage.getItem(SS.ENTRY_ROUTE)||'/';if(/^\/(sheets|excel|csv)?\/?$/.test(saved))route=saved.replace(/\/$/,'')||'/';}catch(_){}
  forgetChat().finally(()=>{location.href=route+executionQuery();});
}
function setDrawer(open){
  open=!!open;const drawer=$('drawer'),back=$('drawerback');if(!drawer)return;
  const returnFocus=!open&&drawer.contains(document.activeElement);
  drawer.classList.toggle('open',open);document.body.classList.toggle('chat-nav-open',open);
  drawer.inert=!open;drawer.setAttribute('aria-hidden',open?'false':'true');
  if(back){back.classList.toggle('open',open);back.setAttribute('aria-hidden',open?'false':'true');}const menu=$('menubtn');if(menu)menu.setAttribute('aria-expanded',open?'true':'false');
  if(open){renderDrawer();requestAnimationFrame(()=>{const close=drawer.querySelector('.drawerx');if(close)close.focus();});}
  else if(returnFocus&&menu)menu.focus();
}
function openDrawer(){setDrawer(true);}
function closeDrawer(){setDrawer(false);}
let conversationListGeneration=0;
async function renderDrawer(){
  const list=$('convlist'); if(!list)return;
  const generation=++conversationListGeneration;
  if(!list.querySelector('.convitem'))list.innerHTML='<div class=convempty>Loading…</div>';
  const page=await listConversations(), convs=page.conversations;
  if(generation!==conversationListGeneration)return;
  if(page.error){conversationListError(page.error);return;}
  list.innerHTML='';
  showConversationQuota(list);
  if(!convs.length){ list.innerHTML='<div class=convempty>Your previous chats will appear here.</div>'; return; }
  appendConversationItems(list,convs);
  if(page.next_cursor){ let cursor=page.next_cursor; const more=document.createElement('button'); more.className='convclear'; more.textContent='Show older chats';
    more.onclick=async()=>{more.disabled=true;const next=await listConversations(cursor);if(next.error){conversationListError(next.error);more.disabled=false;return;}appendConversationItems(list,next.conversations,more);
      cursor=next.next_cursor;if(cursor)more.disabled=false;else more.remove();}; list.appendChild(more); }
  const clr=document.createElement('button'); clr.className='convclear danger'; clr.dataset.clearAll='1';
  clr.textContent=clearingConversations?'Deleting chats…':'Delete all chats'; clr.disabled=clearingConversations; clr.onclick=clearAllConvs;
  list.appendChild(clr);
}
// Built with the DOM API (dataset + textContent), never string-concatenated HTML: the conversation id and question come
// from the server and must not be interpolated into markup or an inline handler. Each chat is a link, so the keyboard
// opens it and a new tab can hold it; only the pointer could, and only here (2026-12-24).
const DELETE_ICON='<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M4 7h16M10 11v6m4-6v6M6 7l1 14h10l1-14M9 7V4h6v3" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
function appendConversationItems(list,items,before=null){
  const cur=convId(), make=(tag,className,fields)=>Object.assign(document.createElement(tag),{className},fields);
  items.forEach(c=>{
    const item=make('div','convitem'+(c.id===cur?' on':'')); item.dataset.cid=c.id;
    const open=make('a','convopen',{href:'/reason/'+encodeURIComponent(c.id)+executionQuery(),title:c.question||''});
    if(c.id===cur)open.setAttribute('aria-current','page');
    open.append(make('span','cq',{textContent:c.question||'Untitled chat'}));
    if(c.ts)open.append(make('span','ct',{textContent:window.PrereasonerTurnRenderer.shortTime(c.ts)}));
    const x=make('button','convdel',{type:'button',title:'Delete chat',innerHTML:DELETE_ICON});
    x.dataset.del=c.id; x.setAttribute('aria-label','Delete chat');
    item.append(open,x); list.insertBefore(item,before);
  });
}
async function showConversationQuota(list){
  try{const tk=await window.ensureToken();const r=await fetch(API_BASE+'/api/conversation/quota',{headers:{Authorization:'Bearer '+tk}});if(!r.ok)return;
    const quota=await r.json();if(!Number.isFinite(quota.used)||!(quota.used>=quota.limit*.9))return;   // said once it matters
    let item=list.querySelector('.convquota');if(!item){item=document.createElement('div');item.className='convempty convquota';list.prepend(item);}
    item.textContent=quota.used+' of '+quota.limit+' saved chats.'+(quota.used>=quota.limit?' Delete one to start another.':'');
  }catch(_){} // quota metadata is optional; a failure must not replace working history
}
// One binding for the panel of chats, on the home page and the chat page. Delegated, so it survives renderDrawer() rebuilds.
function bindConversationList(){
  const cl=$('convlist'); if(!cl||cl._convBound) return; cl._convBound=true;
  cl.addEventListener('click',e=>{
    const del=e.target.closest('.convdel'); if(del){ deleteConv(del.dataset.del); return; }
    const open=e.target.closest('.convopen');
    if(!open||e.ctrlKey||e.metaKey||e.shiftKey)return;        // a new tab or window is the browser's to open
    e.preventDefault(); openConversation(open.closest('.convitem').dataset.cid); });
  document.addEventListener('keydown',e=>{ if(e.key==='Escape') closeDrawer(); });
}
async function deleteConversationRequest(id){
  const tk=await window.ensureToken();
  const r=await fetch(API_BASE+'/api/conversation/delete',{method:'POST',headers:{'content-type':'application/json','Authorization':'Bearer '+tk},body:JSON.stringify({id})});
  if(!r.ok)throw new Error('That chat was not deleted.');
}
function setItemPending(it,pending){
  if(!it)return;
  if(pending){it.dataset.pending='1';it.style.opacity='.4';}else{delete it.dataset.pending;it.style.opacity='';}
  it.querySelectorAll('button').forEach(b=>b.disabled=pending);
}
async function deleteConv(id){
  const it=document.querySelector('.convitem[data-cid="'+id+'"]');
  if(clearingConversations||(it&&it.dataset.pending))return;
  conversationListError('');setItemPending(it,true);
  try{ await deleteConversationRequest(id); }
  catch(error){conversationListError(window.PrereasonerTurnRenderer.failureText(error),()=>deleteConv(id));return;}
  finally{setItemPending(it,false);}
  chatsDeleted(id===convId());
}
// `own`: the chat this tab holds went too. The page that shows it starts a new one; the home page stays as it is, for it
// lost the question being typed and the files attached with it (2026-12-24).
function chatsDeleted(own){
  if(own&&urlConvId()){ newConversation(); return; }
  if(own) forgetChat();
  renderDrawer();
}
// "Clear all" deletes the chats one at a time with each chat's own delete call, newest first, and each leaves the
// list as its deletion lands. One request that deleted every chat held a database lock on all of their tables at
// once, and an account of about 790 chats was refused on every attempt (2026-10-10). A failure stops the run and keeps
// the chats not yet deleted; clearing again continues.
let clearingConversations=false;
async function clearAllConvs(){
  if(clearingConversations||!confirm('Delete all your chats? This cannot be undone.'))return;
  clearingConversations=true;
  const open=convId(),done=new Set();
  const list=()=>$('convlist');
  const progress=text=>{const b=list()&&list().querySelector('[data-clear-all]');if(b){b.textContent=text;b.disabled=clearingConversations;}};
  const older=list()&&list().querySelector('.convclear:not([data-clear-all])');if(older)older.remove();
  progress('Deleting chats…');
  try{
    for(;;){
      const page=await listConversations();
      if(page.error)throw new Error(page.error);
      const pending=page.conversations.filter(c=>!done.has(c.id));
      if(!pending.length){
        if(page.conversations.length)throw new Error('Chats were listed again after they were deleted.');
        break;
      }
      const item=c=>list()&&list().querySelector('.convitem[data-cid="'+c.id+'"]');
      if(list())appendConversationItems(list(),pending.filter(c=>!item(c)),list().querySelector('.convclear'));
      for(const c of pending){
        const it=item(c);if(!it)throw new Error('The list of chats closed. Delete all again to go on.');
        setItemPending(it,true);
        try{await deleteConversationRequest(c.id);}catch(error){setItemPending(it,false);throw error;}
        it.remove();done.add(c.id);
        progress('Deleting chats… '+done.size+' deleted');
      }
    }
  }catch(error){
    clearingConversations=false;progress('Delete all chats');
    conversationListError(window.PrereasonerTurnRenderer.failureText(error)+(done.size?' '+done.size+' deleted before it.':''),clearAllConvs);
    return;
  }
  clearingConversations=false;
  chatsDeleted(!!open&&done.has(open));
}

// What failed here, above the chats that are still there, and its way on (``again``; none: null). '' takes it away.
function conversationListError(message,again=renderDrawer){
  const list=$('convlist');if(!list)return;
  let box=list.querySelector('.converror');if(!message){if(box)box.remove();return;}
  const loading=list.querySelector('.convempty');if(loading&&loading.textContent==='Loading…')loading.remove();
  if(!box){box=document.createElement('div');box.className='convempty converror';box.setAttribute('role','alert');list.prepend(box);}
  box.textContent=message;if(!again)return;
  const retry=document.createElement('button');retry.type='button';retry.textContent='Try again';retry.onclick=again;box.append(' ',retry);
}

/* ---- conversation snapshot: persist a RENDERABLE view of the conversation (turns + derived sheets + result +
   history) so a reload RESTORES what the user saw instead of re-running the model from scratch. Input sheets come
   from the stored `tables`; master (per-user) reloads via loadMaster; only the derivation + rail are snapshotted. */
function convSnapshot(){
  const turns=CHAT.map(t=>({q:t.q, reply:t.reply||'', analysis:t.analysis||null, check:t.check||null, key:t.key||undefined,
    failed:t.failed||undefined, read:t.read&&t.read.length?t.read:undefined}));
  if(SETTLED && !FAILMSG && turnReply()) turns.push({q:question, reply:turnReply(), analysis:TURN_ANALYSIS||null, check:CHECK||null, key:TURN_KEY, read:liveAsks()});   // the live (settled) turn isn't archived yet
  if(!turns.length) return null;
  const sheets=BOOK.filter(s=>s.cls==='deriv'||s.cls==='ref'||(s.cls==='master'&&(!s.saved||s.dirty))).map(s=>({
    id:s.id, cls:s.cls, name:s.name, cols:s.cols||[],
    rows:s.cls==='master'?(s.rows||[]).map(r=>r.slice()):(s.rows||[]).slice(0,MAX_RENDER_ROWS),
    rowCount:s.cls==='master'?undefined:(s.rows||[]).length,
    sql:s.sql||'', python:s.python||'', desc:s.desc||'', result:!!s.result, columnProvenance:s.columnProvenance||[], saved:!!s.saved, dirty:s.cls==='master'&&!!s.dirty,
    viewName:s.viewName||'',op:s.op||'',inputs:s.inputs||[],section:s.section||null,sectionLabel:s.sectionLabel||'',
    sectionQuestion:s.sectionQuestion||'',sectionInputs:s.sectionInputs||[],isOutput:!!s.isOutput,
    logicalName:s.logicalName||undefined,computes:s.computes||undefined,lines:s.lines,
    execution:normalizedExecution(s.execution),
    cellAI:s.cls==='master'&&s.cellAI?[...s.cellAI]:undefined }));
  const refcands=REFCANDS.map(c=>({name:c.name, key:c.key, vals:(c.vals||[]).slice(0,500),   // the AVAILABLE list must survive reload so "+ Reference" persists
    cols:(c.cols&&c.cols.length>1)?c.cols:undefined,
    rows:(c.cols&&c.cols.length>1&&c.rows)?((!c.saved||c.dirty)?c.rows.map(r=>r.slice()):c.rows.slice(0,MAX_RENDER_ROWS)):undefined,
    saved:!!c.saved, dirty:!!c.dirty, cellAI:c.cellAI}));
  return {v:3, cid:convId(), turns, sheets, active:ACTIVE, history:HISTORY, refcands,
    datasetSemantics:DS_META, viewedAnalysis:VIEWED_ANALYSIS||null, execution:EXEC||null};
}
const MAX_CONVERSATION_STATE_BYTES=1024*1024;                 // must match engine.conversations.MAX_STATE_BYTES
function conversationStateBytes(st){ return new TextEncoder().encode(JSON.stringify(st)).byteLength; }
// Keep the durable snapshot under the server limit without throwing away the whole conversation.
// Derived/reference rows are reproducible display material; unsaved or dirty master data is not, so
// compaction never truncates those user-authored rows. Exact SQL/Python source and the final result row
// survive every normal compaction tier so a restored workbook remains interpretable.
function compactConvSnapshot(snapshot,maxBytes=MAX_CONVERSATION_STATE_BYTES){
  if(!snapshot||conversationStateBytes(snapshot)<=maxBytes) return snapshot;
  const st=JSON.parse(JSON.stringify(snapshot)); st.compacted=true;
  const fits=()=>conversationStateBytes(st)<=maxBytes;
  // Saved, clean candidates can be reloaded from the user's reference store. Their identity is enough
  // to keep "+ Reference" present while avoiding hundreds of duplicate rows in conversation state.
  (st.refcands||[]).forEach(c=>{ if(c&&c.saved&&!c.dirty){ c.vals=(c.vals||[]).slice(0,50); if(c.rows)c.rows=[]; } });
  if(fits()) return st;
  for(const cap of [100,25,5,1,0]){
    (st.sheets||[]).forEach(s=>{
      if(s.cls==='deriv'||s.cls==='ref'){
        const keep=s.result?Math.max(1,cap):cap;
        s.rows=(s.rows||[]).slice(0,keep);
      }
    });
    (st.refcands||[]).forEach(c=>{ if(c&&!c.dirty){
      c.vals=(c.vals||[]).slice(0,cap); if(c.rows)c.rows=c.rows.slice(0,cap);
    } });
    if(fits()) return st;
  }
  // A pathological final cell can itself exceed the cap. Preserve the source, columns, turn text,
  // and workbook structure; the human-readable answer in `turns` still restores in the chat rail.
  (st.sheets||[]).forEach(s=>{ if(s.cls==='deriv'||s.cls==='ref')s.rows=[]; });
  if(fits()) return st;
  return null;                                                // only irreducible user-authored state is too large
}
// The server copy of the conversation is posted as a turn settles, one post at a time, the newest snapshot after the one
// in flight; a page left or hidden sends again the snapshot no response has confirmed (keepalive where the body fits the
// browser's 64 KB limit; saving the same state twice is harmless). A 700 ms debounce, with nothing sent as the page
// went, saved 6 of 24 conversations one turn short in the Chrome gate of 00542-sar (2026-12-15): each chat left as its
// last answer settled, the answer drawn and the saved conversation without it.
const SAVE_KEEPALIVE_BYTES=60000;
let _saveNext=null, _saveFlight=null, _saveUnconfirmed=null, _saveToken=null;
let saveWriter=null, saveSequence=0;
function stillLatestSave(full){
  return full.cid===convId()&&full.saveOrder.sequence===saveSequence&&full.saveOrder.writer===saveWriter;
}
function convStateRequest(body,tk){
  const bytes=typeof TextEncoder!=='undefined'?new TextEncoder().encode(body).length:body.length*3;
  return {method:'POST', keepalive:bytes<=SAVE_KEEPALIVE_BYTES,
    headers:{'content-type':'application/json','Authorization':'Bearer '+tk}, body};
}
async function sendConvStates(){
  while(_saveNext){
    const {body,full}=_saveNext; _saveNext=null;
    let signedIn=false;
    try{ const tk=await window.ensureToken(); signedIn=true; _saveToken=tk;
      const response=await fetch(API_BASE+'/api/conversation/state',convStateRequest(body,tk));
      // A late reply must never roll back a newer turn or replace a newly opened conversation.
      if(!response.ok){
        const refused=await response.json().catch(()=>null);
        // a chat deleted elsewhere takes no save: its next question starts a new one (workbook.js leaveDeletedChat)
        if(stillLatestSave(full)&&response.status!==404)conversationSaveError(notSaved(refused&&refused.error));
        continue;
      }
      // The store says whether the saved answer is stale: another tab may have uploaded since it was computed, and
      // marking it current hid that (release review, 2026-10-07).
      const saved=await response.json();
      if(_saveUnconfirmed===body)_saveUnconfirmed=null;
      if(!stillLatestSave(full))continue;
      conversationSaveError('');
      storeSaysStale(full.cid,saved.stale);
    }catch(error){if(stillLatestSave(full))conversationSaveError(notSaved('',signedIn?null:error));}
  }
}
function flushConvState(){                                    // the page is going: the snapshot no response confirmed goes with it
  if(!_saveUnconfirmed||!_saveToken)return;
  // The page can become visible again. A best-effort copy cannot acknowledge or drain the queue.
  const body=_saveUnconfirmed;
  try{ fetch(API_BASE+'/api/conversation/state',convStateRequest(body,_saveToken)).catch(()=>{}); }catch(_){}
}
if(typeof window.addEventListener==='function')window.addEventListener('pagehide',flushConvState);
if(typeof document!=='undefined'&&typeof document.addEventListener==='function')
  document.addEventListener('visibilitychange',()=>{ if(document.visibilityState==='hidden')flushConvState(); });
function saveConvState(){                                     // persist the snapshot after a turn settles
  const cid=convId(); if(!cid) return;
  const full=convSnapshot(); if(!full||full.cid!==cid) return;
  if(!saveWriter)saveWriter=crypto.randomUUID();
  full.saveOrder={writer:saveWriter,sequence:++saveSequence};
  // A local draft over the storage cap must not erase the last savable turn waiting for delivery.
  const st=compactConvSnapshot(full);
  // Session storage is allowed to retain the fuller same-device copy. If its browser quota is
  // smaller, retry with the server-safe compact copy rather than silently losing restore state.
  try{ sessionStorage.setItem('pr_conv_state',JSON.stringify(full)); }
  catch(error){
    if(st){ try{ sessionStorage.setItem('pr_conv_state',JSON.stringify(st)); }catch(inner){ console.warn('conversation snapshot could not be cached',inner&&inner.name||'Error'); } }
    else console.warn('conversation snapshot exceeds both persistence limits',error&&error.name||'Error');
  }
  if(!st){conversationSaveError('Your unsaved reference sheets are too large to keep with this chat. Save each one as a reference, or remove some of its rows.');return;}
  const body=JSON.stringify({id:cid, state:st});
  _saveNext={body,full}; _saveUnconfirmed=body;              // durable server persist (survives a fresh session / other device)
  startConvSave();
}
function startConvSave(){
  if(!_saveFlight)_saveFlight=sendConvStates().finally(()=>{_saveFlight=null; if(_saveNext)startConvSave();});
}
// Why the chat's latest state is not saved, said under it with a way to save it again; '' once it is. It was a strip in
// colours of its own that stayed after a later save had landed, and offered a download the page does not have (2026-12-24).
let SAVE_ERROR='';
function conversationSaveError(message){
  if(SAVE_ERROR===message)return;
  SAVE_ERROR=message; if(typeof renderRail==='function')renderRail();
}
function saveAgain(){ conversationSaveError(''); saveConvState(); }
function notSaved(refused,signIn){
  if(/storage limit/i.test(refused||''))return 'Your saved chats are full, so this one is not saved. Delete a chat you no longer need, then save again.';
  if(/too large/i.test(refused||''))return 'This chat has grown too large to save. Start a new chat to keep your next answers.';
  // `signIn`: why there was none to send it with (it ran out, or is another account's), which says its own way on
  if(signIn)return 'This chat is not saved yet. '+window.PrereasonerTurnRenderer.failureText(signIn);
  return 'This chat is not saved yet. Check your connection, then save again.';
}
function restoredSheetExecution(st,s){
  return normalizedExecution((s&&s.execution)||((st&&st.v<3)&&st.execution));
}
// A derived sheet takes its step's current name when a snapshot is restored: one saved before a projection had a
// name showed the engine's label, which carries the decomposition leaf's id ("purch result", 2026-10-01). A
// description that only repeated that label is written again; any other saved description stands.
// A saved step is named again as it was named when served: its logical name ("rates") and what it computes
// ("average") are kept with it; reopened without them, "exchange rates" read "enriched 2" and a breakdown could read
// "lowest" (the outside review of U1, 2026-12-15). A snapshot saved before they were kept is named as before.
function restoredStep(s){
  if(s.cls!=='deriv'||!s.op) return {name:s.name, desc:s.desc||''};
  const view={op:s.op, label:s.name, sql:s.sql||'', column_provenance:s.columnProvenance||[],
    logical_name:s.logicalName||'', computes:s.computes||''};
  return {name:stepLabel(view), desc:(!s.desc||s.desc===s.name)?stepDesc(view):s.desc};
}
// A snapshot with the turns the server kept (engine/conversations.py TurnStore) merged in (turn-renderer.js mergedTurns): the
// chat's turns are the server's, each drawn as its snapshot saved it. ``behind``: the server holds a turn the snapshot does
// not show (asked in another tab or on another device, or settled after its page went), so the snapshot's sheets are
// not the chat's latest: restoreConvState declines it and the page opens the latest turn's saved analysis. With no
// snapshot, the kept turns make one, sheets and all left to that analysis.
function withKeptTurns(st,kept,cid){
  const shared=window.PrereasonerTurnRenderer;
  if(!Array.isArray(kept)||!kept.length||!shared||!shared.mergedTurns)return st;
  const base=(st&&[1,2,3].includes(st.v)&&(!st.cid||st.cid===cid))?st:{v:3, cid, turns:[], sheets:[], history:[]};
  const merged=shared.mergedTurns(base.turns,kept,{question:t=>t.q,reply:t=>t.reply,analysis:t=>t.analysis});
  const turns=merged.turns.map(({saved,kept:view})=>saved?{...saved,read:shared.mergedReadings(saved.read,saved.reply,view)}:{q:view.question,
    reply:view.reply, analysis:view.analysis, check:view.check, key:view.key, failed:view.status==='failed'||undefined,
    read:shared.mergedReadings(null,view.reply,view)});
  if(!merged.behind)return {...base, turns};
  return {...base, turns, behind:true, viewedAnalysis:null,
    history:shared.turnsHistory(turns.map(t=>({question:t.q, reply:t.reply, failed:t.failed})))};
}
function restoreConvState(st){                               // render a stored snapshot; returns true if it took over (no re-run)
  if(!st||![1,2,3].includes(st.v)||!Array.isArray(st.turns)||!st.turns.length) return false;
  if(st.behind)return false;    // the server holds turns this snapshot does not: open the latest turn's analysis with them
  if(st.compacted)return false; // recover the complete immutable analysis, never display a partial snapshot as complete
  // A sheet saved with its first MAX_RENDER_ROWS rows is no complete sheet either: a 501-row step reopened as 500 rows,
  // with no note that rows were left (the outside review of U1, 2026-12-15). Its full count is saved with it.
  if((st.sheets||[]).some(s=>Number(s&&s.rowCount)>((s&&s.rows)||[]).length))return false;
  if(st.cid && convId() && st.cid!==convId()) return false;  // stale snapshot from another conversation
  try{
    // Validate atomically: do not restore half a workbook before discovering an
    // incompatible legacy result. The caller can load its authoritative analysis.
    st={...st,sheets:(st.sheets||[]).map(s=>RESULT_WIRE.table(s))};
  }catch(error){
    console.warn('Saved result requires authoritative recovery',error.message);
    return false;
  }
  noteExecution(st.execution);                               // v1/v2 fallback; v3 stores provenance per sheet
  (st.sheets||[]).forEach(s=>{ const step=restoredStep(s); BOOK.push({id:/^[\w-]+$/.test(s.id||'')?s.id:'r'+BOOK.length, cls:s.cls, name:step.name, cols:s.cols||[],
      rows:s.rows||[], sql:s.sql||'', python:s.python||'', desc:step.desc, result:!!s.result, columnProvenance:s.columnProvenance||[], saved:!!s.saved, dirty:!!s.dirty,
      viewName:s.viewName||'',op:s.op||'',inputs:s.inputs||[],section:s.section||null,sectionLabel:s.sectionLabel||'',
      sectionQuestion:s.sectionQuestion||'',sectionInputs:s.sectionInputs||[],isOutput:!!s.isOutput,
      logicalName:s.logicalName||'',computes:s.computes||'',lines:Number.isInteger(s.lines)?s.lines:undefined,
      execution:restoredSheetExecution(st,s),cellAI:Array.isArray(s.cellAI)?new Set(s.cellAI):undefined});
    if(s.cls==='master'&&s.name) MSEEN.add(referenceKey(s.name,s.cols)); });   // don't let loadMaster duplicate it
  if(Array.isArray(st.refcands)){                            // AVAILABLE candidates (removed or never-shown) -> "+ Reference" persists across reload
    const shown=new Set(BOOK.filter(s=>s.cls==='master').map(s=>referenceKey(s.name,s.cols)));
    REFCANDS=st.refcands.filter(c=>c&&c.key&&!shown.has(c.key)).map(c=>({name:c.name, key:c.key, vals:c.vals||[], cols:c.cols,
      rows:c.rows, saved:!!c.saved, dirty:!!c.dirty, cellAI:c.cellAI}));
    REFCANDS.forEach(c=>MSEEN.add(c.key));                   // keep loadMaster from auto-promoting a removed reference back to a sheet
  }
  const turns=st.turns.slice(), last=turns.pop();
  VIEWED_ANALYSIS=st.viewedAnalysis||((last&&last.analysis)||null); ANALYSIS_ERROR=null;
  CHAT=turns.map(t=>({q:t.q, reply:t.reply||'', analysis:t.analysis||null, check:t.check||null, key:t.key||undefined, failed:!!t.failed,
    read:Array.isArray(t.read)?t.read:[]}));
  // the saved chat's last turn is the live one now, under its key; a saved answer is not retried by itself
  TURN_KEY=(last&&last.key)||newTurnKey(); RETRYING=false; REVISED=false; OWED=true;
  if(last){ question=last.q; TURN_ANALYSIS=last.analysis||null; CHECK=last.check||null;
    try{ sessionStorage.setItem(SS.Q, last.q); }catch(_){}
    if(last.failed) FAILMSG=last.reply||'something went wrong';   // asked again under its key, the answer takes its place
    else{ CONV=last.reply||''; CALLS=(Array.isArray(last.read)?last.read:[]).map(question=>({question})); } }
  if(Array.isArray(st.history)) HISTORY=st.history;
  if(Array.isArray(st.datasetSemantics)) DS_META=st.datasetSemantics;
  SETTLED=true; DONE=true; STATUS='';
  ACTIVE=(st.active && BOOK.some(s=>s.id===st.active)) ? st.active
        : ((BOOK.filter(s=>s.cls==='deriv').pop()||BOOK.find(s=>s.cls==='input')||BOOK[0]||{}).id||null);
  AUTO=false;
  setHeaderTitle(CHAT.length?CHAT[0].q:question);
  paint();
  const b=$('chatsend'); if(b) b.disabled=!canFollowUp();   // follow-ups allowed (conversation exists)
  return true;
}
