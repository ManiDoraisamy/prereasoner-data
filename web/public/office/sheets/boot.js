// Stable Apps Script shell: all UI markup, styles and behavior are hosted and updated together.
(async function(){
  const base='https://chat.prereasoner.com/office/sheets/';
  try{
    const response=await fetch(base+window.PrereasonerShell.page+'.html',{cache:'no-cache',signal:AbortSignal.timeout(15000)});
    if(!response.ok)throw new Error('UI unavailable');
    const page=new DOMParser().parseFromString(await response.text(),'text/html');
    const scripts=[...page.querySelectorAll('script')];scripts.forEach(script=>script.remove());
    // The page's stylesheets before its markup, and none the shell loaded itself: the markup was put in place at once,
    // so the sidebar opened as bare text and buttons and then jumped into its layout (2026-12-24).
    const loaded=new Set([...document.querySelectorAll('link[rel=stylesheet]')].map(link=>link.href));
    await Promise.all([...page.querySelectorAll('link[rel=stylesheet]')].filter(link=>!loaded.has(link.href)).map(link=>new Promise(done=>{
      const own=document.createElement('link');own.rel='stylesheet';own.href=link.href;own.onload=own.onerror=done;document.head.append(own);
      setTimeout(done,5000);                               // one that never comes does not hold the sidebar back
    })));
    const typed=document.getElementById('question'),draft=typed?.value||'',typing=Boolean(typed)&&document.activeElement===typed;
    document.body.replaceChildren(...page.body.childNodes);
    const question=document.getElementById('question');
    if(question){question.value=draft;if(typing)question.focus();}   // the caret stays at the end of what was typed
    for(const source of scripts){
      await new Promise((resolve,reject)=>{
        const script=document.createElement('script');
        if(source.type)script.type=source.type;
        script.src=source.src;script.onload=resolve;script.onerror=reject;
        document.body.append(script);
      });
    }
  }catch(_){
    // One message in the place of the opening status, on either page; anything typed stays in the question box.
    const status=document.querySelector('.loading,#list,#bootStatus')||document.body.appendChild(document.createElement('p'));
    status.role='status';status.textContent='Prereasoner could not load. Close and reopen it to try again.';
  }
})();
