// embedded.js — the workbook page opened in a frame on another site: /embed/<conversation id>#<page token>.
// The site's server asked for the link with its API key (POST /v1/pages); the token opens that one conversation
// (engine/page_token.py). Nobody signs in here, the sheets are the site's own (read-only: it sends them), and the page
// starts at an empty chat: the sheets, three questions to start from and the question box. Classic script, loaded before
// workbook.js, whose state its functions read from the shared global environment.
const PAGE_ENDED='This chat has been open for a while. Reload the page to go on.';
const CHAT_GONE='This chat is no longer here. Reload the page to open it again.';

// The token, from the address at each use: a site refreshes it by giving the frame a new address, which only changes
// what follows the "#", so the page stays as it is.
function pageToken(){
  const token=(location.hash||'').slice(1);
  try{
    const [,,until]=JSON.parse(atob(token.slice(3).split('.')[0].replace(/-/g,'+').replace(/_/g,'/')));
    if(token.startsWith('pg_')&&until*1000>Date.now())return token;
  }catch(_){}
  throw new Error(PAGE_ENDED);
}
function openEmbedded(){
  window.ensureToken=async()=>pageToken();
  try{ if(!urlConvId())throw new Error(CHAT_GONE); pageToken(); }
  catch(error){ fail(error.message,{way:'reload'}); window.addEventListener('hashchange',()=>location.reload()); return; }
  window.addEventListener('hashchange',takeNewerSheets);
  holdEarly();
  run().then(askEarly);
}
// A person types while the page still opens: what they typed is kept over the reload that opens the sheets, and a
// question sent by then is asked once they are there. It stays in the box until it is.
const EARLY='pr_early';                                       // {cid, text, send}: this chat's alone, in a tab that opens several
let early=null;                                               // {send}, until the page has opened
function holdEarly(){
  const box=$('chatq'); early={send:/\S\n$/.test(box.value)}; box.value=box.value.trimEnd();   // Enter, before this could hear it
  try{ const was=JSON.parse(sessionStorage.getItem(EARLY)||'null'); sessionStorage.removeItem(EARLY);
    if(was&&was.cid===urlConvId()){ box.value=was.text; early.send=was.send; } }catch(_){}
  box.addEventListener('input',()=>{ if(early) early.send=false; });         // words changed since are not what was sent
  box.addEventListener('keydown',e=>{ if(!early||canFollowUp()||!shared.sendsQuestion(e))return;
    e.preventDefault(); e.stopImmediatePropagation(); early.send=!!box.value.trim(); });
  window.addEventListener('pagehide',()=>{ if(!early||!box.value.trim())return;
    try{ sessionStorage.setItem(EARLY,JSON.stringify({cid:urlConvId(),text:box.value,send:early.send})); }catch(_){} });
}
function askEarly(){
  if(FAILMSG||(!SETTLED&&!RUN))return;                        // not open: what was typed waits for the page that is
  const send=early.send; early=null; if(send)sendChat();      // sendChat leaves it in the box while an earlier question runs
}
// The site sends its sheets as they change, and gives the frame a new address when it has: the page shows them.
// A question being asked is asked over the store's (startTurn), and the page is left as it is until its answer.
let LATER=0;
async function takeNewerSheets(){
  const idle=()=>(SETTLED||FAILMSG)&&!linkUnopened();
  clearTimeout(LATER);
  if(!idle()){ if(!linkUnopened())LATER=setTimeout(takeNewerSheets,3000); return; }
  const store=await serverTurns(convId()), last=uploadRecord();
  if(!store||!store.source_hash||(last&&last.cid===convId()&&last.sourceHash===store.source_hash)||!idle())return;
  try{ await storeSource(await window.ensureToken()); }catch(_){}
}

// The chat before its first question.
let STARTERS=null;
function awaitsQuestion(){ return embedded()&&!question&&SETTLED&&!FAILMSG; }
function askFrom(words){ const box=$('chatq'); if(box){ box.placeholder=words; box.setAttribute('aria-label',words); } }
function awaitQuestion(){
  question=''; HISTORY=[]; SETTLED=true; DONE=true; STATUS=''; askFrom('Ask a question'); paint();
  STARTERS=window.PrereasonerSuggestions.create({container:$('starters'),
    ask:text=>{ $('chatq').value=text; sendChat(); },
    request:async metadata=>{ const token=await window.ensureToken();
      const r=await fetch(API_BASE+'/chat/suggestions',{method:'POST',
        headers:{'content-type':'application/json','Authorization':'Bearer '+token},body:JSON.stringify(metadata)});
      if(!r.ok)throw new Error('no starter questions'); return r.json(); }});
  STARTERS.update(window.PrereasonerSuggestions.schema(SHEETS,SHEETS.length?SHEETS[0].name:''));
}
function firstQuestionAsked(){ if(!STARTERS)return; STARTERS.setActive(false); STARTERS=null; askFrom('Ask a follow-up'); }
