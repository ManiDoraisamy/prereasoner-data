const {test,expect,uploadedJSON}=require('./fixtures.js');
const XLSX=require('../../public/vendor/xlsx-0.20.3.full.min.js');
const path=require('node:path');
const fs=require('node:fs');

for(const status of [401,403,429,500,'network'])test('failed deletion preserves chat and offers retry: '+status,async({page})=>{
  await mockAuth(page);await page.goto('/');await page.getByRole('button',{name:'Login',exact:true}).click();
  await page.getByRole('button',{name:'Conversations',exact:true}).click();
  await expect(page.locator('.convitem')).toHaveCount(1);
  await page.route('**/api/conversation/delete',route=>status==='network'?route.abort():route.fulfill({status,contentType:'application/json',body:'{"error":"fixture refusal"}'}));
  const before=page.url();await page.getByRole('button',{name:'Delete chat',exact:true}).click();
  await expect(page.locator('.converror')).toContainText(status==='network'?'Prereasoner could not be reached.':'That chat was not deleted.');
  await expect(page.locator('.convitem')).toHaveCount(1);
  await expect(page.getByRole('button',{name:'Delete chat',exact:true})).toBeEnabled();
  expect(page.url()).toBe(before);
  const state=await page.request.get('/__state');expect((await state.json()).deleted).toBe(false);
});

// "Clear all" answered 500 for an account of about 790 chats (2026-10-10): one request deleted every chat in one database
// transaction and ran out of locks. It now deletes them one at a time with each chat's own delete call, and the
// sidebar shows every page it clears and loses each chat as its deletion lands.
async function clearAllFixture(page,count,failAt){
  const ids=Array.from({length:count},(_,i)=>'c_'+i.toString(16).padStart(32,'0'));
  const run={ids,remaining:[...ids],deleted:[],shownAtDelete:[],inFlight:0,maxInFlight:0,bulk:false};
  await page.route('**/api/conversations?*',route=>route.fulfill({json:{
    conversations:run.remaining.slice(0,50).map(id=>({id,question:'chat '+id.slice(-3),ts:'2026-10-10T12:00:00Z'})),
    next_cursor:run.remaining.length>50?'older':null}}));
  await page.route('**/api/conversation/delete',async route=>{
    const {id}=route.request().postDataJSON();run.inFlight+=1;run.maxInFlight=Math.max(run.maxInFlight,run.inFlight);
    run.shownAtDelete.push(await page.locator('.convitem').count());
    await new Promise(resolve=>setTimeout(resolve,10));run.inFlight-=1;
    if(run.deleted.length===failAt)return route.fulfill({status:500,json:{error:'internal server error'}});
    run.remaining=run.remaining.filter(other=>other!==id);run.deleted.push(id);
    return route.fulfill({json:{deleted:id}});
  });
  page.on('request',request=>{if(/delete-all/.test(request.url()))run.bulk=true;});
  page.on('dialog',dialog=>dialog.accept());
  await mockAuth(page);await page.goto('/');await page.getByRole('button',{name:'Login',exact:true}).click();
  await page.getByRole('button',{name:'Conversations',exact:true}).click();
  await expect(page.locator('.convitem')).toHaveCount(50);
  return run;
}

test('clear all deletes each chat with its own delete call and the list empties as it goes',async({page})=>{
  const run=await clearAllFixture(page,55);
  await page.getByRole('button',{name:'Delete all chats',exact:true}).click();
  await expect(page.locator('.convitem')).toHaveCount(0);
  await expect(page.locator('.convempty')).toContainText('Your previous chats will appear here.');
  expect(run.deleted).toEqual(run.ids);
  expect(run.maxInFlight).toBe(1);
  expect(run.bulk).toBe(false);
  // Fifty chats leave the first page one by one; the five older ones are shown, then leave one by one.
  expect(run.shownAtDelete).toEqual([...Array.from({length:50},(_,i)=>50-i),5,4,3,2,1]);
});

test('a failed deletion stops clear all and keeps the chats not yet deleted',async({page})=>{
  const run=await clearAllFixture(page,55,2);
  await page.getByRole('button',{name:'Delete all chats',exact:true}).click();
  await expect(page.locator('.converror')).toContainText('That chat was not deleted. 2 deleted before it.');
  await expect(page.locator('.convitem')).toHaveCount(48);
  expect(run.deleted).toEqual(run.ids.slice(0,2));
  await expect(page.getByRole('button',{name:'Delete all chats',exact:true})).toBeEnabled();
});

test('the home page shows no starter questions and asks for none',async({page})=>{
  // Starters belong to the Sheets and Excel chat panels while their chat is empty, not to the web home page
  // (owner, 2026-10-10).
  let asked=0;
  await page.route('**/chat/suggestions',route=>{asked+=1;return route.fulfill({json:{questions:['a starter question']}});});
  await mockAuth(page);await page.goto('/');await page.getByRole('button',{name:'Login',exact:true}).click();
  await expect(page.locator('#chips .chip').first()).toBeVisible();
  await page.waitForTimeout(500);
  await expect(page.locator('#suggestions')).toHaveCount(0);
  await expect(page.locator('.starter-question')).toHaveCount(0);
  expect(asked).toBe(0);
});

test('history failure is visible and preserves loaded chats',async({page})=>{
  await mockAuth(page);await page.goto('/');await page.getByRole('button',{name:'Login',exact:true}).click();
  await page.getByRole('button',{name:'Conversations',exact:true}).click();await expect(page.locator('.convitem')).toHaveCount(1);
  await page.route('**/api/conversations?*',route=>route.fulfill({status:500,contentType:'application/json',body:'{}'}));
  await page.getByRole('button',{name:'Close chats',exact:true}).click();await page.getByRole('button',{name:'Conversations',exact:true}).click();
  await expect(page.locator('.converror')).toContainText('Could not load your chats.');
  await expect(page.locator('.convitem')).toHaveCount(1);
});

for(const timezoneId of ['America/Los_Angeles','Pacific/Auckland'])test.describe(timezoneId,()=>{
  test.use({timezoneId});
  test('spreadsheet dates retain their day in '+timezoneId,async({page})=>{
    await mockAuth(page);await page.goto('/');
    await page.locator('#file').setInputFiles(path.resolve(__dirname,'../../public/dataset/eval-formesign-assets-xls/assets.xls'));
    await expect(page.locator('#chips .nm')).toHaveText(['assets']);
    const data=await page.evaluate(()=>SHEETS[0].data);
    expect(data).toContain(',2012-02-06,');
    expect(data).toContain(',2016-04-09,');
    expect(data).not.toContain('T23:00');
  });
});

for(const failure of [null,429,'layout'])test('Google Sheets uses the shared workbook importer: '+(failure||'success'),async({page})=>{
  await mockAuth(page);
  await page.addInitScript(()=>{
    sessionStorage.setItem('pr_return_to','/sheets?use=both');
    sessionStorage.setItem('pr_pending_q','What is the total amount paid to suppliers?');
  });
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-auth.js',route=>route.fulfill({contentType:'text/javascript',body:firebaseAuth
    .replace('class GoogleAuthProvider {','class GoogleAuthProvider { static credentialFromResult(){return {accessToken:"picker-fixture-token"}}')
    .replace('getRedirectResult(){return null}', 'getRedirectResult(){return {}}')}));
  await page.route('https://apis.google.com/js/api.js*',route=>route.fulfill({contentType:'text/javascript',body:`
    window.gapi={load:(_name,cb)=>cb()};
    window.google={picker:{Action:{CANCELLED:'cancelled',PICKED:'picked'},ViewId:{SPREADSHEETS:1},
      View:class{},PickerBuilder:class{
        addView(){return this}setOAuthToken(){return this}setDeveloperKey(){return this}
        setAppId(){return this}setOrigin(){return this}setCallback(cb){this.cb=cb;return this}
        build(){return {setVisible:()=>this.cb({action:'picked',docs:[{id:'selected-sheet',name:'Supplier report'}]})}}
      }}};window.__gapiOnLoad();
  `}));
  let downloads=0;
  await page.route('https://www.googleapis.com/drive/v3/files/selected-sheet/export?*',async route=>{
    const headers={'access-control-allow-origin':'*','access-control-allow-headers':'authorization'};
    if(route.request().method()==='OPTIONS')return route.fulfill({status:204,headers});
    downloads++;
    expect(route.request().headers().authorization).toBe('Bearer picker-fixture-token');
    if(failure===429)return route.fulfill({status:429,headers});
    let body=fs.readFileSync(path.resolve(__dirname,'../../public/dataset/eval-neartail-supplier-report-xlsx/payments.xlsx'));
    if(failure==='layout'){
      const book=XLSX.utils.book_new();XLSX.utils.book_append_sheet(book,XLSX.utils.aoa_to_sheet([['amount','amount'],[10,20]]),'Data');
      body=Buffer.from(XLSX.write(book,{type:'buffer',bookType:'xlsx'}));
    }
    return route.fulfill({headers,contentType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',body});
  });
  await page.goto('/picker?use=both');
  if(failure===429){
    await expect(page.locator('#msg')).toHaveText('“Supplier report” could not be read. Google rate-limited this import. Wait a minute and try again.');
    expect(await page.evaluate(()=>sessionStorage.getItem(SS.PENDING_SHEETS))).toBeNull();
  }else{
    await expect(page).toHaveURL(/\/sheets\?use=both$/);
    await expect(page.locator('#chips .nm')).toHaveText(['Supplier report']);
    await page.locator('#chips .chip').click();
    if(failure==='layout'){
      await expect(page.locator('#ph')).toContainText('Repeated headers were kept');
      expect(await page.evaluate(()=>SHEETS[0].data)).toBe('amount [column A],amount [column B]\n10,20');
    }else{
      await expect(page.locator('#ph')).toContainText('30 rows');
      await expect(page.locator('#ph')).toContainText('header row 11 (Google Sheets snapshot)');
      expect(await page.evaluate(()=>SHEETS[0].data)).toBe(require('../../../tests/workbook_fixture.js').readWorkbook(
        path.resolve(__dirname,'../../public/dataset/eval-neartail-supplier-report-xlsx/payments.xlsx'))[0].csv);
    }
  }
  expect(downloads).toBe(1);
  expect(await page.evaluate(()=>JSON.stringify({...sessionStorage}))).not.toContain('picker-fixture-token');
});

test('a rejected upload cannot submit the previous demo; a retry recovers',async({page})=>{
  await mockAuth(page);await page.goto('/');
  await expect(page.locator('#chips .nm')).toHaveText(['orders']);
  await page.locator('#file').setInputFiles({name:'too-big.csv',mimeType:'text/csv',buffer:Buffer.alloc(2*1024*1024+1)});
  await expect(page.locator('#err')).toHaveText('“too-big.csv” was not attached: it is not an Excel (.xlsx, .xls) or CSV file.');
  await expect(page.locator('#chips .chip')).toHaveCount(0);
  await page.locator('#q').fill('total amount');
  await page.locator('#q').press('Enter');
  await expect(page.locator('#err')).toHaveText('Attach a spreadsheet with a header row and a row of data first.');
  await expect(page).toHaveURL(/\/$/);
  await page.locator('#file').setInputFiles({name:'replacement.csv',mimeType:'text/csv',buffer:Buffer.from('id,amount\n1,7')});
  await expect(page.locator('#chips .nm')).toHaveText(['replacement']);
  await expect(page.getByRole('button',{name:'Ask',exact:true})).toBeEnabled();
});

for(const [file,names,count,header] of [
  ['eval-formesign-assets-xls/assets.xls',['assets'],3,4],
  ['eval-neartail-supplier-report-xlsx/payments.xlsx',['payments'],30,11],
  ['eval-formesign-procurement-xlsx/procurement.xlsx',['Contracts Register','Purchase orders over £5000'],1007,2],
])test('formatted original upload: '+file,async({page})=>{
  await mockAuth(page);await page.goto('/');
  await page.locator('#file').setInputFiles(path.resolve(__dirname,'../../public/dataset',file));
  await expect(page.locator('#chips .nm')).toHaveText(names);
  await page.locator('#chips .chip').first().click();
  await expect(page.locator('#ph')).toContainText(count.toLocaleString('en-US')+' rows');
  await expect(page.locator('#ph')).toContainText('header row '+header);
  await expect(page.locator('#err')).toBeEmpty();
});

test('a workbook past the old 50,000 rows is accepted, and one past the columns is rejected atomically',async({page})=>{
  // A tab's rows are bounded by the cells alone (2026-12-16).
  await mockAuth(page);await page.goto('/');
  const book=XLSX.utils.book_new();
  const rows=[['id','amount'],...Array.from({length:60000},(_,i)=>[i+1,1])];
  XLSX.utils.book_append_sheet(book,XLSX.utils.aoa_to_sheet(rows),'orders');
  const upload=()=>page.locator('#file').setInputFiles({name:'boundary.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    buffer:Buffer.from(XLSX.write(book,{type:'buffer',bookType:'xlsx'}))});
  await upload();await expect(page.locator('#chips .nm')).toHaveText('boundary');
  await page.locator('#chips .chip').first().click();
  await expect(page.locator('#ph')).toContainText('60,000 rows');
  book.Sheets.orders=XLSX.utils.aoa_to_sheet([Array.from({length:1001},(_,i)=>'c'+i),Array.from({length:1001},(_,i)=>i)]);
  await upload();await expect(page.locator('#err')).toContainText('1,000 columns');
  await expect(page.locator('#chips .nm')).toHaveText('boundary');
});

// Somebody else's workbook: a tab named `a" onmouseover="..."` put its handler on the tab and on the sheet's heading, and it
// ran in the signed-in page when the pointer crossed them (2026-12-24). A name is words, wherever it is drawn.
test('a worksheet\'s name is text, never markup, wherever it is drawn',async({page})=>{
  const name='a" onmouseover="ran=1" b="';
  const book=XLSX.utils.book_new();
  for(const tab of [name,'costs'])XLSX.utils.book_append_sheet(book,XLSX.utils.aoa_to_sheet([['item','amount'],['x',1]]),tab);
  await mockAuth(page);await page.goto('/');
  await page.locator('#file').setInputFiles({name:'theirs.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    buffer:Buffer.from(XLSX.write(book,{type:'buffer',bookType:'xlsx'}))});
  await expect(page.locator('#chips .nm')).toHaveText([name,'costs']);
  await page.locator('#q').fill('total amount');
  await page.getByRole('button',{name:'Ask',exact:true}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
  const tab=page.locator('.wtab').first();
  await tab.click();
  await expect(tab).toHaveAttribute('title',name);
  await expect(page.locator('.sheetband .snm')).toHaveAttribute('title',name);
  await tab.hover();await page.locator('.sheetband .snm').hover();
  expect(await page.evaluate(()=>window.ran)).toBeUndefined();
  expect(await page.locator('[onmouseover]').count()).toBe(0);
});

for(const malformed of [false,true])test('partial streams reconcile without duplicate stages (malformed='+malformed+')',async({page})=>{
  await mockAuth(page);
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const encode=json=>({__pr_wire__:'array/v1',json:JSON.stringify(json)});
  const first={name:'sparse_input',label:'input',op:'select',columns:['notice'],rows:[[null],[7],[null]],sql:'SELECT notice FROM contracts'};
  const final={name:'sparse_result',label:'result',op:'select',columns:['notice'],rows:[[null],[7],[null]],sql:'SELECT * FROM sparse_input',is_output:true};
  const streamed={...first,columns:encode(first.columns),rows:malformed?{1:[7]}:encode(first.rows)};
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-database.js',route=>route.fulfill({contentType:'text/javascript',body:`
    export function getDatabase(){return {}}
    export function ref(_db,path){return {path}}
    export function onValue(){return ()=>{}}
    export function onChildAdded(r,cb){
      const value=r.path.endsWith('/calls')?{jobId:'sparse-call',question:'show notice'}:
        r.path.endsWith('/views')?${JSON.stringify(streamed)}:null;
      const t=value&&setTimeout(()=>cb({key:'0',val:()=>value}),30);
      return ()=>clearTimeout(t);
    }
    export function off(){}
  `}));
  await page.route('**/chat',async route=>{
    await new Promise(resolve=>setTimeout(resolve,500));
    await route.fulfill({json:{reply:'Three notice rows.',conversation_id:'c_0123456789abcdef0123456789abcdef',history:[],
      traces:[{jobId:'sparse-call',engine:{status:'answered',views:[first,final],answer:{columns:final.columns,rows:final.rows},
        execution:{actual:'python',verified:false}}}]}});
  });
  await page.goto('/');await expect(page.locator('#chips .nm')).toHaveText(['orders']);
  await page.getByRole('button',{name:'Ask',exact:true}).click();
  await expect(page.locator('.convmsg').last()).toContainText('Three notice rows');
  const state=await page.evaluate(()=>({views:VIEWS.length,sheets:BOOK.filter(s=>s.cls==='deriv').map(s=>s.rows)}));
  expect(state).toEqual({views:2,sheets:[[[null],[7],[null]],[[null],[7],[null]]]});
  expect(errors).toEqual([]);
});

test('an upload larger than the browser session store is the one analyzed, not the demo',async({page})=>{
  // A 9 MB upload went past what sessionStorage holds, and the analysis page answered its demo tables instead
  // (production, 2026-10-05). The sheets now wait in IndexedDB for the page to read.
  await mockAuth(page);
  let sent=null,asked=null;
  // Upload once: the sheets go to the conversation, and the question names them.
  await page.route('**/api/conversation/sync',async route=>{
    sent=uploadedJSON(route.request());
    await route.fulfill({json:{conversation_id:'c_0123456789abcdef0123456789abcdef',source_hash:'a'.repeat(64),changed:true}});
  });
  await page.route('**/chat',async route=>{
    asked=route.request().postDataJSON();
    await route.fulfill({json:{reply:'Read.',conversation_id:'c_0123456789abcdef0123456789abcdef',history:[],traces:[]}});
  });
  await page.goto('/');
  const rows=['id,note,amount'];
  for(let i=0;i<45000;i++)rows.push('r'+i+','+'n'.repeat(150)+','+(i%97));
  await page.locator('#file').setInputFiles({name:'big.csv',mimeType:'text/csv',buffer:Buffer.from(rows.join('\n'))});
  await expect(page.locator('#chips .nm')).toHaveText(['big'],{timeout:30000});
  await page.locator('#q').fill('total amount');
  await page.getByRole('button',{name:'Ask',exact:true}).click();
  await expect.poll(()=>sent&&sent.tables.map(t=>[t.name,t.data.split('\n').length]),{timeout:30000})
    .toEqual([['big',45001]]);
  await expect.poll(()=>asked&&[asked.source_hash,'tables' in asked],{timeout:30000}).toEqual(['a'.repeat(64),false]);
  expect(await page.evaluate(()=>[SHEETS.map(s=>s.name),sessionStorage.getItem('pr_world_tables'),
    Boolean(sessionStorage.getItem('pr_world_tables:idb'))])).toEqual([['big'],null,true]);
});

const firebaseApp='export function initializeApp(){return {}}';
const firebaseAuth=`
  const currentUser={displayName:'Test User',email:'test@example.com'};
  export function getAuth(){return {get currentUser(){return window.__uid?currentUser:null},authStateReady:async()=>{}}}
  export class GoogleAuthProvider { addScope(){} static credential(idToken,accessToken){return {idToken,accessToken}} }
  export class OAuthProvider { setCustomParameters(){} }
  export async function signOut(){}
  export async function signInWithRedirect(){}
  export async function signInAnonymously(){window.__uid='anonymous-test-user';return {user:currentUser}}
  export async function signInWithCredential(_auth,credential){window.__hostToken=credential.accessToken;window.__uid='sheets-user';return {user:{uid:'sheets-user'}}}
  export async function getRedirectResult(){return null}
  export async function getIdToken(){return 'browser-token'}
`;
const firebaseDatabase=`
  export function getDatabase(){return {}}
  export function ref(_db,path){return {path}}
  export function onValue(){return ()=>{}}
  export function onChildAdded(){return ()=>{}}
  export function off(){}
`;

async function mockAuth(page,chat='1'){
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-app.js',route=>route.fulfill({contentType:'text/javascript',body:firebaseApp}));
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-auth.js',route=>route.fulfill({contentType:'text/javascript',body:firebaseAuth}));
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-database.js',route=>route.fulfill({contentType:'text/javascript',body:firebaseDatabase}));
  await page.addInitScript(chat=>{
    sessionStorage.setItem('pr_test_auth','1');
    localStorage.setItem('pr_chat',chat);
  },chat);
}

test('a workbook demo retains every worksheet and strips file extensions from the picker',async({page})=>{
  await mockAuth(page);
  const book=XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(book,XLSX.utils.aoa_to_sheet([['id'],[1]]),'orders');
  XLSX.utils.book_append_sheet(book,XLSX.utils.aoa_to_sheet([['customer'],['Ada']]),'customers');
  const body=XLSX.write(book,{type:'buffer',bookType:'xlsx'});
  await page.route('**/dataset/neartail-orders-xlsx/orders.xlsx',route=>route.fulfill({
    contentType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',body:Buffer.from(body),
  }));
  await page.goto('/?load=neartail-orders-xlsx');
  await expect(page.locator('#chips .nm')).toHaveText(['orders','customers']);
  await page.getByRole('button',{name:'More examples'}).click();
  await expect(page.locator('[data-load="neartail-orders-xlsx"] .xd')).toHaveText('orders');
});

test('a workbook demo with no data fails visibly instead of creating an empty table',async({page})=>{
  await mockAuth(page);
  const book=XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(book,XLSX.utils.aoa_to_sheet([['id']]),'empty');
  const body=XLSX.write(book,{type:'buffer',bookType:'xlsx'});
  await page.route('**/dataset/neartail-orders-xlsx/orders.xlsx',route=>route.fulfill({
    contentType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',body:Buffer.from(body),
  }));
  await page.goto('/?load=neartail-orders-xlsx');
  await expect(page.locator('#err')).toHaveText('The example did not load. Attach your own file, or reload the page.');
  await expect(page.locator('#chips .nm')).toHaveCount(0);
});

test('home menus and previews close cleanly with Escape and restore focus',async({page})=>{
  await mockAuth(page);
  await page.goto('/');
  await expect(page.locator('#chips .nm')).toHaveText('orders');
  const add=page.locator('#addbtn');
  await add.click();
  await expect(add).toHaveAttribute('aria-expanded','true');
  await page.keyboard.press('Escape');
  await expect(add).toHaveAttribute('aria-expanded','false');

  const chip=page.locator('.chip .nm').first();
  await chip.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('dialog',{name:'orders',exact:true})).toBeVisible();
  await expect(page.locator('#preview .px')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(page.locator('#preview')).toBeHidden();
  await expect(chip).toBeFocused();

  const examples=page.locator('#morex');
  await examples.click();
  await expect(page.getByRole('dialog',{name:'Example questions'})).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#examples')).toBeHidden();
  await expect(examples).toBeFocused();
});

test('sign in, upload, answer, inspect trace, follow up, and delete',async({page})=>{
  await mockAuth(page);
  await page.addInitScript(()=>localStorage.setItem('pr_chat_nav_open','1'));

  await page.goto('/');
  await expect(page.locator('#chips .chip')).toHaveText('orders×');
  await expect(page.locator('#chips')).not.toContainText(/Example data|rows/);
  await page.getByRole('button',{name:'Login'}).click();
  // Signing in exposes history through a closed-by-default drawer. An obsolete persisted
  // preference must not shift the whole page or reopen it on arrival.
  await expect(page.getByRole('button',{name:'Conversations',exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Login'})).toBeHidden();
  await expect(page.locator('body')).not.toHaveClass(/chat-nav-open/);
  await expect(page.locator('.page')).toHaveCSS('margin-left','0px');
  await expect(page.locator('.brand')).toBeHidden();
  const homeMenu=page.getByRole('button',{name:'Conversations',exact:true});
  await expect(homeMenu).toHaveAttribute('aria-expanded','false');
  await expect(page.locator('#drawer')).toHaveAttribute('aria-hidden','true');
  expect(await page.locator('#drawer').evaluate(element=>element.inert)).toBe(true);
  await homeMenu.click();
  await expect(page.getByRole('button',{name:'New chat'})).toBeVisible();
  await expect(page.locator('#railuser')).toContainText('Test User');
  expect(await page.evaluate(()=>Math.abs(document.querySelector('.drawerhd').getBoundingClientRect().bottom-document.querySelector('.hdr').getBoundingClientRect().bottom))).toBeLessThanOrEqual(0.5);
  await page.getByRole('button',{name:'Close chats'}).click();
  await expect(page.locator('.page')).toHaveCSS('margin-left','0px');

  const workbook=XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(workbook,XLSX.utils.aoa_to_sheet([
    ['order_id','city','amount','currency'],[1,'Paris',100,'EUR'],[2,'Lyon',50,'EUR'],
  ]),'orders');
  await page.locator('#file').setInputFiles({
    name:'orders.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    buffer:Buffer.from(XLSX.write(workbook,{type:'buffer',bookType:'xlsx'})),
  });
  await expect(page.locator('.chip .nm')).toHaveCount(1);
  await expect(page.locator('.chip .nm').first()).toHaveText('orders');
  await page.locator('#q').fill('total amount in US dollars');
  await page.getByRole('button',{name:'Ask'}).click();

  await expect(page).toHaveURL(new RegExp(`/reason/${conversationPattern()}`));
  await expect(page.locator('body')).not.toHaveClass(/chat-nav-open/);
  const workbookMenu=page.getByRole('button',{name:'Conversations',exact:true});
  await expect(workbookMenu).toHaveAttribute('aria-expanded','false');
  await expect(page.locator('#drawer')).toHaveAttribute('aria-hidden','true');
  expect(await page.locator('#drawer').evaluate(element=>element.inert)).toBe(true);
  await expect(page.locator('.drawerlinks')).toHaveCount(0);
  await workbookMenu.click();
  await expect(page.locator('#railuser')).toContainText('Test User');
  expect(await page.evaluate(()=>Math.abs(document.querySelector('.drawerhd').getBoundingClientRect().bottom-document.querySelector('.hdr').getBoundingClientRect().bottom))).toBeLessThanOrEqual(0.5);
  await page.getByRole('button',{name:'Close chats'}).click();
  await expect(page.locator('.sheetband .snm')).toHaveText('Result');
  await expect(page.locator('.sheetband .skind')).toHaveText('total');
  await expect(page.locator('.wb.result tbody')).toContainText('180');
  await expect(page.locator('.reasoning-header').last()).toContainText('Reasoning steps for total sales');
  await expect(page.locator('.reasoning-header').last()).not.toContainText(/Created|Updated/);
  await expect(page.locator('.steplink').first()).not.toContainText(/c_[0-9a-f]{32}|Combined combined/i);
  // Older stored analyses may only expose their source through parsed SQL lineage.
  // That fallback must be cleaned just like the explicit `inputs` array.
  await page.evaluate(()=>{const step=BOOK.find(sheet=>sheet.desc);step.inputs=[];step.sql='SELECT * FROM "c_0123456789abcdef0123456789abcdef"';renderRail();});
  await expect(page.locator('.steplink').first()).toContainText('orders');
  await expect(page.locator('.steplink').first()).not.toContainText(/c_[0-9a-f]{32}/i);
  // The question box has the same space at its left, its right and under it, and stands on the chat's own edges.
  const space=await page.evaluate(()=>{const at=e=>document.querySelector(e).getBoundingClientRect(),rail=at('.rail'),box=at('.composer'),chat=at('#thread');
    return {left:box.left-rail.left-document.querySelector('.rail').clientLeft,right:rail.right-box.right,under:rail.bottom-box.bottom,offChat:box.left-chat.left};});
  expect(space).toEqual({left:16,right:16,under:16,offChat:0});
  await page.locator('.wtab').filter({hasText:'orders'}).click();
  const amountHeader=page.locator('th').filter({hasText:'amount'}).first();
  await expect(amountHeader).toContainText('EUR');
  await expect(amountHeader).toHaveAttribute('title',/Denominated in EUR.*This is in euros/);

  await page.reload();
  await page.locator('.wtab').filter({hasText:'orders'}).click();
  await expect(page.locator('th').filter({hasText:'amount'}).first()).toContainText('EUR');
  await expect.poll(async()=>((await page.request.get('/__state')).json()).then(v=>v.requestCount)).toBe(1);

  await page.locator('.wtab').filter({hasText:'calculated'}).click();
  // The header carries the owning table as a chip and where the column comes from as an icon, so the
  // <table>__<column> wire alias never reaches the user.
  const origin=page.locator('.provicon');
  await expect(origin).toHaveCount(4);
  for(const [n,name] of [/uploaded data/,/in this conversation/,/European Central Bank/,/^Calculated by Prereasoner/].entries())
    await expect(origin.nth(n)).toHaveAttribute('aria-label',name);
  // The currency the chat stated for `amount` is a private hashed column; it reads as that measure's currency.
  await expect(page.locator('th').filter({hasText:'amount currency'}).locator('.tabtag')).toHaveText('orders');
  await expect(page.locator('thead')).not.toContainText(/currency_for|cf38d95c/);
  // The icon leads the table inside one chip, not the reverse.
  await expect(page.locator('th').filter({hasText:'rate_to_usd'}).locator('.tabtag')).toHaveText('exchange_rate');
  await expect(page.locator('th').filter({hasText:'rate_to_usd'}).locator('.tabtag > .provicon:first-child')).toHaveCount(1);
  await expect(page.locator('th').filter({hasText:'rate_to_usd'})).not.toContainText('exchange_rate__rate_to_usd');
  await expect(page.locator('th').filter({hasText:'rate_to_usd'})).toHaveAttribute('title',/European Central Bank.*ecb-2026-09-05/);
  // No `use` on the URL, so the deployment's auto policy runs Python for this small input.
  // Both sources exist, so both are offered; only Python is marked as the one that ran.
  await expect(page.locator('.srcmain')).toHaveText('Python');
  await page.locator('.srccaret').click();
  await expect(page.locator('#popmenu button').filter({hasText:'Python'})).toContainText('· ran');
  await expect(page.locator('#popmenu button').filter({hasText:'SQL'})).not.toContainText('ran');
  await page.locator('#popmenu button').filter({hasText:'Python'}).click();
  await expect(page.locator('#sqlrow')).toContainText('for_each(');

  await page.locator('#chatq').fill('only Paris');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.wb.result tbody')).toContainText('120');
  await expect(page.locator('.reasoning-header').last()).toContainText('Reasoning steps for total sales');
  await expect(page.locator('.reasoning-header').last()).not.toContainText(/Created|Updated/);
  await page.locator('.wtab').filter({hasText:'orders'}).click();
  await expect(page.locator('th').filter({hasText:'amount'}).first()).not.toContainText('EUR');
  await page.reload();
  await page.locator('.wtab').filter({hasText:'orders'}).click();
  await expect(page.locator('th').filter({hasText:'amount'}).first()).not.toContainText('EUR');

  await page.locator('#chatq').fill('top selling products');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.wb.result tbody')).toContainText('Coat');
  await expect(page.locator('.reasoning-header').last()).toContainText('Reasoning steps for top selling products');
  await expect(page.locator('.reasoning-header').last()).not.toContainText(/Created|Updated/);

  const totalSalesLinks=page.locator('.analysislink',{hasText:'total sales'});
  await expect(totalSalesLinks).toHaveCount(2);
  await totalSalesLinks.first().click();
  await expect(page.locator('.wb.result tbody')).toContainText('180');
  await expect(page.locator('.wtab').filter({hasText:'orders'})).toHaveCount(1);
  await totalSalesLinks.nth(1).click();
  await expect(page.locator('.wb.result tbody')).toContainText('120');
  await page.reload();
  await expect(page.locator('.wb.result tbody')).toContainText('120');
  await expect(page.locator('.wtab').filter({hasText:'orders'})).toHaveCount(1);

  // A Sheets reasoning link carries one immutable analysis revision. Opening it must select that
  // workbook and turn, not whichever analysis happened to be active in this browser session. It
  // must also work in a fresh tab with no local render snapshot, there too in the whole chat, and
  // must not re-run the question.
  await page.evaluate(()=>sessionStorage.removeItem('pr_conv_state'));
  const requestsBeforeLinkedOpen=(await (await page.request.get('/__state')).json()).requestCount;
  await page.goto('/reason/c_0123456789abcdef0123456789abcdef?analysis_id=a_11111111111111111111111111111111&revision=1');
  await expect(page.locator('.wb.result tbody')).toContainText('180');
  await expect(page.locator('.analysislink.on')).toHaveText('total sales');
  await expect(page.locator('.turn.user')).toHaveText(['total amount in US dollars','only Paris','top selling products']);
  await expect(page.locator('.turn-answer').first()).toHaveText('Your total is 180.');
  await expect(page.locator('.turn-reasoning')).toHaveAttribute('open','');
  const linkedParts=page.locator('.turn.ai').locator(':scope > .turn-content').first().locator(':scope > *');
  await expect(linkedParts.nth(0)).toHaveText('read as \u201cthe total of amount\u201d');     // kept with the turn, no snapshot needed
  await expect(linkedParts.nth(1)).toHaveClass(/turn-reasoning/);
  await expect(linkedParts.nth(2)).toHaveClass(/turn-answer/);
  expect((await (await page.request.get('/__state')).json()).requestCount).toBe(requestsBeforeLinkedOpen);

  const deleteChat=page.getByTitle('Delete chat');
  if(!await deleteChat.isVisible())await page.getByRole('button',{name:'Conversations',exact:true}).click();
  await deleteChat.hover();
  await expect(deleteChat.locator('svg')).toHaveAttribute('viewBox','0 0 24 24');
  await expect(deleteChat).toHaveJSProperty('textContent','');
  await expect.poll(()=>deleteChat.evaluate(el=>getComputedStyle(el).opacity)).toBe('1');
  const deletion=page.waitForRequest(req=>req.url().endsWith('/api/conversation/delete')&&req.method()==='POST');
  await deleteChat.click();
  await deletion;
  await expect(page).toHaveURL('http://127.0.0.1:4173/');
  await expect.poll(async()=>((await page.request.get('/__state')).json()).then(v=>v.deleted)).toBe(true);
});

test('Google source freshness uses one quiet status control and recalculates in place',async({page})=>{
  await mockAuth(page,'0');
  await page.addInitScript(()=>{
    sessionStorage.setItem('pr_world_tables',JSON.stringify([
      {name:'orders',data:'order_id,city,amount\n1,Paris,120\n2,Lyon,60',source:{kind:'google-sheets'}},
    ]));
    sessionStorage.setItem('pr_world_q','total amount');
  });
  await page.goto('/reason?chat=0');
  await expect(page.locator('#syncstate')).toHaveClass(/current/);
  await expect(page.locator('#railhead')).toBeHidden();         // nothing to do: nothing over the chat
  const turns=await page.locator('.turn.user').count();
  await page.evaluate(()=>{const info=sourceStatusInfo();info.stale=true;writeSourceInfo(info);renderSourceStatus();});
  await expect(page.locator('#syncstate')).toHaveClass(/stale/);
  await expect(page.locator('#syncnote')).toHaveText('The data changed after this answer.');
  await expect(page.locator('#syncstate')).toHaveText('Recalculate');
  await page.locator('#syncstate').click();
  await expect(page.locator('#syncstate')).toHaveClass(/current/);
  await expect(page.locator('.turn.user')).toHaveCount(turns);
});

// A link to a conversation the server no longer has, opened in a tab holding another conversation, kept the tab's
// conversation under the link, and a gate pass's follow-ups went into it (production, 2026-12-14). The page now says
// the linked conversation was not found (or, the server not reached, offers Try again), shows nothing of the tab's
// conversation, and sends nothing from its question box.
for(const status of [404,503,'network'])test('a conversation link the server cannot open sends nothing elsewhere: '+status,async({page})=>{
  await mockAuth(page);
  await page.addInitScript(()=>{
    if(sessionStorage.getItem('pr_conversation_id'))return;   // the tab's own conversation, set up once
    sessionStorage.setItem('pr_world_tables',JSON.stringify([{name:'orders',data:'order_id,city,amount\n1,Paris,120\n2,Lyon,60'}]));
    sessionStorage.setItem('pr_world_q','total amount');
  });
  await page.goto('/reason');
  await expect(page.locator('.turn-answer').last()).toHaveText('Your total is 180.');
  const held=await page.evaluate(()=>sessionStorage.getItem('pr_conversation_id'));
  expect(held).toMatch(new RegExp('^'+conversationPattern()+'$'));
  const linked='c_'+'d'.repeat(32), sent=[];
  await page.route('**/api/conversation?id=*',route=>status==='network'?route.abort():route.fulfill({status,
    contentType:'application/json',body:JSON.stringify({error:status===404?'conversation not found':'unavailable'})}));
  page.on('request',request=>{const p=new URL(request.url()).pathname;
    if(request.method()==='POST'&&['/chat','/api/reason','/api/conversation/sync'].includes(p))sent.push(p);});
  await page.goto('/reason/'+linked);
  const box=page.locator('.turn-failure');
  if(status===404){
    await expect(box).toContainText('This chat was not found. It may have been deleted, or belong to another account.');
    await expect(box.getByRole('button',{name:'Try again'})).toHaveCount(0);
    expect(await page.evaluate(()=>['pr_conversation_id','pr_conv_state','pr_orch_history'].map(k=>sessionStorage.getItem(k))))
      .toEqual([null,null,null]);
  }else{
    await expect(box).toContainText('This conversation could not be loaded. Check your connection, then try again.');
    await expect(box.getByRole('button',{name:'Try again'})).toBeVisible();
    expect(await page.evaluate(()=>sessionStorage.getItem('pr_conversation_id'))).toBe(held);
  }
  await expect(page.locator('.turn.user')).toHaveCount(0);
  await expect(page.locator('.wtab')).toHaveCount(0);
  await expect(page.locator('#chatsend')).toBeDisabled();
  await page.locator('#chatq').fill('how about Lyon?');
  await page.locator('#chatq').press('Enter');
  await expect(page.locator('#chatq')).toHaveValue(/how about Lyon\?/);   // a sent question empties the box
  expect(sent).toEqual([]);
  expect(page.url()).toBe('http://127.0.0.1:4173/reason/'+linked);
  if(status===404){
    await box.getByRole('button',{name:'New chat'}).click();
    await expect(page).toHaveURL('http://127.0.0.1:4173/');
  }
});

function conversationPattern(){return 'c_[0-9a-f]{32}';}

// The split badge: the caret opens the language menu, an item pins the language and
// opens the panel. Clicking an item is also what dismisses the menu here, so the next
// action never fights a lingering fixed-position popup.
async function pickLang(page,label){
  await page.locator('.srccaret').click();
  await page.locator('#popmenu button').filter({hasText:label}).click();
}

// The derivation a sheet shows must name the backend that actually produced it. Python mode
// shows the generated loops; `both` (verify) ran BOTH and proved every stage equal, so it
// offers a picker that re-renders the pair already in hand — it never re-executes.
// Both transports, because they carry `execution` in DIFFERENT places: the direct engine
// reply has it at the top level, the orchestrated /chat reply nests it under
// traces[].engine. Testing only the direct path let a SQL-labelled Python answer ship.
for(const chat of ['0','1']){
test(`the sheet badge names the backend that produced it (${chat==='1'?'chat':'direct'})`,async({page})=>{
  await mockAuth(page,chat);
  await page.goto('/?load=orders-tiers&use=py');
  await page.locator('#q').fill('total amount');
  await page.getByRole('button',{name:'Ask'}).click();
  await expect(page.locator('.wb.result tbody')).toContainText('180');

  await expect(page.locator('.srcmain')).toHaveText('Python');
  await page.locator('.srccaret').click();
  await expect(page.locator('#popmenu button').filter({hasText:'Python'})).toContainText('· ran');
  await page.locator('#popmenu button').filter({hasText:'Python'}).click();
  await expect(page.locator('#sqlrow .vpy')).toContainText('calculated.reduce(');
  await expect(page.locator('#sqlrow .vpy')).toContainText('SUM(result.total, row.converted)');
  // Reading the unexecuted counterpart is free and must not re-run anything.
  const before=(await (await page.request.get('/__state')).json()).requestCount;
  await pickLang(page,'SQL');
  await expect(page.locator('.srcmain')).toHaveText('SQL');
  await expect(page.locator('#sqlrow .srcnote')).toContainText('was not run');
  await expect(page.locator('#sqlrow .vsql')).toContainText('SUM');
  expect((await (await page.request.get('/__state')).json()).requestCount).toBe(before);
});
}

// A step's sheet carries its first lines beside how many it holds (the run's record: "lines"). A filtered sheet of
// 970 lines read as 50 with nothing said (the Accuracy review of U1, 2026-12-15): the sheet says so, again on reopening.
test('a sheet showing part of its lines says how many it holds',async({page})=>{
  await mockAuth(page,'0');
  await page.goto('/?load=orders-tiers');
  await page.locator('#q').fill('total amount over every line');
  await page.getByRole('button',{name:'Ask'}).click();
  await expect(page.locator('.wb.result tbody')).toContainText('180');
  await expect(page.locator('.capnote')).toHaveCount(0);
  await page.locator('.wtab').filter({hasText:'calculated'}).click();
  await expect(page.locator('.capnote')).toHaveText('showing the first 2 of 120 rows');
  await page.reload();
  await page.locator('.wtab').filter({hasText:'calculated'}).click();
  await expect(page.locator('.capnote')).toHaveText('showing the first 2 of 120 rows');
});

// A settled turn is saved at once, and a page left before the save is confirmed sends it as it goes: with a 700 ms
// debounce, the Chrome gate of 00542-sar, leaving each chat as its last answer settled, found 6 of 24 conversations
// saved one turn short (2026-12-15).
test('a turn is saved when the page is left the moment it settles',async({page})=>{
  await mockAuth(page,'0');
  await page.goto('/?load=orders-tiers');
  await page.locator('#q').fill('total amount over every line');
  await page.getByRole('button',{name:'Ask'}).click();
  await page.waitForFunction(()=>typeof SETTLED!=='undefined'&&SETTLED&&document.querySelector('.wb.result tbody'));
  await page.goto('/');
  await expect.poll(async()=>((await page.request.get('/__state')).json()).then(v=>v.savedTurns)).toContain('total amount over every line');
});

test('verify mode offers a Python/SQL picker over the same proven stages',async({page})=>{
  await mockAuth(page,'0');
  await page.goto('/?load=orders-tiers&use=both');
  await page.locator('#q').fill('total amount');
  await page.getByRole('button',{name:'Ask'}).click();
  await expect(page.locator('.wb.result tbody')).toContainText('180');

  await expect(page.locator('.srcmain')).toBeVisible();
  await expect(page.locator('.srcmain')).toHaveText('Python');
  await page.locator('.srccaret').click();
  await expect(page.locator('#popmenu button').filter({hasText:'Python'})).toContainText('· ran');
  await expect(page.locator('#popmenu button').filter({hasText:'SQL'})).toContainText('· ran');
  await expect(page.locator('#popmenu button').filter({hasText:'Both'})).toContainText('· ran');
  await page.locator('#popmenu button').filter({hasText:'Python'}).click();
  await expect(page.locator('#sqlrow .srcnote')).toContainText('every step matched');
  await expect(page.locator('#sqlrow .vpy')).toContainText('calculated.reduce(');

  const requestsBefore=(await (await page.request.get('/__state')).json()).requestCount;
  await pickLang(page,'SQL');
  await expect(page.locator('#sqlrow .vsql')).toContainText('SUM');
  await expect(page.locator('#sqlrow .vpy')).toHaveCount(0);
  // The main segment is a true toggle: it collapses the panel it opened.
  await expect(page.locator('#sqlrow')).toBeVisible();
  await page.locator('.srcmain').click();
  await expect(page.locator('#sqlrow')).not.toBeVisible();
  await page.locator('.srcmain').click();
  await expect(page.locator('#sqlrow')).toBeVisible();
  // 'Both' renders the stage-aligned pair at once.
  await pickLang(page,'Both');
  await expect(page.locator('.srcmain')).toHaveText('Both');
  await expect(page.locator('#sqlrow .vpy')).toHaveCount(1);
  await expect(page.locator('#sqlrow .vsql')).toHaveCount(1);
  const requestsAfter=(await (await page.request.get('/__state')).json()).requestCount;
  expect(requestsAfter).toBe(requestsBefore);          // switching language must not re-execute
});

test('a complex eval renders one nested dependency tree with stage-aligned Python and SQL',async({page})=>{
  await mockAuth(page,'1');
  await page.goto('/?load=complex-promotions&use=both');
  await expect(page.locator('.chip .nm')).toHaveCount(4);
  await page.locator('#q').fill('Find the top 3 products by units sold and top 2 customers by spend, then list the top-customer/product pairs those customers are not buying.');
  await page.getByRole('button',{name:'Ask'}).click();

  await expect(page.locator('.wb.result tbody')).toContainText('Cara');
  await expect(page.locator('.wb.result tbody')).toContainText('Beta');
  await page.locator('.reasoning-header').last().click();
  const tree=page.locator('.reasontree');
  await expect(tree).toBeVisible();
  await expect(tree.locator('.branchhead b').first()).toBeInViewport();
  await expect(tree.locator('.branchhead b')).toHaveText([
    'Promotion gaps','Candidate pairs','Top selling products','Top buying customers','Existing purchases',
  ]);
  await expect(tree.locator('.steplink')).toHaveCount(10);
  await expect(tree.locator('.stepbackend')).toHaveCount(10);
  await expect(tree.locator('.stepbackend')).toHaveText(Array(10).fill('PY = SQL'));
  const root=tree.locator('.reasonnode').first();
  const rootChildren=root.locator(':scope > .reasonchildren > .reasonnode');
  await expect(rootChildren).toHaveCount(2);
  await expect(rootChildren.first().locator('.branchhead b').first()).toHaveText('Candidate pairs');
  await expect(rootChildren.nth(1).locator('.branchhead b').first()).toHaveText('Existing purchases');

  await root.locator(':scope > .branchsteps > .steplink').click();
  await expect(page.locator('#sqlrow')).toBeVisible();
  await page.locator('.srccaret').click();
  await expect(page.locator('#popmenu button').filter({hasText:'Python'})).toContainText('· ran');
  await expect(page.locator('#popmenu button').filter({hasText:'SQL'})).toContainText('· ran');
  await page.locator('#popmenu button').filter({hasText:'Python'}).click();
  await expect(page.locator('#sqlrow .srccontext')).toContainText('Promotion gaps');
  await expect(page.locator('#sqlrow .vpy')).toContainText('anti_join');
  await pickLang(page,'SQL');
  await expect(page.locator('#sqlrow .vsql')).toContainText('WHERE NOT EXISTS (SELECT 1');
});

test('an orchestrated turn keeps backend provenance per engine call',async({page})=>{
  await mockAuth(page,'1');
  await page.route('**/chat',async route=>{
    if(route.request().method()!=='POST')return route.continue();
    const mk=(name,value,actual)=>({jobId:'job-'+name,question:name,engine:{
      execution:{requested:'auto',actual,verified:false,implementation:'shared_plan',fallback_reason:null},
      sql:`SELECT ${value} AS value`,
      views:[{name,logical_name:name,op:'select',label:name,columns:['value'],rows:[[value]],
        sql:`SELECT ${value} AS value`,python:`${name} = source.for_each(...)`}],
      answer:{columns:['value'],rows:[[value]]},
    }});
    await route.fulfill({contentType:'application/json',body:JSON.stringify({
      reply:'Both calculations completed.',conversation_id:'c_0123456789abcdef0123456789abcdef',
      traces:[mk('python_stage',1,'python'),mk('sql_stage',2,'sql')],history:[],
    })});
  });
  await page.goto('/?load=orders-tiers');
  await page.locator('#q').fill('compare backends');
  await page.getByRole('button',{name:'Ask'}).click();
  const derivationTabs=page.locator('.wtab').filter({has:page.locator('.dot.deriv')});
  await expect(derivationTabs).toHaveCount(2);
  await derivationTabs.nth(1).click();
  await expect(page.locator('.srcmain')).toHaveText('SQL');      // unpinned: each sheet defaults to the backend that produced it
  await derivationTabs.nth(0).click();
  await expect(page.locator('.srcmain')).toHaveText('Python');
  await page.locator('.srccaret').click();
  await expect(page.locator('#popmenu button').filter({hasText:'Python'})).toContainText('· ran');
  await expect(page.locator('#popmenu button').filter({hasText:'SQL'})).not.toContainText('ran');
  await page.locator('#popmenu button').filter({hasText:'Python'}).click();
  await derivationTabs.nth(1).click();
  await page.locator('.srccaret').click();
  await expect(page.locator('#popmenu button').filter({hasText:'SQL'})).toContainText('· ran');   // provenance stays per engine call
  await expect(page.locator('#popmenu button').filter({hasText:'Python'})).not.toContainText('ran');
  await page.locator('#popmenu button').filter({hasText:'SQL'}).click();
});

test('customer-orders ?load prompt carries its Europe-to-GBP follow-up in the same chat',async({page})=>{
  await mockAuth(page,'1');
  const calls=[],uploads=[];
  page.on('request',request=>{
    const pathname=new URL(request.url()).pathname;
    if(pathname==='/chat'&&request.method()==='POST')calls.push(request.postDataJSON());
    if(pathname==='/api/conversation/sync'&&request.method()==='POST')uploads.push(uploadedJSON(request));
  });
  await page.goto('/?load=customer-orders');
  await expect(page.locator('#chips .nm')).toHaveText(['orders']);
  await expect(page.locator('#q')).toHaveValue('total amount in France in US dollars');
  const loaded=await page.evaluate(()=>{
    const {cols,rows}=parseCSV(SHEETS[0].data);
    const city=cols.indexOf('city'),currency=cols.indexOf('currency'),amount=cols.indexOf('amount');
    return {
      rows:rows.length,
      hasLondon:rows.some(row=>row[city]==='London'&&row[currency]==='GBP'&&row[amount]==='118'),
      hasParis:rows.some(row=>row[city]==='Paris'&&row[currency]==='EUR'&&row[amount]==='310'),
    };
  });
  expect(loaded).toEqual({rows:23,hasLondon:true,hasParis:true});

  await page.getByRole('button',{name:'Ask',exact:true}).click();
  await expect(page).toHaveURL(new RegExp(`/reason/${conversationPattern()}`));
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
  await page.locator('#chatq').fill('in GBP for the whole of Europe?');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
  await page.locator('#chatq').fill('why is France and other European countries not included?');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
  await page.locator('#chatq').fill('yes');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');

  expect(calls).toHaveLength(4);
  expect(calls[0].message).toBe('total amount in France in US dollars');
  expect(calls[1].message).toBe('in GBP for the whole of Europe?');
  expect(calls[2].message).toBe('why is France and other European countries not included?');
  expect(calls[3].message).toBe('yes');
  expect(calls[1].history).toEqual(expect.arrayContaining([
    expect.objectContaining({role:'user',content:'total amount in France in US dollars'}),
  ]));
  expect(calls[3].history).toEqual(expect.arrayContaining([
    expect.objectContaining({role:'user',content:'why is France and other European countries not included?'}),
  ]));
  // Upload once: the sheet goes up with the first question, and all four questions name it.
  expect(uploads).toHaveLength(1);
  expect(uploads[0].tables).toHaveLength(1);
  expect(uploads[0].tables[0].data).toContain('101,Sherlock Holmes,London,Gold,"Magnifying Glass, Brass",GBP,118');
  expect(uploads[0].tables[0].data).toContain('109,Inspector Clouseau,Paris,Bronze,Gabardine Trench Coat,EUR,310');
  for(const call of calls){
    expect(call.tables).toBeUndefined();
    expect(call.source_hash).toMatch(/^[0-9a-f]{64}$/);
    expect(call.source_hash).toBe(calls[0].source_hash);
    expect(call.conversation_id).toMatch(new RegExp(`^${conversationPattern()}$`));
  }
});

// The sheets a page holds are the conversation's until the person edits them there (the sheets-copy class, the review
// of 2026-12-17). A question named the page's copy after another tab, device or the sidebar had synced newer sheets:
// refused 409, the page uploaded its own older copy over the newer one. Now a turn that carries no edit of the person's
// asks on the store's sheets, which the page shows; one that does uploads the page's sheets, the edit in them.
async function askedOnce(page){
  const uploads=[],statuses=[];
  page.on('request',request=>{
    if(new URL(request.url()).pathname==='/api/conversation/sync'&&request.method()==='POST')uploads.push(uploadedJSON(request));
  });
  page.on('response',response=>{
    if(new URL(response.url()).pathname==='/chat')statuses.push(response.status());
  });
  await page.goto('/?load=orders-tiers');
  await page.locator('#q').fill('total amount');
  await page.getByRole('button',{name:'Ask',exact:true}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
  expect(uploads).toHaveLength(1);
  await page.request.post('/__state',{data:{serveStore:true}});
  return {uploads,statuses};
}
// Another tab's sync: the first order's amount 118 is 218 in the stored sheets.
function elsewhere(tables){
  return tables.map(table=>table.name==='orders'?{...table,data:table.data.replace(',GBP,118\n',',GBP,218\n')}:table);
}
const firstAmount=page=>page.evaluate(()=>{const sh=BOOK.find(s=>s.cls==='input'&&s.name==='orders');return String(sh.rows[0][sh.cols.indexOf('amount')]);});
const storeNow=async page=>(await page.request.get('/__state')).json();
// The sheet the answer's filter drew and the input sheet in view hold the same Paris orders: the reasoning sheets are
// built on the sheets the page shows.
const parisAgrees=page=>page.evaluate(()=>{const input=BOOK.find(s=>s.cls==='input'&&s.name==='orders'),at=input.cols.indexOf('city');
  const filtered=BOOK.find(s=>s.cls==='deriv'&&String(s.sql||'').includes("WHERE city = 'Paris'"));
  return !!filtered&&filtered.rows.length>0&&JSON.stringify(filtered.rows.map(r=>r.map(String)))===JSON.stringify(input.rows.filter(r=>r[at]==='Paris').map(r=>r.map(String)));});
test('a question naming replaced sheets asks on the sheets the conversation stores, which the page shows',async({page})=>{
  await mockAuth(page,'1');
  const {uploads,statuses}=await askedOnce(page);
  const stored=elsewhere(uploads[0].tables);
  expect(stored).not.toEqual(uploads[0].tables);
  // tab A holds the first copy (118); tab B syncs its own (218); the chat holds no copy of it
  await page.request.post('/__state',{data:{replaceSource:{tables:stored},filterFromStore:true}});
  const before=await storeNow(page);
  expect(before.source.tables).toEqual(stored);
  expect(await firstAmount(page)).toBe('118');
  await page.locator('#chatq').fill('only Paris');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('The Paris total is 120.');
  const after=await storeNow(page);
  expect(after.source.tables).toEqual(stored);                // the store still holds B's sheets: A's older copy was not uploaded over them
  expect(after.source.hash).toBe(before.source.hash);
  expect(after.reads[after.reads.length-1]).toBe(before.source.hash);   // A's answer read B's sheets
  expect(statuses).toEqual([200,409,200]);
  expect(uploads).toHaveLength(1);
  expect(after.storeReads).toBe(1);
  expect(await firstAmount(page)).toBe('218');                // A's page draws B's sheets
  await expect.poll(()=>parisAgrees(page)).toBe(true);
  await expect(page.locator('#syncstate')).not.toHaveClass(/stale/);
  // The question asked again is the same turn: it names it by the key it was first asked with, and is kept once (T1).
  expect(after.chatKeys).toHaveLength(3);
  expect(after.chatKeys[1]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  expect(after.chatKeys[2]).toBe(after.chatKeys[1]);
  expect(after.chatKeys[0]).not.toBe(after.chatKeys[1]);
  expect(after.kept.map(turn=>[turn.seq,turn.question])).toEqual([[1,'total amount'],[2,'only Paris']]);
  // A reload in this tab draws the sheets it now holds, the store's, and asks nothing.
  await page.reload();
  await expect(page.locator('.turn-answer').last()).toContainText('The Paris total is 120.');
  expect(await firstAmount(page)).toBe('218');
  expect((await (await page.request.get('/__state')).json()).storeReads).toBe(1);
});
// The lost update the e97ce2b5 gate found (2026-12-18): a tab holding an older copy that the person edited sent it whole
// over the copy another tab had synced since, and the other tab's cells went back without a word to either. The upload
// now names the stored sheets its copy came from (`base_hash`); a store that has moved refuses it, and the page merges the
// person's edited cells into the stored sheets.
const amountAt=(page,row)=>page.evaluate(r=>{const sh=BOOK.find(s=>s.cls==='input'&&s.name==='orders');return String(sh.rows[r][sh.cols.indexOf('amount')]);},row);
const ordersOf=tables=>tables.find(table=>table.name==='orders').data;
test('an edit made on an older copy is merged into the sheets another tab synced since, and the page says what came from there',async({page})=>{
  await mockAuth(page,'1');
  const {uploads,statuses}=await askedOnce(page);
  expect(uploads[0].base_hash).toBeUndefined();                // a new conversation's first upload names no base
  const first=(await storeNow(page)).source.hash;
  // tab B syncs the second order's amount 95 -> 195; this tab (A) still holds 95 and edits the first order's amount
  await page.request.post('/__state',{data:{replaceSource:{tables:uploads[0].tables.map(table=>table.name==='orders'
    ?{...table,data:table.data.replace(',GBP,95\n',',GBP,195\n')}:table)}}});
  const theirs=(await storeNow(page)).source.hash;
  await editedAmount(page,'5');
  await page.locator('#chatq').fill('only Paris');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('The Paris total is 120.');
  const after=await storeNow(page);
  expect(after.syncRefused).toBe(1);                           // the upload of the older copy stored nothing
  expect(uploads).toHaveLength(3);
  expect(uploads[1].base_hash).toBe(first);                   // named the sheets this tab's copy came from
  expect(uploads[2].base_hash).toBe(theirs);                   // the merge, sent on the stored sheets' hash
  for(const data of [ordersOf(uploads[2].tables),ordersOf(after.source.tables)]){
    expect(data).toContain(',GBP,5\n');                        // the person's cell
    expect(data).toContain(',GBP,195\n');                      // and tab B's, both kept
  }
  expect(statuses).toEqual([200,200]);
  expect(await amountAt(page,0)).toBe('5');
  expect(await amountAt(page,1)).toBe('195');
  await expect(page.locator('.turn-note').last()).toContainText('orders, amount, row 2: 95 → 195');
  await expect(page.locator('#syncstate')).not.toHaveClass(/stale/);
});
test('an edit of a cell another tab changed since is held, named beside theirs, and sent on Recalculate',async({page})=>{
  await mockAuth(page,'1');
  const {uploads,statuses}=await askedOnce(page);
  await page.request.post('/__state',{data:{replaceSource:{tables:elsewhere(uploads[0].tables)}}});   // tab B: 118 -> 218
  const theirs=(await storeNow(page)).source.hash;
  await editedAmount(page,'5');                             // this tab: 118 -> 5, the same cell
  await page.locator('#chatq').fill('only Paris');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.turn-failure')).toContainText('orders, amount, row 1: 218 there, 5 here');
  await expect(page.locator('.turn-failure')).toContainText('Recalculate sends them in place of theirs');
  let after=await storeNow(page);
  expect(after.syncRefused).toBe(1);
  expect(after.source.hash).toBe(theirs);                      // nothing of tab B's was put back
  expect(statuses).toEqual([200]);                             // nothing was asked
  expect(await amountAt(page,0)).toBe('5');
  await expect(page.locator('#syncstate')).toHaveClass(/stale/);
  await page.locator('.turn-failure button',{hasText:'Recalculate'}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('The Paris total is 120.');
  after=await storeNow(page);
  expect(uploads[uploads.length-1].base_hash).toBe(theirs);
  expect(ordersOf(after.source.tables)).toContain(',GBP,5\n');  // the person's value, sent once they had seen theirs
  expect(after.syncRefused).toBe(1);
});
// Asked once more only (the review, 2026-12-17): a third tab, device or the sidebar syncing again before each question
// reaches the store ends the turn after the second refusal with the page's own word, the page holding the store's copy
// it read, and nothing kept.
test('a question whose sheets keep moving is asked once more and then ends',async({page})=>{
  await mockAuth(page,'1');
  const {uploads,statuses}=await askedOnce(page);
  await page.request.post('/__state',{data:{moveEveryAsk:true}});
  await page.locator('#chatq').fill('only Paris');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.turn-failure')).toContainText('The sheets changed again while this was asked');
  await page.waitForTimeout(1000);
  const after=await storeNow(page);
  expect(statuses).toEqual([200,409,409]);                    // two attempts, then the end: no loop
  expect(after.chatKeys).toHaveLength(3);
  expect(uploads).toHaveLength(1);
  expect(after.storeReads).toBe(1);
  expect(after.kept.map(turn=>turn.question)).toEqual(['total amount']);
  expect(await firstAmount(page)).toBe('301');                // the store's copy read at the first refusal
});
// A reload in the tab that held the chat drew the tab's own older copy, "in sync", after another tab had synced newer
// sheets, and a question asked there was refused and its refusal kept as a turn (Chrome, 2026-12-17 20:50Z).
test('a reload after another tab synced newer sheets draws the stored sheets and the store\'s word',async({page})=>{
  await mockAuth(page,'1');
  const {uploads,statuses}=await askedOnce(page);
  const stored=elsewhere(uploads[0].tables);
  await page.request.post('/__state',{data:{replaceSource:{tables:stored},stale:true}});
  await page.reload();
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
  await expect.poll(()=>firstAmount(page)).toBe('218');
  await expect(page.locator('#syncstate')).toHaveClass(/stale/);
  await expect(page.locator('#syncstate')).toBeVisible();
  await page.locator('#chatq').fill('only Paris');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('The Paris total is 120.');
  expect(statuses).toEqual([200,200]);                        // asked on the stored sheets: nothing refused
  expect(uploads).toHaveLength(1);
  await expect(page.locator('#syncstate')).not.toHaveClass(/stale/);
  expect((await (await page.request.get('/__state')).json()).storeReads).toBe(1);
});
// Each guard of the sheets-copy class met by its own case (the review of f5e189ad, 2026-12-17: seven guards could be
// damaged with every case passing). A sync from elsewhere can land between the page's upload of the person's edit and
// its question; a turn, a Recalculate and a direct run then hold the edit beside the other copy's cells and send it on
// Recalculate (the lost update, 2026-12-18; they had uploaded it again over them), a retry asks on the store's sheets
// without drawing them over the edit, a reload holding the edit keeps the page's sheets, and a kept edit is drawn on
// the sheet of its own name.
const storedOrders=state=>state.source.tables.find(table=>table.name==='orders').data;
// Another tab's sync of the tier sheet alone: Bronze's discount 5 is 7 in the stored sheets.
const otherTier=tables=>tables.map(table=>table.name==='tier'?{...table,data:table.data.replace('Bronze,3,0,5,','Bronze,3,0,7,')}:table);
const bronzeDiscount=page=>page.evaluate(()=>{const sh=BOOK.find(s=>s.cls==='input'&&s.name==='tier');return String(sh.rows[0][sh.cols.indexOf('discount_percent')]);});
async function editedAmount(page,value){
  const sid=await page.evaluate(()=>BOOK.find(s=>s.cls==='input'&&s.name==='orders').id);
  await page.evaluate(id=>pick(id),sid);
  const amount=await page.evaluate(()=>BOOK.find(s=>s.cls==='input'&&s.name==='orders').cols.indexOf('amount'));
  await page.locator(`#sheetcard td.wbc[data-sid="${sid}"][data-r="0"][data-c="${amount}"]`).click();
  await page.keyboard.type(value);
  await page.keyboard.press('Enter');
  await expect(page.locator('#syncstate')).toHaveClass(/stale/);
}
const editKept=page=>expect.poll(()=>page.evaluate(()=>heldInputEdits(convId()))).toBe(true);
// The tab's kept-edit records, by name: one a conversation (shared.js inputEditsName).
const editRecords=page=>page.evaluate(()=>Object.keys(sessionStorage).filter(k=>k.startsWith('pr_input_edits')).sort());
// The direct path (?chat=0): one run, each POST /api/reason's status recorded.
async function ranOnce(page){
  const uploads=[],statuses=[];
  page.on('request',request=>{
    if(new URL(request.url()).pathname==='/api/conversation/sync'&&request.method()==='POST')uploads.push(uploadedJSON(request));
  });
  page.on('response',response=>{
    if(new URL(response.url()).pathname==='/api/reason'&&response.request().method()==='POST')statuses.push(response.status());
  });
  await page.goto('/?load=orders-tiers');
  await page.locator('#q').fill('total amount');
  await page.getByRole('button',{name:'Ask',exact:true}).click();
  await expect.poll(()=>statuses).toEqual([200]);
  await expect.poll(()=>page.evaluate(()=>SETTLED)).toBe(true);
  expect(uploads).toHaveLength(1);
  await page.request.post('/__state',{data:{serveStore:true}});
  return {uploads,statuses};
}
const runAgain=async(page,statuses,n)=>{
  await page.locator('#chatq').fill('only Paris');
  await page.locator('#chatsend').click();
  await expect.poll(()=>statuses.length).toBe(n);
  await expect.poll(()=>page.evaluate(()=>SETTLED)).toBe(true);
};
// No cell is the same cell in both copies when the other copy changed an edited sheet's columns, or no longer has it:
// the page keeps the person's sheet whole, says so, and Recalculate sends it in place of theirs.
for(const [what,theirs,says] of [
  ['other columns',tables=>tables.map(t=>t.name==='orders'?{...t,data:t.data.replace('currency,amount','currency,total')}:t),
   'orders: other columns there than in your copy'],
  ['no such sheet',tables=>tables.map(t=>t.name==='orders'?{...t,name:'orders 2025'}:t),'without orders'],
])test(`an edited sheet the other copy holds with ${what} is kept whole, said, and sent on Recalculate`,async({page})=>{
  await mockAuth(page,'1');
  const {uploads,statuses}=await askedOnce(page);
  await page.request.post('/__state',{data:{replaceSource:{tables:theirs(uploads[0].tables)}}});
  const stored=(await storeNow(page)).source.hash;
  await editedAmount(page,'5');
  await page.locator('#chatq').fill('only Paris');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.turn-failure')).toContainText(says);
  await expect(page.locator('.turn-failure')).toContainText('Recalculate sends them in place of theirs');
  expect((await storeNow(page)).source.hash).toBe(stored);     // nothing was sent over them unseen
  expect(statuses).toEqual([200]);
  expect(await firstAmount(page)).toBe('5');
  await page.locator('.turn-failure button',{hasText:'Recalculate'}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('The Paris total is 120.');
  const after=await storeNow(page);
  expect(uploads[uploads.length-1].base_hash).toBe(stored);
  expect(storedOrders(after)).toContain(',GBP,5\n');
  expect(after.source.tables.map(t=>t.name)).toEqual(uploads[0].tables.map(t=>t.name));
});
// An order the other copy inserted above the edited one: its first row is another record, and the person's cell would
// have gone on it (the Accuracy review, 2026-12-18). The page holds without sending again, keeps the person's sheet, says
// the rows there are not the rows of this copy, and Recalculate sends the person's sheet.
test('an edit whose rows the other copy moved is held without sending, and Recalculate sends the person\'s sheet',async({page})=>{
  await mockAuth(page,'1');
  const {uploads,statuses}=await askedOnce(page);
  const inserted=uploads[0].tables.map(t=>t.name==='orders'?{...t,data:t.data.replace('\n','\n100,Irene Adler,London,Gold,Violin,GBP,40\n')}:t);
  await page.request.post('/__state',{data:{replaceSource:{tables:inserted}}});
  const stored=(await storeNow(page)).source.hash;
  await editedAmount(page,'5');                               // this tab: order 101's amount 118 -> 5
  await page.locator('#chatq').fill('only Paris');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.turn-failure')).toContainText('orders: the rows there are not the rows of your copy');
  await expect(page.locator('.turn-failure')).toContainText('Recalculate sends them in place of theirs');
  await page.waitForTimeout(500);
  let after=await storeNow(page);
  expect(after.syncRefused).toBe(1);
  expect(uploads).toHaveLength(2);                            // the edit's upload, refused; nothing sent after the 409
  expect(after.source.hash).toBe(stored);                     // nothing put on another order
  expect(statuses).toEqual([200]);
  expect(await firstAmount(page)).toBe('5');                  // the person's sheet kept here, whole
  await page.locator('.turn-failure button',{hasText:'Recalculate'}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('The Paris total is 120.');
  after=await storeNow(page);
  expect(uploads[uploads.length-1].base_hash).toBe(stored);
  expect(storedOrders(after)).toContain('101,Sherlock Holmes,London,Gold,"Magnifying Glass, Brass",GBP,5\n');
  expect(storedOrders(after)).not.toContain('Irene Adler');
});
// A client that names no base (the sidebar, or a page from before base_hash) syncs an older copy after the turn's upload
// and before its question: the person's cell and the other copy's are named side by side, and Recalculate sends the
// person's. The upload's own hash would have read the person's cell as the other copy's and dropped it.
const heldThenSent=async(page,statuses,count,{chat=true}={})=>{
  await expect(page.locator('.turn-failure')).toContainText('orders, amount, row 1: 218 there, 5 here');
  let after=await storeNow(page);
  expect(storedOrders(after)).toContain(',GBP,218\n');        // nothing was sent over the other copy unseen
  expect(statuses).toHaveLength(count-1);
  expect(await firstAmount(page)).toBe('5');
  await page.locator('.turn-failure button',{hasText:'Recalculate'}).click();
  await expect.poll(()=>statuses.length).toBe(count);
  after=await storeNow(page);
  expect(storedOrders(after)).toContain(',GBP,5\n');          // the person's value, once they had seen the other's
  if(chat) expect(after.reads[after.reads.length-1]).toBe(after.source.hash);   // the chat asked on the sheets it sent
  expect(await firstAmount(page)).toBe('5');
  return after;
};
test('a turn carrying the person\'s edit holds it over an older copy synced after its upload, and Recalculate sends it',async({page})=>{
  await mockAuth(page,'1');
  const {uploads,statuses}=await askedOnce(page);
  await editedAmount(page,'5');
  await page.request.post('/__state',{data:{syncBeforeAsk:{tables:elsewhere(uploads[0].tables)}}});
  await page.locator('#chatq').fill('only Paris');
  await page.getByRole('button',{name:'Send'}).click();
  const after=await heldThenSent(page,statuses,3);
  expect(statuses).toEqual([200,409,200]);
  expect(uploads).toHaveLength(4);                            // the first question's, the edit's, refused, and sent
  expect(after.syncRefused).toBe(1);
  await expect(page.locator('.turn-answer').last()).toContainText('The Paris total is 120.');
});
test('a Recalculate of the person\'s edit holds it over an older copy synced after its upload, and sends it on Recalculate',async({page})=>{
  await mockAuth(page,'1');
  const {uploads,statuses}=await askedOnce(page);
  await editedAmount(page,'5');
  await page.request.post('/__state',{data:{syncBeforeAsk:{tables:elsewhere(uploads[0].tables)}}});
  await page.locator('#syncstate').click();                   // Recalculate: its edit is synced before the turn starts
  const after=await heldThenSent(page,statuses,3);
  expect(statuses).toEqual([200,409,200]);
  expect(after.syncRefused).toBe(1);
  await expect(page.locator('#syncstate')).not.toHaveClass(/stale|recalculating/);
});
test('a direct run naming replaced sheets runs on the sheets the conversation stores, which the page shows',async({page})=>{
  await mockAuth(page,'0');
  const {uploads,statuses}=await ranOnce(page);
  const stored=elsewhere(uploads[0].tables);
  await page.request.post('/__state',{data:{replaceSource:{tables:stored}}});
  const before=await storeNow(page);
  await runAgain(page,statuses,3);
  const after=await storeNow(page);
  expect(statuses).toEqual([200,409,200]);
  expect(after.source.tables).toEqual(stored);                // the page's older copy was not uploaded over them
  expect(after.source.hash).toBe(before.source.hash);
  expect(uploads).toHaveLength(1);
  expect(after.storeReads).toBe(1);
  expect(await firstAmount(page)).toBe('218');
});
test('a direct run carrying the person\'s edit holds it over an older copy synced after its upload, and sends it on Recalculate',async({page})=>{
  await mockAuth(page,'0');
  const {uploads,statuses}=await ranOnce(page);
  await editedAmount(page,'5');
  await page.request.post('/__state',{data:{syncBeforeAsk:{tables:elsewhere(uploads[0].tables)}}});
  await page.locator('#chatq').fill('only Paris');
  await page.locator('#chatsend').click();
  const after=await heldThenSent(page,statuses,3,{chat:false});
  expect(statuses).toEqual([200,409,200]);
  expect(after.syncRefused).toBe(1);
});
test('a retry asked while the person holds an edit asks on replaced sheets and leaves the edit drawn',async({page})=>{
  await mockAuth(page,'1');
  await page.route('**/chat',async route=>{
    const body=route.request().postDataJSON(), response=await route.fetch();
    if(response.status()!==200||body.retry)return route.fulfill({response});
    const json=await response.json();
    json.traces[0].engine.check={state:'flagged',level:'likely_wrong',confidence:0.45,reason:'This answer is likely wrong.'};
    return route.fulfill({response,json});
  });
  const {uploads,statuses}=await askedOnce(page);
  await editedAmount(page,'5');
  await page.request.post('/__state',{data:{replaceSource:{tables:elsewhere(uploads[0].tables)}}});
  const turn=page.locator('.turn-pair').last();
  await turn.locator('.turn-check summary').click();
  await turn.locator('.checkretry').click();
  await expect.poll(()=>statuses.length).toBe(3);
  await expect(turn.locator('.turn-check')).not.toHaveClass(/check-retrying/);
  const after=await storeNow(page);
  expect(statuses).toEqual([200,409,200]);
  expect(after.storeReads).toBe(1);                           // the store's sheets were read, not drawn
  expect(storedOrders(after)).toContain(',GBP,218\n');        // a retry sends nothing of the page's
  expect(await firstAmount(page)).toBe('5');                  // the person's edit stays drawn, theirs to send
  await expect(page.locator('#syncstate')).toHaveClass(/stale/);
});
test('a reload holding the person\'s edit keeps the page\'s sheets over newer stored ones',async({page})=>{
  await mockAuth(page,'1');
  const {uploads}=await askedOnce(page);
  await editedAmount(page,'5');
  await editKept(page);
  const stored=otherTier(uploads[0].tables);
  expect(stored).not.toEqual(uploads[0].tables);
  await page.request.post('/__state',{data:{replaceSource:{tables:stored},stale:true}});
  await page.reload();
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
  await expect.poll(()=>firstAmount(page)).toBe('5');
  await page.waitForTimeout(1500);                            // a reload that opened the store's copy would have come by now
  expect(await bronzeDiscount(page)).toBe('5');               // the page's own tier sheet, not the other tab's
  expect(await firstAmount(page)).toBe('5');
  await expect(page.locator('#syncstate')).toHaveClass(/stale/);
  expect((await storeNow(page)).storeReads).toBe(0);
});
test('a kept edit is drawn on its own sheet when the chat reopens with its sheets in another order',async({page})=>{
  await mockAuth(page,'1');
  const {uploads}=await askedOnce(page);
  await editedAmount(page,'5');
  await editKept(page);
  const reordered=[...uploads[0].tables].reverse();          // the sidebar sends the tab in view first
  expect(reordered.map(table=>table.name)).toEqual(['tier','orders']);
  await page.request.post('/__state',{data:{replaceSource:{tables:reordered}}});
  await page.getByRole('button',{name:'Conversations',exact:true}).click();
  await Promise.all([page.waitForEvent('load'),page.locator('.convitem').first().click()]);   // opened again: the store's copy
  await page.waitForFunction(()=>typeof BOOK!=='undefined'&&BOOK.filter(s=>s.cls==='input').map(s=>s.name).join(',')==='tier,orders');   // it reloads once more on the way
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
  await expect.poll(()=>firstAmount(page)).toBe('5');        // the person's edit, on the orders sheet
  expect(await page.evaluate(()=>BOOK.find(s=>s.cls==='input'&&s.name==='tier').cols[0])).toBe('tier');
  await expect(page.locator('#syncstate')).toHaveClass(/stale/);
});
// A Recalculate stayed "Recalculating with the latest data", disabled, after its answer came (Chrome, 2026-12-17).
test('a recalculation ends with its turn',async({page})=>{
  await mockAuth(page,'1');
  await askedOnce(page);
  const sid=await page.evaluate(()=>BOOK.find(s=>s.cls==='input'&&s.name==='orders').id);
  await page.evaluate(id=>pick(id),sid);
  await page.locator(`#sheetcard td.wbc[data-sid="${sid}"][data-r="0"][data-c="0"]`).click();
  await page.keyboard.type('109');
  await page.keyboard.press('Enter');
  const sync=page.locator('#syncstate');
  await expect(sync).toBeVisible();
  await sync.click();
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
  await expect(sync).not.toHaveClass(/checking/);
  await expect(sync).not.toHaveClass(/stale/);
  await expect(sync).toBeHidden();
  expect(await page.evaluate(()=>RECALCULATING)).toBe(false);
});

// T1: a chat's turns are the ones the server kept as each settled, not the ones this tab's snapshot saved. A turn
// asked in another tab, or one whose page went before its snapshot was saved, was missing from every other tab and
// device (the Chrome gate of 00542-sar, 2026-12-15: 6 of 24 chats one turn short). A page whose snapshot lacks a kept
// turn opens the chat with every turn and on its latest answer's workbook, asking nothing again; one whose snapshot
// holds every turn opens as saved.
test('a chat opened again shows each sheet\'s own name and each answer\'s read-as line',async({page})=>{
  // The store names a sheet by its identifier, and the page drew that: "Sales (US)" came back as "sales_us" (2026-12-25).
  await mockAuth(page);await page.goto('/');
  const book=XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(book,XLSX.utils.aoa_to_sheet([['item','amount'],['x',100],['y',80]]),'Sales (US)');
  XLSX.utils.book_append_sheet(book,XLSX.utils.aoa_to_sheet([['item','cost'],['x',7],['y',8]]),'orders_2026');
  await page.locator('#file').setInputFiles({name:'theirs.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    buffer:Buffer.from(XLSX.write(book,{type:'buffer',bookType:'xlsx'}))});
  await expect(page.locator('#chips .nm')).toHaveText(['Sales (US)','orders_2026']);
  await page.locator('#q').fill('total amount');
  await page.getByRole('button',{name:'Ask',exact:true}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
  const line='read as \u201cthe total of amount\u201d', cid='c_0123456789abcdef0123456789abcdef';
  await expect(page.locator('.cotask')).toHaveText(line);
  await page.request.post('/__state',{data:{serveStore:true}});
  // Opened in a tab that never held it, from the store alone; then with the snapshot a page saved before the server kept the line.
  for(const snapshot of [null,'without its line']){
    await page.evaluate(keep=>{ const held=JSON.parse(sessionStorage.getItem('pr_conv_state')||'null');
      sessionStorage.clear(); if(keep&&held){held.turns.forEach(turn=>{delete turn.read;});sessionStorage.setItem('pr_conv_state',JSON.stringify(held));} },snapshot);
    await page.goto('/reason/'+cid);
    await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
    await expect(page.locator('.cotask')).toHaveText(line);
    await expect.poll(()=>page.evaluate(()=>SHEETS.map(sheet=>sheet.name))).toEqual(['Sales (US)','orders_2026']);
    await expect(page.locator('.wtab',{hasText:'Sales (US)'})).toHaveCount(1);
    await expect(page.locator('.wtab',{hasText:'sales_us'})).toHaveCount(0);
    expect(await page.evaluate(()=>SHEETS.map((_,at)=>storedName(at)))).toEqual(['sales_us','orders_2026']);
  }
});

test('a turn kept on the server but missing from this tab\'s snapshot is in the chat when it reloads',async({page})=>{
  await mockAuth(page);
  await page.goto('/?load=orders-tiers');
  await page.locator('#q').fill('total amount');
  await page.getByRole('button',{name:'Ask',exact:true}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
  await expect.poll(()=>page.evaluate(()=>JSON.parse(sessionStorage.getItem('pr_conv_state')||'{}').turns?.length||0)).toBe(1);
  const first=await page.evaluate(()=>sessionStorage.getItem('pr_conv_state'));
  await page.locator('#chatq').fill('only Paris');
  await page.getByRole('button',{name:'Send'}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('The Paris total is 120.');
  await expect.poll(()=>page.evaluate(()=>JSON.parse(sessionStorage.getItem('pr_conv_state')||'{}').turns?.length||0)).toBe(2);
  const both=await page.evaluate(()=>sessionStorage.getItem('pr_conv_state'));
  const before=(await (await page.request.get('/__state')).json()).requestCount;
  // This tab's snapshot from before the second turn, as a tab that never saw it would hold.
  await page.evaluate(saved=>sessionStorage.setItem('pr_conv_state',saved),first);
  await page.reload();
  await expect(page.locator('.turn.user')).toHaveCount(2);
  await expect(page.locator('.turn.user').last()).toContainText('only Paris');
  await expect(page.locator('.turn-answer').last()).toContainText('The Paris total is 120.');
  await expect(page.locator('.wb.result tbody')).toContainText('120');
  await expect(page.locator('.turn-failure')).toHaveCount(0);
  // Saved again with every turn, each under the key the server keeps it by; a reload then opens as saved.
  await expect.poll(()=>page.evaluate(()=>JSON.parse(sessionStorage.getItem('pr_conv_state')||'{}').turns?.length||0)).toBe(2);
  const keys=(await (await page.request.get('/__state')).json()).kept.map(turn=>turn.key);
  expect(await page.evaluate(()=>JSON.parse(sessionStorage.getItem('pr_conv_state')).turns.map(turn=>turn.key))).toEqual(keys);
  await page.evaluate(saved=>sessionStorage.setItem('pr_conv_state',saved),both);
  await page.reload();
  await expect(page.locator('.turn.user')).toHaveCount(2);
  await expect(page.locator('.wb.result tbody')).toContainText('120');
  expect((await (await page.request.get('/__state')).json()).requestCount).toBe(before);
});

test('signed-in conversations remain reachable on mobile home',async({page})=>{
  await page.setViewportSize({width:390,height:844});
  await mockAuth(page);
  await page.goto('/');
  await page.getByRole('button',{name:'Login'}).click();
  const menu=page.getByRole('button',{name:'Conversations',exact:true});
  await expect(menu).toBeVisible();
  await expect(menu).toHaveAttribute('aria-expanded','false');
  await expect(page.locator('#drawer')).toHaveAttribute('aria-hidden','true');
  expect(await page.locator('#drawer').evaluate(element=>element.inert)).toBe(true);
  await menu.click();
  await expect(menu).toHaveAttribute('aria-expanded','true');
  await expect(page.locator('#drawer')).toHaveAttribute('aria-hidden','false');
  await expect(page.locator('body')).toHaveClass(/chat-nav-open/);
  await expect(page.getByRole('button',{name:'New chat'})).toBeVisible();
  await expect(page.locator('#drawerback')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(menu).toHaveAttribute('aria-expanded','false');
});

for(const use of ['sql','py','both']){
  for(const chat of ['0','1']){
    test(`execution mode ${use} survives ${chat==='1'?'chat':'direct'} navigation and follow-up`,async({page})=>{
      await mockAuth(page,chat);
      const endpoint=chat==='1'?'/chat':'/api/reason';
      await page.goto('/?load=orders-tiers&use='+use);
      await page.locator('#q').fill('total amount');
      const first=page.waitForRequest(req=>new URL(req.url()).pathname===endpoint&&req.method()==='POST');
      await page.getByRole('button',{name:'Ask'}).click();
      expect((await first).postDataJSON().use).toBe(use);
      await expect(page).toHaveURL(new RegExp(`/reason/${conversationPattern()}\\?use=${use}$`));
      await expect(page.locator('.wb.result tbody')).toContainText('180');
      const followup=page.waitForRequest(req=>new URL(req.url()).pathname===endpoint&&req.method()==='POST');
      await page.locator('#chatq').fill('only Paris');
      await page.getByRole('button',{name:'Send'}).click();
      expect((await followup).postDataJSON().use).toBe(use);
      await expect(page.locator('.wb.result tbody')).toContainText('120');
    });
  }
}

// A snapshot over 1 MiB is compacted and restores from the server's analysis. When its last turn was a
// clarification, with no analysis of its own, the page stopped at "needs recovery" although the earlier
// answer was on the server (2026-10-04).
test('a compacted chat whose last turn made no analysis reopens on its latest analysis',async({page})=>{
  await mockAuth(page);
  await page.goto('/?load=orders-tiers');
  await page.locator('#q').fill('total amount');
  await page.getByRole('button',{name:'Ask'}).click();
  await expect(page.locator('.wb.result tbody')).toContainText('180');
  await expect.poll(()=>page.evaluate(()=>!!sessionStorage.getItem('pr_conv_state'))).toBe(true);
  await page.evaluate(()=>{
    const st=JSON.parse(sessionStorage.getItem('pr_conv_state'));
    st.compacted=true; st.viewedAnalysis=null;
    st.turns.push({q:'which one?',reply:'Which Amount column should I use?',analysis:null});
    sessionStorage.setItem('pr_conv_state',JSON.stringify(st));
  });
  const before=(await (await page.request.get('/__state')).json()).requestCount;
  await page.reload();
  await expect(page.locator('.wb.result tbody')).toContainText('180');
  await expect(page.getByText(/needs recovery/)).toHaveCount(0);
  await expect(page.locator('.turn.user')).toHaveCount(2);
  expect((await (await page.request.get('/__state')).json()).requestCount).toBe(before);
});

// The direct path sends its job again when nothing has arrived for 90 s. The engine answers a repeated
// jobId only for the same input, and the re-send rebuilt its body after the stream had named the new
// conversation, so every re-send was refused 409 and the page gave up (2026-10-04).
test('a re-sent direct question carries the body it was first sent with',async({page})=>{
  await page.clock.install();
  await mockAuth(page,'0');
  const bodies=[];
  await page.route('**/api/reason',async route=>{
    if(route.request().method()!=='POST')return route.continue();
    const body=route.request().postData();
    bodies.push(body);
    if(bodies.length===1){
      // The first response is lost, and the stream has meanwhile named the conversation.
      await page.evaluate(()=>setConversation('c_'+'1'.repeat(32)));
      return route.abort();
    }
    if(body!==bodies[0])return route.fulfill({status:409,contentType:'application/json',
      body:JSON.stringify({error:'This request ID belongs to a different input. Start a new request.'})});
    return route.continue();
  });
  await page.goto('/?load=orders-tiers');
  await page.locator('#q').fill('total amount');
  await page.getByRole('button',{name:'Ask'}).click();
  await expect.poll(()=>bodies.length).toBe(1);
  await page.clock.runFor(91000);
  await page.clock.runFor(5000);
  await expect(page.locator('.wb.result tbody')).toContainText('180',{timeout:15000});
  expect(bodies.length).toBe(2);
  expect(bodies[1]).toBe(bodies[0]);
});

// The source chip must leave "checking" when an orchestrated (chat) turn settles, not wait for some
// later repaint: a Google-sourced answer kept showing "Checking source data" (found in the Sheets add-on).
test('a settled chat answer from a Google source shows the source as current',async({page})=>{
  await mockAuth(page);
  await page.addInitScript(()=>{
    sessionStorage.setItem('pr_world_tables',JSON.stringify([
      {name:'orders',data:'order_id,city,amount\n1,Paris,120\n2,Lyon,60',source:{kind:'google-sheets'}},
    ]));
    sessionStorage.setItem('pr_world_q','total amount');
  });
  await page.goto('/reason');
  await expect(page.locator('.turn-answer').last()).toHaveText('Your total is 180.');
  await expect(page.locator('#syncstate')).toHaveClass(/current/);
});

// One conversation's source record was read by the next one its tab opened: arriving home after a conversation (by
// its address, by Back or by a reload) and asking, the new conversation's snapshot carried the first one's source hash,
// and 75 of the gate account's 86 conversations offered "Answer is stale. Recalculate" when opened (the eleventh outside
// review, 2026-12-17). The store says whether an answer is stale (engine/conversations.py _answer_stale); this fake
// answers as it does and keeps what a page saves as the store did, a hash included. A conversation whose sheets did
// change after its answer still says so.
const OPENED='c_'+'e'.repeat(32), CHANGED='c_'+'f'.repeat(32);
async function storedConversations(page){
  const saved=new Map(), payments=[{name:'payments',data:'amount\n10'}];
  page.on('response',async response=>{
    if(new URL(response.url()).pathname!=='/api/conversation/sync'||!response.ok())return;
    const sent=uploadedJSON(response.request()), body=await response.json();
    saved.set(body.conversation_id,{...(saved.get(body.conversation_id)||{}),tables:sent.tables,hash:body.source_hash});
  });
  await page.context().route('**/api/conversation/state',async route=>{
    const body=route.request().postDataJSON();
    saved.set(body.id,{...(saved.get(body.id)||{}),state:body.state});
    await route.fulfill({json:{saved:body.id,stale:false}});
  });
  await page.context().route('**/api/conversation?id=*',async route=>{
    const id=new URL(route.request().url()).searchParams.get('id'), mine=saved.get(id);
    const stored=id===OPENED?{question:'total commission',tables:payments,source_hash:'a'.repeat(64),dataset_version:1,stale:false,
        state:{v:3,cid:id,turns:[{q:'total commission',reply:'Your commission is 10.'}],sourceHash:'a'.repeat(64)}}
      :id===CHANGED?{question:'total commission',tables:[{name:'payments',data:'amount\n12'}],source_hash:'d'.repeat(64),
        dataset_version:2,stale:true,state:{v:3,cid:id,turns:[{q:'total commission',reply:'Your commission is 10.'}],sourceHash:'c'.repeat(64)}}
      :mine&&mine.state?{question:'total amount',tables:mine.tables,source_hash:mine.hash,dataset_version:1,stale:false,state:mine.state}:null;
    if(!stored)return route.fallback();
    await route.fulfill({json:{conversation_id:id,turns:[],...stored}});
  });
  return saved;
}
async function reopened(page,id){
  const fresh=await page.context().newPage();
  await mockAuth(fresh);
  await fresh.goto('/reason/'+id);
  return fresh;
}
for(const arrival of ['address','Back','reload'])test('a conversation asked after arriving home by '+arrival+' is not stale by the one before it',async({page})=>{
  await mockAuth(page);
  const saved=await storedConversations(page);
  if(arrival==='Back')await page.goto('/');
  await page.goto('/reason/'+OPENED);
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  if(arrival==='Back')await page.goBack();
  else await page.goto('/');
  if(arrival==='reload')await page.reload();
  await expect(page).toHaveURL(/\/$/);
  await page.locator('#file').setInputFiles({name:'orders.csv',mimeType:'text/csv',buffer:Buffer.from('order_id,city,amount\n1,Paris,120\n2,Lyon,60')});
  await expect(page.locator('#chips .nm')).toHaveText(['orders']);
  await page.locator('#q').fill('total amount');
  await page.getByRole('button',{name:'Ask',exact:true}).click();
  await expect(page).toHaveURL(new RegExp(`/reason/${conversationPattern()}`));
  await expect(page.locator('.turn-answer').last()).toHaveText('Your total is 180.');
  await expect(page.locator('#syncstate')).not.toHaveClass(/stale/);
  const id=new URL(page.url()).pathname.split('/').pop();
  await expect.poll(()=>!!(saved.get(id)&&saved.get(id).state)).toBe(true);
  const fresh=await reopened(page,id);
  await expect(fresh.locator('.turn-answer').last()).toContainText('Your total is 180.');
  await expect(fresh.locator('#syncstate')).toBeHidden();
  await expect(fresh.locator('#syncstate')).not.toHaveClass(/stale/);
  // the control: a conversation whose sheets changed after its answer, opened in its own tab, says so
  const changed=await reopened(page,CHANGED);
  await expect(changed.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  await expect(changed.locator('#syncstate')).toHaveClass(/stale/);
  await expect(changed.locator('#syncstate')).toBeVisible();
});

// An edit of a source cell wrote "stale" into the record that holds the store's word on the answer, and its undo
// cleared only the page's own sign of the edit: an edit undone left "Answer is stale. Recalculate" (the thirteenth outside
// review, 2026-12-17). An edit is the page's own fact; the store's word stands under it.
async function editSource(page,value){
  const sid=await page.evaluate(()=>BOOK.find(s=>s.cls==='input').id);
  await page.evaluate(id=>pick(id),sid);
  await page.locator(`#sheetcard td.wbc[data-sid="${sid}"][data-r="0"][data-c="0"]`).click();
  await page.keyboard.type(value);
  await page.keyboard.press('Enter');
  return sid;
}
for(const [id,stored] of [[OPENED,'current'],[CHANGED,'stale']])test('a source edit undone leaves the store\'s word on the answer: '+stored,async({page})=>{
  await mockAuth(page);
  await storedConversations(page);
  await page.goto('/reason/'+id);
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  const sync=page.locator('#syncstate'),stale=stored==='stale';
  if(stale)await expect(sync).toHaveClass(/stale/); else await expect(sync).not.toHaveClass(/stale/);
  const stored0=await page.evaluate(()=>String((BOOK.find(s=>s.cls==='input').rows[0]||[])[0]));
  const sid=await editSource(page,'99');
  await expect(page.locator(`#sheetcard td.wbc[data-sid="${sid}"][data-r="0"][data-c="0"]`)).toHaveText('99');
  await expect(sync).toHaveClass(/stale/);
  await expect(sync).toBeVisible();
  await page.keyboard.press('Control+z');
  await expect(page.locator(`#sheetcard td.wbc[data-sid="${sid}"][data-r="0"][data-c="0"]`)).toHaveText(stored0);
  if(stale){
    await expect(sync).toHaveClass(/stale/);
    await expect(sync).toBeVisible();
  }else{
    await expect(sync).not.toHaveClass(/stale/);
  }
  // An edit not yet recalculated is the person's and outlives a reload, drawn with its sign: a reload drew the stored
  // sheets and the edit was gone, with no word of it (the review, 2026-12-17). Edited back to the stored value, the
  // store's word stands alone again, also after the next reload.
  await editSource(page,'77');
  await expect(sync).toHaveClass(/stale/);
  await expect.poll(()=>page.evaluate(id=>heldInputEdits(id),id)).toBe(true);
  await page.reload();
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  const first=()=>page.evaluate(()=>String((BOOK.find(s=>s.cls==='input').rows[0]||[])[0]));
  await expect.poll(first).toBe('77');
  await expect(sync).toHaveClass(/stale/);
  await expect(sync).toBeVisible();
  await expect(page.locator('.turn-failure')).toHaveCount(0);
  await editSource(page,stored0);
  await expect.poll(first).toBe(stored0);
  if(stale)await expect(sync).toHaveClass(/stale/); else await expect(sync).not.toHaveClass(/stale/);
  await expect.poll(()=>editRecords(page)).toEqual([]);
  await page.reload();
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  expect(await first()).toBe(stored0);
  if(stale)await expect(sync).toHaveClass(/stale/); else await expect(sync).not.toHaveClass(/stale/);
});
// Another conversation's edit never shows: the record names the conversation it was made in. Nor does opening another
// conversation drop it: the one record of before went then, and coming back found the edit gone with no word (Codex's
// case, 2026-12-20).
test('an edit kept for one conversation is not drawn in another, and is there when it opens again',async({page})=>{
  await mockAuth(page);
  await storedConversations(page);
  await page.goto('/reason/'+OPENED);
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  await editSource(page,'55');
  await expect.poll(()=>page.evaluate(id=>heldInputEdits(id),OPENED)).toBe(true);
  await page.goto('/reason/'+CHANGED);
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  const first=()=>page.evaluate(()=>String((BOOK.find(s=>s.cls==='input').rows[0]||[])[0]));
  await expect.poll(first).toBe('12');
  expect(await page.evaluate(()=>EDITED)).toBe(false);
  expect(await editRecords(page)).toEqual(['pr_input_edits local-dev '+OPENED]);
  await page.goBack();
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  await expect.poll(first).toBe('55');
  await expect(page.locator('#syncstate')).toHaveClass(/stale/);
});
// Nor another account's: a record left in this tab under another account is not drawn and goes (the review, 2026-12-17).
test('an edit kept under another account in this tab is never drawn',async({page})=>{
  await mockAuth(page);
  await storedConversations(page);
  await page.addInitScript(id=>{ if(sessionStorage.getItem('pr_planted'))return; sessionStorage.setItem('pr_planted','1');
    sessionStorage.setItem('pr_input_edits_of','another-user '+id);
    sessionStorage.setItem('pr_input_edits',JSON.stringify([{si:0,name:'payments',data:'amount\n4242'}])); },OPENED);
  await page.goto('/reason/'+OPENED);
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  await expect.poll(()=>page.evaluate(()=>sessionStorage.getItem('pr_input_edits_of'))).toBe(null);
  expect(await page.evaluate(()=>String((BOOK.find(s=>s.cls==='input').rows[0]||[])[0]))).toBe('10');
  expect(await page.evaluate(()=>EDITED)).toBe(false);
});
// The kept edit goes with New chat, with sign-out, and when the tab's storage refuses it; Recalculate sends it.
for(const leaving of ['New chat','Sign out','storage full'])test('an edit kept for a reload goes with '+leaving,async({page})=>{
  await mockAuth(page);
  await storedConversations(page);
  await page.goto('/reason/'+OPENED);
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  await editSource(page,'55');
  await expect.poll(()=>editRecords(page)).toEqual(['pr_input_edits local-dev '+OPENED]);
  if(leaving==='storage full'){
    // past the tab's storage the edit stays on the page and the record goes: a reload never draws an older edit
    await page.evaluate(()=>{ SHEET_HANDOFF.put=async()=>{ const e=new Error('quota'); e.name='QuotaExceededError'; throw e; }; });
    await editSource(page,'66');
    await expect(page.locator('#syncstate')).toHaveClass(/stale/);
    await expect.poll(()=>editRecords(page)).toEqual([]);
    expect(await page.evaluate(()=>String((BOOK.find(s=>s.cls==='input').rows[0]||[])[0]))).toBe('66');
    await page.reload();
    await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
    expect(await page.evaluate(()=>String((BOOK.find(s=>s.cls==='input').rows[0]||[])[0]))).toBe('10');
    return;
  }
  if(leaving==='New chat') await page.evaluate(()=>newConversation());   // the rail's New chat button
  else{ await page.evaluate(()=>{ const menu=document.getElementById('accountmenu'); if(menu)menu.classList.add('open'); });
    await page.locator('#signoutbtn').click({force:true}); }
  await expect(page).not.toHaveURL(/\/reason\//);
  await expect.poll(()=>editRecords(page)).toEqual([]);
});
test('an edit kept for a reload goes with the Recalculate that sends it',async({page})=>{
  await mockAuth(page,'1');
  await askedOnce(page);
  const sid=await page.evaluate(()=>BOOK.find(s=>s.cls==='input'&&s.name==='orders').id);
  await page.evaluate(id=>pick(id),sid);
  await page.locator(`#sheetcard td.wbc[data-sid="${sid}"][data-r="0"][data-c="0"]`).click();
  await page.keyboard.type('109');
  await page.keyboard.press('Enter');
  await expect.poll(()=>editRecords(page)).toEqual([await page.evaluate(()=>inputEditsName(editsOf(convId())))]);
  await page.locator('#syncstate').click();
  await expect(page.locator('.turn-answer').last()).toContainText('Your total is 180.');
  await expect.poll(()=>editRecords(page)).toEqual([]);
});
// Codex's cases (2026-12-20), each lost the person's edit on the released record: a reload at once after an edit, and
// after its undo (the record was written 300 ms later, in idle time, and the page left first); an upload that failed
// (the record went when the edit was written into the sheets the turn sent, before the store took them); an edit held
// beside another copy's cell (a reload drew the store's cell); and the one record a page from before kept, when another
// conversation opened first.
for(const journey of ['at once','after its undo'])test('a reload '+journey+' keeps what the person sees',async({page})=>{
  await mockAuth(page);
  await storedConversations(page);
  await page.goto('/reason/'+OPENED);
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  const first=()=>page.evaluate(()=>String((BOOK.find(s=>s.cls==='input').rows[0]||[])[0]));
  const stored0=await first();
  await editSource(page,'55');
  if(journey==='after its undo'){
    await editKept(page);
    await page.keyboard.press('Control+z');
    await expect.poll(first).toBe(stored0);
  }
  await page.reload();
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  await page.waitForTimeout(500);
  expect(await first()).toBe(journey==='at once'?'55':stored0);
  expect(await page.evaluate(()=>EDITED)).toBe(journey==='at once');
});
test('an upload that fails keeps the edit, shown as not sent and kept for a reload',async({page})=>{
  await mockAuth(page,'1');
  await askedOnce(page);
  await editedAmount(page,'5'); await editKept(page);
  let failed=0;
  await page.route('**/api/conversation/sync',route=>{failed++;return route.fulfill({status:503,json:{error:'test outage'}});});
  await page.locator('#syncstate').click();
  await expect.poll(()=>failed).toBeGreaterThan(0);
  await expect(page.locator('.turn-failure')).toBeVisible();
  expect(await firstAmount(page)).toBe('5');
  expect(await page.evaluate(()=>EDITED)).toBe(true);           // not sent, and said so
  expect(await page.evaluate(()=>heldInputEdits(convId()))).toBe(true);
  await page.unroute('**/api/conversation/sync');
  await page.reload();
  await expect.poll(()=>firstAmount(page)).toBe('5');
  expect(await page.evaluate(()=>EDITED)).toBe(true);
  await page.locator('#syncstate').click();
  await expect.poll(async()=>storedOrders(await storeNow(page))).toContain(',GBP,5\n');
  await expect.poll(()=>editRecords(page)).toEqual([]);
});
test('an edit held beside another copy\'s cell is still there after a reload',async({page})=>{
  await mockAuth(page,'1');
  const {uploads}=await askedOnce(page);
  await editedAmount(page,'5');
  await page.request.post('/__state',{data:{syncBeforeAsk:{tables:elsewhere(uploads[0].tables)}}});
  await page.locator('#chatq').fill('only Paris');
  await page.locator('#chatsend').click();
  await expect(page.locator('.turn-failure')).toContainText('218 there, 5 here');
  await expect.poll(()=>page.evaluate(()=>EDITED&&!!FAILMSG)).toBe(true);
  expect(storedOrders(await storeNow(page))).toContain(',GBP,218\n');
  await page.reload();
  await expect.poll(()=>firstAmount(page)).toBe('5');
  expect(await page.evaluate(()=>EDITED)).toBe(true);
});
// An edit's record is its own conversation's, whenever it is written. Opening another chat from the drawer names that
// chat this tab's conversation before the page leaves (workbook-conversations.js loadConversation), and the edit's
// write, owed until the page left, was made then under the other chat's name: its sheet of the same name opened with
// this chat's edit drawn over it, and an undo owed then dropped the other chat's own kept edit.
for(const journey of ['edit','undo'])test('an edit\'s record owed when another chat opens is its own chat\'s: '+journey,async({page})=>{
  await mockAuth(page);
  await storedConversations(page);
  const first=()=>page.evaluate(()=>String((BOOK.find(s=>s.cls==='input').rows[0]||[])[0]));
  if(journey==='undo'){
    await page.goto('/reason/'+CHANGED);
    await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
    await editSource(page,'33');
    await editKept(page);
  }
  await page.goto('/reason/'+OPENED);
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  await expect.poll(first).toBe('10');
  await editSource(page,'55');
  if(journey==='undo'){
    await editKept(page);
    await page.keyboard.press('Control+z');
    await expect.poll(first).toBe('10');
  }
  await page.evaluate(id=>{ openConversation(id); },CHANGED);     // at once, before the owed write
  await expect(page).toHaveURL(new RegExp('/reason/'+CHANGED));
  await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
  await page.waitForTimeout(500);
  expect(await first()).toBe(journey==='edit'?'12':'33');
  expect(await page.evaluate(()=>EDITED)).toBe(journey==='undo');
  expect(await editRecords(page)).toEqual(journey==='edit'?['pr_input_edits local-dev '+OPENED]:['pr_input_edits local-dev '+CHANGED]);
  if(journey==='edit'){
    await page.goBack();
    await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
    await expect.poll(first).toBe('55');
  }
});
test('the one record a page from before kept is drawn in its own conversation after another opens',async({page})=>{
  await mockAuth(page);
  await storedConversations(page);
  await page.addInitScript(id=>{
    if(sessionStorage.getItem('seeded'))return;
    sessionStorage.setItem('seeded','1');
    sessionStorage.setItem('pr_input_edits_of','local-dev '+id);
    sessionStorage.setItem('pr_input_edits',JSON.stringify([{si:0,name:'payments',data:'amount\n4242'}]));
  },OPENED);
  for(const [id,value] of [[CHANGED,'12'],[OPENED,'4242']]){
    await page.goto('/reason/'+id);
    await expect(page.locator('.turn-answer').last()).toContainText('Your commission is 10.');
    await expect.poll(()=>page.evaluate(()=>String(BOOK.find(s=>s.cls==='input').rows[0][0])),{timeout:3000}).toBe(value);
  }
  expect(await editRecords(page)).toEqual(['pr_input_edits local-dev '+OPENED]);
});

// Owner, 2026-11-27: "never ever wait for neon to show engine's answer. Always show engine's answer immediately ... and
// show only icons ... And the icon can change into retry loading for errors like Very likely Wrong". The engine's
// answer and its mark are on screen at once and the question box is open; the retry of an answer served very likely
// wrong is another /chat request (retry:true, the transcript before the turn) the page sends by itself, and its
// answer takes the turn's place wherever the turn is by then. Until then the turn held the question box for the
// second judge's mark and for the retry.
test('an answer very likely wrong is shown at once and replaced in place by its background retry',async({page})=>{
  await mockAuth(page);
  await page.addInitScript(()=>{
    sessionStorage.setItem('pr_world_tables',JSON.stringify([{name:'orders',data:'order_id,city,amount\n1,Paris,120\n2,Lyon,60'}]));
    sessionStorage.setItem('pr_world_q','total amount');
  });
  const erred={state:'erred',level:'very_likely_wrong',confidence:0.31,reason:'This answer is very likely wrong. I read this as “the count of city”, 31% sure.'};
  const retried={state:'retried',level:'likely_correct',confidence:null,reason:'Retried: Gemini 4 Neon wrote this query. Adds amount over every order.',
    retry:{sql:'SELECT SUM("amount") FROM "orders"',model:'gemini-4-neon'}};
  const sent=[]; let release; const held=new Promise(resolve=>{release=resolve;});
  await page.route('**/chat',async route=>{
    const body=route.request().postDataJSON(); sent.push(body);
    const response=await route.fetch(), json=await response.json();
    if(body.retry){ await held; json.reply='180'; json.traces[0].engine.check=retried; }
    else if(body.message==='total amount'){ json.reply='2'; json.traces[0].engine.check=erred;
      json.history=[{role:'user',content:'total amount'},{role:'assistant',content:'2'}]; }
    else json.traces[0].engine.check={state:'answered',level:'very_likely_correct',confidence:0.95,reason:'I read this as “the total of amount where city is Paris”, 95% sure.'};
    await route.fulfill({response,json});
  });
  await page.goto('/reason');
  // the engine's answer and its mark, at once; the retry is out, the icon loads, and the question box is open
  const first=page.locator('.turn-pair').first();
  await expect(first.locator('.convmsg')).toContainText('2');
  await expect(first.locator('.turn-check')).toHaveClass(/check-very_likely_wrong check-retrying/);
  await expect(first.locator('.checkspin')).toBeVisible();
  await expect(page.locator('#chatsend')).toBeEnabled();
  await expect.poll(()=>sent.length).toBe(2);
  expect(sent[1].retry).toBe(true);
  expect(sent[1].message).toBe('total amount');
  expect(sent[1].history).toEqual([]);
  expect(sent[1].turnId).toBeUndefined();
  // a follow-up is asked and answered while the retry is still out
  await page.locator('#chatq').fill('only Paris');
  await page.locator('#chatsend').click();
  await expect(page.locator('.turn-answer').last()).toContainText('The Paris total is 120.');
  await expect(page.locator('.turn-pair').last().locator('.turn-check')).toHaveClass(/check-very_likely_correct/);
  await expect(first.locator('.turn-check')).toHaveClass(/check-retrying/);
  await expect(first.locator('.convmsg')).toContainText('2');
  // the retry comes back: its answer takes the first turn's place, and the mark keeps what the first answer was
  release();
  await expect(first.locator('.turn-check')).toHaveClass(/check-likely_correct/);
  await expect(first.locator('.turn-check')).not.toHaveClass(/check-retrying/);
  await expect(first.locator('.convmsg')).toContainText('180');
  await first.locator('.turn-check summary').click();
  await expect(first.locator('.checkfirst p')).toHaveText(['First answer: 2','This answer is very likely wrong. I read this as “the count of city”, 31% sure.']);
  await expect(first.locator('.checksql')).toContainText('SELECT SUM("amount") FROM "orders"');
  await expect(first.locator('.checkretry')).toBeVisible();
  expect(sent.filter(body=>body.retry).length).toBe(1);
  // the transcript the next question is asked with holds the retry's answer in the first turn's place
  await page.locator('#chatq').fill('top selling products');
  await page.locator('#chatsend').click();
  await expect.poll(()=>sent.length).toBe(4);
  expect(sent[3].history[1]).toEqual({role:'assistant',content:'180'});
});

// The same retry coming back while its turn is still the last one: the answer changes in view, the workbook opens the
// retry's stored analysis, and a retry that does not come back leaves the first answer with its mark and a Retry. So
// does a retry the chat answers with its sentence for a failed engine call (a normal response, no mark in its trace):
// until 2026-11-28 that sentence took the answer's place and the mark went with it. A retry that finds the sheet cannot
// answer the question withdraws the first reading: its reason is the reply, with no mark, and the first reading's steps
// and result leave the workbook (the owner's entry list, 2026-12-22: a filter step that kept one row and a result
// of 1 stood beside "The spreadsheet does not include a country column").
for(const outcome of ['answers','fails','errors','answered in another tab first','finds the sheet cannot answer'])test('a retry that '+outcome+' settles the live turn in place',async({page})=>{
  await mockAuth(page);
  await page.addInitScript(()=>{
    sessionStorage.setItem('pr_world_tables',JSON.stringify([{name:'orders',data:'order_id,city,amount\n1,Paris,120\n2,Lyon,60'}]));
    sessionStorage.setItem('pr_world_q','total amount');
  });
  const sent=[];
  await page.route('**/chat',async route=>{
    const body=route.request().postDataJSON(); sent.push(body);
    if(body.retry&&outcome==='fails')return route.fulfill({status:503,json:{error:'Prereasoner is busy; try again shortly'}});
    const response=await route.fetch(), json=await response.json();
    if(body.retry&&outcome==='errors'){
      json.reply="Prereasoner couldn't answer that right now. Please ask again in a moment.";
      json.traces=[{jobId:'retry',question:body.message,engine:{status:'error',error:'engine unavailable'}}];
      return route.fulfill({response,json});
    }
    if(body.retry&&outcome==='finds the sheet cannot answer'){
      json.reply='The sheet has no column of costs.';
      json.traces=[{jobId:'retry',question:body.message,engine:{status:'clarify',clarify:{reason:json.reply,dropped:[]},
        check:{state:'retried',level:null,confidence:null,answerable:false,reason:json.reply}}}];
      return route.fulfill({response,json});
    }
    json.reply=body.retry?'180':'2';
    json.traces[0].engine.check=body.retry
      ? {state:'retried',level:'likely_correct',confidence:null,reason:'Retried: Gemini 4 Neon wrote this query.',retry:{sql:'SELECT SUM("amount") FROM "orders"'}}
      : {state:'erred',level:'very_likely_wrong',confidence:0.31,reason:'This answer is very likely wrong.'};
    // The server kept a newer retry's answer under the turn's key (another tab's): the chat's reply says so.
    if(body.retry&&outcome==='answered in another tab first')json.kept={outcome:'conflict',retry:{reply:'190',
      check:{state:'retried',level:'likely_correct',reason:'Retried in another tab.'},analysis:null,calls:[]}};
    await route.fulfill({response,json});
  });
  await page.goto('/reason');
  const turn=page.locator('.turn-pair').last();
  await expect.poll(()=>sent.length).toBe(2);
  if(outcome==='finds the sheet cannot answer')await expect(turn.locator('.turn-check')).toHaveCount(0);   // no mark is left
  else await expect(turn.locator('.turn-check')).not.toHaveClass(/check-retrying/);
  await expect(page.locator('#chatsend')).toBeEnabled();
  await expect(page.locator('.turn-note[role=alert]')).toHaveCount(0);
  if(outcome==='answers'){
    await expect(turn.locator('.turn-answer')).toContainText('180');
    await expect(turn.locator('.turn-check')).toHaveClass(/check-likely_correct/);
    await expect(page.locator('.wb.result tbody')).toContainText('180');
  }else if(outcome==='finds the sheet cannot answer'){
    await expect(turn.locator('.turn-answer')).toHaveText('The sheet has no column of costs.');
    await expect(turn.locator('.turn-check')).toHaveCount(0);
    await expect(page.locator('.wb.result')).toHaveCount(0);    // the first reading's result is no answer's
    expect(await page.evaluate(()=>BOOK.filter(s=>s.cls==='deriv').length)).toBe(0);
    expect(await page.evaluate(()=>BOOK.filter(s=>s.cls==='input').length)).toBe(1);   // the person's sheet stays
    await expect(page.locator('#rail .resultline')).toHaveCount(0);
  }else if(outcome==='answered in another tab first'){
    await expect(turn.locator('.turn-answer')).toContainText('190');
    await expect(turn.locator('.turn-answer')).not.toContainText('180');
    await expect(turn.locator('.turn-check')).toHaveClass(/check-likely_correct/);
    expect(await page.evaluate(()=>REVISIONS.at(-1).now)).toBe('190');   // the transcript the assistant reads is revised by it
  }else{
    await expect(turn.locator('.turn-answer')).toContainText('2');
    await expect(turn.locator('.turn-check')).toHaveClass(/check-very_likely_wrong/);
    await turn.locator('.turn-check summary').click();
    await expect(turn.locator('.checklevel')).toHaveText('Very likely wrong');
    await expect(turn.locator('.checkreason')).toHaveCount(0);   // its reason said only that
    await expect(turn.locator('.checknote')).toHaveText('The retry did not finish.');
    await expect(turn.locator('.checkretry')).toBeVisible();
    await expect(page.locator('#rail')).not.toContainText("couldn't answer that right now");
  }
  await page.waitForTimeout(500);
  expect(sent.filter(body=>body.retry).length).toBe(1);        // the page asks the owed retry once, never in a loop
});

// A question's first delivery recorded and its reply lost (the eleventh outside review, 2026-12-17): the page followed
// the run live, its answer very likely wrong, and retried it at once; the retry was kept beside the turn. The reply the
// page then reads is a second delivery's, refused by the store, which names the turn it keeps with its retry. The page
// ends on the retry's answer, its mark and its workbook, as a reload draws the turn: never the first answer, never the
// refusal, and the retry is asked once.
test('a question whose reply was lost ends on the retry the server kept beside it',async({page})=>{
  await mockAuth(page);
  await page.addInitScript(()=>{
    sessionStorage.setItem('pr_world_tables',JSON.stringify([{name:'orders',data:'order_id,city,amount\n1,Paris,120\n2,Lyon,60'}]));
    sessionStorage.setItem('pr_world_q','total amount');
  });
  const encode=json=>({__pr_wire__:'array/v1',json:JSON.stringify(json)});
  const book=n=>({analysis_id:'a_'+String(n).repeat(32),revision:1,slug:'total',display_name:'total',action:'create'});
  const erred={state:'erred',level:'very_likely_wrong',confidence:0.31,reason:'This answer is very likely wrong.'};
  const retried={state:'retried',level:'likely_correct',confidence:null,reason:'Retried: Gemini 4 Neon wrote this query.',
    retry:{sql:'SELECT SUM("amount") FROM "orders"',model:'gemini-4-neon'}};
  const streamed={name:'streamed_total',label:'result',op:'group_agg',columns:encode(['total']),rows:encode([[2]]),
    sql:'SELECT COUNT(city) FROM orders',is_output:true};
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-database.js',route=>route.fulfill({contentType:'text/javascript',body:`
    export function getDatabase(){return {}}
    export function ref(_db,path){return {path}}
    const call=path=>path.includes('/run1-call/');
    export function onValue(r,cb){
      const p=r.path, v=call(p)?(p.endsWith('/check')?${JSON.stringify(erred)}:p.endsWith('/analysis')?${JSON.stringify(book(4))}:null)
        :p.endsWith('/reply')?'Your total is 2.':p.endsWith('/status')?'done':null;
      const t=v!=null&&setTimeout(()=>cb({key:p.split('/').pop(),val:()=>v}),call(p)?30:p.endsWith('/status')?300:250);
      return ()=>clearTimeout(t);
    }
    export function onChildAdded(r,cb){
      const v=r.path.endsWith('/calls')?{jobId:'run1-call',question:'total amount'}:
        call(r.path)&&r.path.endsWith('/views')?${JSON.stringify(streamed)}:null;
      const t=v&&setTimeout(()=>cb({key:'0',val:()=>v}),call(r.path)?30:10);
      return ()=>clearTimeout(t);
    }
    export function off(){}
  `}));
  const sent=[]; let kept, held=null; const retryKept=new Promise(resolve=>{kept=resolve;});
  await page.route('**/api/conversation/turns?id=*',route=>held?route.fulfill({json:{
    conversation_id:new URL(route.request().url()).searchParams.get('id'),turns:[held]}}):route.fallback());   // the store's turn
  await page.route('**/chat',async route=>{
    const body=route.request().postDataJSON(); sent.push(body);
    const response=await route.fetch(), json=await response.json();
    if(body.retry){
      json.reply='180'; json.traces[0].engine.check=retried;
      await route.fulfill({response,json}); kept(json.traces[0].engine.analysis); return;
    }
    const analysis=await retryKept;                              // the first delivery's reply never came; the second's comes now
    const refusal='This request ID belongs to a different input. Start a new request.';
    json.reply=refusal;
    json.traces=[{jobId:'run2-call',question:body.message,engine:{status:'error',error:refusal}}];
    json.history=(body.history||[]).concat([{role:'user',content:body.message},{role:'assistant',content:refusal}]);
    held={key:body.turnKey,seq:1,question:body.message,status:'answered',reply:'Your total is 2.',analysis:book(4),check:erred,
      retry:{reply:'180',analysis,check:retried,calls:[{jobId:'test',question:body.message}]}};
    json.kept={outcome:'conflict',retry:null,turn:held};
    await route.fulfill({response,json});
  });
  const answered=page.waitForResponse(response=>new URL(response.url()).pathname==='/chat'&&!response.request().postDataJSON().retry);
  await page.goto('/reason');
  await answered;
  await page.waitForTimeout(300);                                // the reply has been read
  const ended=async target=>{
    const turn=target.locator('.turn-pair').last();
    const own=()=>turn.locator('.turn-answer').evaluate(e=>Array.from(e.childNodes)   // the answer, beside its mark
      .filter(n=>!(n.classList&&n.classList.contains('turn-check'))).map(n=>n.textContent).join('').trim());
    await expect.poll(own).toBe('180');
    await expect(turn.locator('.turn-check')).toHaveClass(/check-likely_correct/);
    await expect(turn.locator('.turn-check')).not.toHaveClass(/check-retrying/);
    await expect(target.locator('#rail')).not.toContainText('different input');
    await expect(target.locator('.wb.result tbody')).toContainText('180');
    expect(await target.evaluate(()=>HISTORY.at(-1))).toEqual({role:'assistant',content:'180'});
  };
  await ended(page);
  expect(sent.filter(body=>body.retry).length).toBe(1);
  await page.reload();
  await ended(page);
  expect(sent.filter(body=>body.retry).length).toBe(1);        // the reload asks nothing again
});

// The Chrome gate of 417f2d07 (2026-12-17): Chrome delivered a question's request twice. The page followed the first
// run live (its call, its sheet, its mark) and drew the second run's reply, the engine's refusal of its jobId, while the
// server kept the first run's answer. The reply names the turn the server keeps, and the page ends on it: its answer,
// its mark, the transcript the next question is asked with and its workbook (the one streamed, or the stored one when
// the stream drew another). A reply of another run that the server kept replaces the streamed run's sheets.
// A kept failure whose retry answered is that answer, as a reload draws it (the eleventh outside review, 2026-12-17: the
// page refused the failed first attempt before reading its retry and drew the delayed delivery's own error).
for(const outcome of ['refused beside the streamed run','refused beside another workbook','kept over the streamed run',
  'a kept failure its retry answered'])
test('a question delivered twice ends on the turn the server keeps: '+outcome,async({page})=>{
  await mockAuth(page);
  await page.addInitScript(()=>{
    sessionStorage.setItem('pr_world_tables',JSON.stringify([{name:'orders',data:'order_id,city,amount\n1,Paris,120\n2,Lyon,60'}]));
    sessionStorage.setItem('pr_world_q','total amount');
  });
  const encode=json=>({__pr_wire__:'array/v1',json:JSON.stringify(json)});
  const book=n=>({analysis_id:'a_'+String(n).repeat(32),revision:1,slug:'total',display_name:'total',action:'create'});
  const sure={state:'answered',level:'very_likely_correct',confidence:0.97,reason:'I read this as the total amount.'};
  const streamed={name:'streamed_total',label:'result',op:'group_agg',columns:encode(['total']),rows:encode([[180]]),
    sql:'SELECT SUM(amount) FROM orders',is_output:true};
  await page.route('https://www.gstatic.com/firebasejs/**/firebase-database.js',route=>route.fulfill({contentType:'text/javascript',body:`
    export function getDatabase(){return {}}
    export function ref(_db,path){return {path}}
    const call=path=>path.includes('/run1-call/');
    export function onValue(r,cb){
      const p=r.path, v=call(p)?(p.endsWith('/check')?${JSON.stringify(sure)}:p.endsWith('/analysis')?${JSON.stringify(book(4))}:null)
        :p.endsWith('/reply')?'Your total is 180.':p.endsWith('/status')?'done':null;
      const t=v!=null&&setTimeout(()=>cb({key:p.split('/').pop(),val:()=>v}),call(p)?30:p.endsWith('/status')?300:250);
      return ()=>clearTimeout(t);
    }
    export function onChildAdded(r,cb){
      const v=r.path.endsWith('/calls')?{jobId:'run1-call',question:'total amount'}:
        call(r.path)&&r.path.endsWith('/views')?${JSON.stringify(streamed)}:null;
      const t=v&&setTimeout(()=>cb({key:'0',val:()=>v}),call(r.path)?30:10);
      return ()=>clearTimeout(t);
    }
    export function off(){}
  `}));
  const opened=[];
  await page.route('**/api/analysis?*',route=>{ const asked=new URL(route.request().url()).searchParams;
    opened.push(asked.get('analysis_id'));
    return route.fulfill({json:{conversation_id:asked.get('conversation_id'),analysis:book(5),
      response:{analysis:book(5),sql:'SELECT 876',result:{columns:['average'],rows:[[876]]}}}}); });
  const refusal='This request ID belongs to a different input. Start a new request.';
  await page.route('**/chat',async route=>{
    const body=route.request().postDataJSON(), response=await route.fetch(), json=await response.json();
    await new Promise(resolve=>setTimeout(resolve,800));          // the stream settles the first run first
    if(outcome==='kept over the streamed run'){
      json.reply='Your total is 190.';
      json.traces=[{jobId:'run2-call',question:body.message,engine:{status:'answered',analysis:{...book(4),revision:2},
        check:{state:'answered',level:'likely_correct',confidence:0.8,reason:'I read this as the total amount.'},
        views:[{name:'second_total',label:'result',op:'group_agg',columns:['total'],rows:[[190]],sql:'SELECT 190',is_output:true}],
        answer:{columns:['total'],rows:[[190]]}}}];
      json.kept={outcome:'kept'};
    }else{
      json.reply=refusal;
      json.traces=[{jobId:'run2-call',question:body.message,engine:{status:'error',error:refusal}}];
      json.kept={outcome:'conflict',retry:null,turn:{key:body.turnKey,seq:1,question:body.message,status:'answered',
        reply:'Your total is 180.',analysis:outcome==='refused beside another workbook'?book(5):book(4),check:sure,retry:null}};
      if(outcome==='a kept failure its retry answered')
        Object.assign(json.kept.turn,{status:'failed',reply:'Network error',analysis:null,check:null,
          retry:{reply:'Your total is 876.',analysis:book(5),check:{state:'retried',level:'likely_correct'},calls:[]}});
    }
    json.history=(body.history||[]).concat([{role:'user',content:body.message},{role:'assistant',content:json.reply}]);
    await route.fulfill({response,json});
  });
  const answered=page.waitForResponse('**/chat');
  await page.goto('/reason');
  await answered;
  const turn=page.locator('.turn-pair').last();
  const sheets=()=>page.evaluate(()=>BOOK.filter(s=>s.cls==='deriv').map(s=>[s.executionKey||null,s.rows]));
  if(outcome==='kept over the streamed run'){
    await expect(turn.locator('.turn-answer')).toContainText('Your total is 190.');
    await expect(turn.locator('.turn-check')).toHaveClass(/check-likely_correct/);
    await expect.poll(sheets).toEqual([['run2-call',[[190]]]]);
  }else{
    const retried=outcome==='a kept failure its retry answered', shown=retried?'Your total is 876.':'Your total is 180.';
    await page.waitForTimeout(300);                              // the reply has been read
    await expect(turn.locator('.turn-answer')).toContainText(shown);
    await expect(turn.locator('.turn-check')).toHaveClass(retried?/check-likely_correct/:/check-very_likely_correct/);
    await expect(page.locator('#rail')).not.toContainText('different input');
    expect(await page.evaluate(()=>HISTORY.at(-1))).toEqual({role:'assistant',content:shown});
    if(outcome==='refused beside the streamed run'){
      expect(opened).toEqual([]);
      expect(await sheets()).toEqual([['run1-call',[[180]]]]);
    }else{
      await expect.poll(()=>opened).toEqual(['a_'+'5'.repeat(32)]);
      await expect.poll(sheets).toEqual([[null,[[876]]]]);
    }
  }
  await expect(page.locator('#chatsend')).toBeEnabled();
});

const chatB='c_'+'b'.repeat(32),chatC='c_'+'c'.repeat(32);
function savedChat(id) {
  const who=id===chatB?'Bravo':'Charlie';
  return {conversation_id:id,question:who,tables:[{name:'sales',data:'name,amount\n'+who+',42'}],
    state:{v:3,cid:id,turns:[{q:who,reply:'Saved '+who}],sheets:[]}};
}
async function twoChats(page) {
  await mockAuth(page);
  await page.route('**/api/conversations?*',r=>r.fulfill({json:{conversations:[
    {id:chatB,question:'Bravo'},{id:chatC,question:'Charlie'}]}}));
  await page.goto('/?use=py');
  await page.getByRole('button',{name:'Login',exact:true}).click();
  await page.getByRole('button',{name:'Conversations',exact:true}).click();
  await expect(page.locator('.convitem')).toHaveCount(2);
}
test('history rejects a response that names another conversation',async({page})=>{
  await twoChats(page);
  await page.route('**/api/conversation?id=*',r=>r.fulfill({json:savedChat(chatC)}));
  await page.locator('.convitem .cq').filter({hasText:'Bravo'}).click();
  await expect(page.locator('.converror')).toContainText('That chat did not open.');
  expect(await page.evaluate(()=>sessionStorage.getItem('pr_conversation_id'))).toBeNull();
  expect(page.url()).not.toContain(chatC);
});
test('history opens the most recent selection even when the previous fetch finishes first',async({page})=>{
  await twoChats(page);
  let unblockB,unblockC;
  const waitB=new Promise(r=>unblockB=r),waitC=new Promise(r=>unblockC=r);
  const started=[];
  await page.route('**/api/conversation?id=*',async r=>{
    const id=new URL(r.request().url()).searchParams.get('id');started.push(id);
    await (id===chatB?waitB:waitC);
    await r.fulfill({json:savedChat(id)}).catch(()=>{});
  });
  const click=name=>page.locator('.convitem .cq').filter({hasText:name}).click();
  await click('Bravo');await expect.poll(()=>started.length).toBe(1);
  await click('Charlie');await expect.poll(()=>started.length).toBe(2);
  const first=page.waitForResponse(r=>r.url().includes('conversation?id='+chatB));
  unblockB();await first;
  await expect.poll(()=>page.evaluate(id=>document.querySelector('.convitem.loading[data-cid="'+id+'"]')===null,chatB).catch(()=>false)).toBe(true);
  unblockC();
  await expect(page).toHaveURL(new RegExp('/reason/'+chatC+'[?]use=py$'),{timeout:3500});
  await expect(page.locator('.turn-answer').last()).toContainText('Saved Charlie');
  expect(await page.evaluate(()=>sessionStorage.getItem('pr_conversation_id'))).toBe(chatC);
});
test('a late missing-chat response cannot erase the newer chat',async({page})=>{
  await mockAuth(page);
  await page.goto('/');
  let finish;
  const waiting=new Promise(resolve=>finish=resolve);
  await page.route('**/api/conversation?id=*',async r=>{await waiting; await r.fulfill({status:404,json:{error:'missing'}});});
  const request=page.waitForRequest(r=>r.url().includes('conversation?id='+chatB));
  await page.goto('/reason/'+chatB);
  await request;
  await page.evaluate(id=>{history.replaceState({},'','/reason/'+id);sessionStorage.setItem('pr_conversation_id',id);
    sessionStorage.setItem('pr_conv_state',JSON.stringify({cid:id}));},chatC);
  const response=page.waitForResponse(r=>r.url().includes('conversation?id='+chatB));
  finish();await (await response).finished();
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  expect(await page.evaluate(()=>sessionStorage.getItem('pr_conversation_id'))).toBe(chatC);
  await expect(page.locator('.turn-failure')).toHaveCount(0);
});
test('a failed deep link retries its own id and restores the correct transcript without a new question',async({page})=>{
  await mockAuth(page);
  const reads=[],posts=[];
  await page.route('**/api/conversation?id=*',r=>{
    reads.push(new URL(r.request().url()).searchParams.get('id'));
    return reads.length===1?r.fulfill({status:503,json:{error:'busy'}}):r.fulfill({json:savedChat(chatB)});
  });
  page.on('request',r=>{if(r.method()==='POST'&&['/chat','/api/reason','/api/conversation/sync'].includes(new URL(r.url()).pathname))posts.push(r.url());});
  await page.goto('/reason/'+chatB);
  await page.locator('.turn-failure').getByRole('button',{name:'Try again'}).click();
  await expect(page.locator('.turn-answer').last()).toContainText('Saved Bravo');
  expect(reads).toEqual([chatB,chatB]);expect(posts).toEqual([]);
});


test('a late large sheet and a quota error both preserve the last accepted workbook',async({page})=>{
  await mockAuth(page);await page.goto('/');
  const observed=await page.evaluate(async()=>{
    const store=(name,data,fields,current=()=>true)=>SHEET_HANDOFF.put(SS.TABLES,[{name,data}],{current,fields});
    const read=async()=>[(await SHEET_HANDOFF.get(SS.TABLES))[0].name,sessionStorage.getItem('pr_world_q')];
    const big='x'.repeat(6*1024*1024);
    await store('A','id\nA',{pr_world_q:'first'});
    let active=true;
    const pending=store('B',big,{pr_world_q:'obsolete'},()=>active);
    active=false;
    const skipped=await pending, prior=await read();
    await store('C',big,{pr_world_q:'current'});
    const large=await read();let failed=false;
    try{await store('D','id\nD',{pr_world_q:big});}catch(error){failed=error.name==='QuotaExceededError';}
    const recovered=await read();
    await store('E','id\nE',{pr_world_q:'last'});
    return {skipped,prior,large,failed,recovered,done:await read()};
  });
  expect(observed).toEqual({skipped:false,prior:['A','first'],large:['C','current'],failed:true,recovered:['C','current'],done:['E','last']});
});
test('a link rejects a mismatched saved transcript without asking the question again',async({page})=>{
  await mockAuth(page);
  const posts=[];
  await page.route('**/api/conversation?id=*',r=>r.fulfill({json:{...savedChat(chatB),state:savedChat(chatC).state}}));
  page.on('request',r=>{if(r.method()==='POST'&&['/chat','/api/reason','/api/conversation/sync'].includes(new URL(r.url()).pathname))posts.push(r.url());});
  await page.goto('/reason/'+chatB);
  await expect(page.locator('.turn-failure')).toContainText('could not be loaded');
  expect(await page.evaluate(()=>sessionStorage.getItem('pr_conversation_id'))).toBeNull();
  expect(posts).toEqual([]);
});
// A stored conversation with no saved view is a read: it opens its latest workbook, and no reload asks its question
// again. It asked the question again on every reload (the seventh outside review, 2026-12-16). One never answered
// keeps its question in the box, unsent.
async function viewless(page,analyses){
  await mockAuth(page);
  const aid='a_'+'1'.repeat(32), posts=[];
  const descriptor={analysis_id:aid,revision:1,slug:'total',stale:false};
  await page.route('**/api/conversation?id=*',r=>r.fulfill({json:{...savedChat(chatB),state:null}}));
  await page.route('**/api/analyses?*',r=>r.fulfill({json:{analyses:analyses(descriptor)}}));
  await page.route('**/api/analysis?*',r=>r.fulfill({json:{conversation_id:chatB,analysis:descriptor,question:'Bravo',
    response:{analysis:descriptor,sql:'SELECT 42',result:{columns:['Total'],rows:[[42]]}},
    turn:{question:'Bravo',reply:'42 saved'}}}));
  page.on('request',r=>{if(r.method()==='POST'&&['/chat','/api/reason','/api/conversation/sync','/api/conversation/state']
    .includes(new URL(r.url()).pathname))posts.push(new URL(r.url()).pathname);});
  return posts;
}
test('a stored conversation with no saved view opens its latest workbook and no reload asks its question',async({page})=>{
  const posts=await viewless(page,descriptor=>[descriptor]);
  for(const open of [()=>page.goto('/reason/'+chatB),()=>page.reload(),()=>page.reload()]){
    await open();
    await expect(page.locator('.turn-answer').last()).toContainText('42 saved');
    await expect(page.locator('.turn-failure')).toHaveCount(0);
  }
  expect(posts).toEqual([]);
});
test('a stored conversation never answered keeps its question in the box, unsent',async({page})=>{
  const posts=await viewless(page,()=>[]);
  for(const open of [()=>page.goto('/reason/'+chatB),()=>page.reload()]){
    await open();
    await expect(page.locator('.turn-failure')).toContainText('Your question was not run again');
    await expect(page.locator('#chatq')).toHaveValue('Bravo');
  }
  expect(posts).toEqual([]);
});

for(const route of ['drawer','link'])test('durable history via '+route+' shows the two turns immediately and on reload',async({page})=>{
  const initial=savedChat(chatB), a='a'.repeat(32), b='b'.repeat(32);
  initial.state.turns[0].key=a;
  const kept=[{key:a,seq:1,question:'Bravo',status:'chat',reply:'Saved Bravo'},
              {key:b,seq:2,question:'What changed?',status:'chat',reply:'The second message.'}];
  const posts=[];
  await page.route('**/api/conversation?id=*',r=>r.fulfill({json:{...initial,turns:kept}}));
  await page.route('**/api/conversation/turns?id=*',r=>r.fulfill({json:{conversation_id:chatB,turns:kept}}));
  page.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname==='/chat')posts.push('chat');});
  if(route==='drawer'){
    await twoChats(page);
    await page.locator('.convitem .cq').filter({hasText:'Bravo'}).click();
  }else{
    await mockAuth(page);await page.goto('/reason/'+chatB);
  }
  await expect(page).toHaveURL(new RegExp('\\/reason\\/'+chatB));
  for (let i=0;i<2;i++){
    if(i)await page.reload();
    await expect(page.locator('.turn.user')).toHaveCount(2);
    await expect(page.locator('.turn-answer').last()).toContainText('The second message.');
    expect(posts).toEqual([]);
  }
});

for(const mode of ['answer revised','same text retry','local failure','failed retry'])test('durable history resolves '+mode+' by identity',async({page})=>{
  await mockAuth(page);
  const a='a_'+'a'.repeat(32), k='a'.repeat(32);
  const rev=(revision)=>({analysis_id:a,revision,slug:'total',stale:false});
  const old=rev(1), current=rev(2), same=mode==='same text retry';
  const base={state:'decided',level:'likely_wrong',reason:'check this'};
  const local={key:k,q:'Bravo',reply:'The total is 42.',analysis:old,check:base};
  const held={key:k,question:'Bravo',reply:local.reply,status:'answered',seq:1,analysis:old,check:base};
  if(mode==='local failure'){local.reply='Network error';local.failed=true;local.analysis=null;local.check=null;}
  if(mode==='answer revised'){held.reply='The total is 43.';held.analysis=current;}
  if(same)held.retry={reply:held.reply,analysis:current,check:{state:'retried',level:'likely_correct',reason:'retried'}};
  if(mode==='failed retry')held.retry={reply:'failed',analysis:null,check:{state:'erred',reason:'query failed'}};
  const data=savedChat(chatB);
  data.turns=[held]; data.state.turns=[local];
  data.state.history=[{role:'user',content:'Bravo'},{role:'assistant',content:local.reply}];
  data.state.viewedAnalysis=local.analysis;
  await page.route('**/api/conversation?id=*',r=>r.fulfill({json:data}));
  await page.route('**/api/conversation/turns?id=*',r=>r.fulfill({json:{conversation_id:chatB,turns:[held]}}));
  await page.route('**/api/analysis?*',r=>{
    const d=rev(Number(new URL(r.request().url()).searchParams.get('revision')));
    return r.fulfill({json:{conversation_id:chatB,analysis:d,question:'Bravo',
      response:{analysis:d,sql:'SELECT 42',result:{columns:['Total'],rows:[[mode==='answer revised'?43:42]]}},
      turn:{question:'Bravo',reply:held.reply}}});
  });
  const posts=[];
  page.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname==='/chat')posts.push('chat');});
  await page.goto('/reason/'+chatB);
  await expect(page.locator('.turn.user')).toHaveCount(1);
  await expect(page.locator('.turn-answer').last()).toContainText(held.reply);
  if(mode==='answer revised'||same){
    await expect.poll(()=>page.evaluate(()=>TURN_ANALYSIS&&TURN_ANALYSIS.revision)).toBe(2);
    await expect(page.locator('.wb.result tbody')).toContainText(mode==='answer revised'?'43':'42');
  }
  if(same)expect(await page.evaluate(()=>CHECK.state)).toBe('retried');
  if(mode==='failed retry')expect(await page.evaluate(()=>CHECK.note)).toBe('query failed');
  expect(await page.evaluate(()=>HISTORY.at(-1)?.content)).toBe(held.reply);
  await page.reload();
  await expect(page.locator('.turn.user')).toHaveCount(1);
  await expect(page.locator('.turn-answer').last()).toContainText(held.reply);
  expect(posts).toEqual([]);
});

// The outside review of 89e23b0c (2026-12-16) reopened four chats wrong. Each opens, and reopens, as the server's chat:
// two turns asked in the same words, the turns and the transcript the assistant reads in the order they settled, a
// failed turn its retry answered, and the workbook a turn opened that its snapshot did not name.
for(const mode of ['same words twice','settled in another order','failed turn its retry answered','workbook not saved'])
test('durable history keeps '+mode,async({page})=>{
  await mockAuth(page);
  const k='a'.repeat(32), z='b'.repeat(32);
  const book=(id,revision)=>({analysis_id:'a_'+id,revision,slug:'total',stale:false});
  const bravo={key:k,q:'Bravo',reply:'Saved Bravo'}, paris={key:z,q:'Paris',reply:'Saved Paris'};
  const held=(t,seq,extra)=>({key:t.key,seq,question:t.q,status:'answered',reply:t.reply,analysis:t.analysis||null,
    check:null,...extra});
  const data=savedChat(chatB);
  let shown, transcript, last, revision=null;
  if(mode==='same words twice'){
    bravo.analysis=book(k,1);
    data.state.turns=[bravo]; data.turns=[held({...bravo,key:z,analysis:book(z,1)},1)];
    shown=['Saved Bravo','Saved Bravo']; transcript=['Bravo','Saved Bravo','Bravo','Saved Bravo']; last=z;
  }else if(mode==='settled in another order'){
    data.state.turns=[bravo,paris]; data.turns=[held(paris,1,{status:'chat'}),held(bravo,2,{status:'chat'})];
    shown=['Saved Paris','Saved Bravo']; transcript=['Paris','Saved Paris','Bravo','Saved Bravo']; last=k;
  }else if(mode==='failed turn its retry answered'){
    data.state.turns=[];
    data.turns=[held(bravo,1,{status:'failed',reply:'Network error',retry:{reply:'Saved Bravo',analysis:book(k,2),
      check:{state:'retried',level:'likely_correct',reason:'retried'},calls:[]}}),held(paris,2,{status:'chat'})];
    shown=['Saved Bravo','Saved Paris']; transcript=['Bravo','Saved Bravo','Paris','Saved Paris']; last=z;
  }else{
    data.state.turns=[bravo]; data.turns=[held(bravo,1,{analysis:book(k,1)})];
    shown=['Saved Bravo']; transcript=['Bravo','Saved Bravo']; last=k; revision=1;
  }
  data.state.history=data.state.turns.flatMap(t=>[{role:'user',content:t.q},{role:'assistant',content:t.reply}]);
  await page.route('**/api/conversation?id=*',r=>r.fulfill({json:data}));
  await page.route('**/api/conversation/turns?id=*',r=>r.fulfill({json:{conversation_id:chatB,turns:data.turns}}));
  await page.route('**/api/analysis?*',r=>{
    const params=new URL(r.request().url()).searchParams;
    const d=book(String(params.get('analysis_id')).slice(2),Number(params.get('revision')));
    return r.fulfill({json:{conversation_id:chatB,analysis:d,question:'Bravo',
      response:{analysis:d,sql:'SELECT 42',result:{columns:['Total'],rows:[[42]]}},turn:{question:'Bravo',reply:'Saved Bravo'}}});
  });
  const posts=[];
  page.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname==='/chat')posts.push('chat');});
  await page.goto('/reason/'+chatB);
  for(let i=0;i<2;i++){
    if(i)await page.reload();
    await expect(page.locator('.turn.user')).toHaveCount(shown.length);
    const now=await page.evaluate(()=>({replies:[...CHAT.map(t=>t.reply),CONV],failed:CHAT.map(t=>!!t.failed),
      transcript:HISTORY.map(t=>t.content),key:TURN_KEY,revision:TURN_ANALYSIS?TURN_ANALYSIS.revision:null}));
    expect(now.replies).toEqual(shown);
    expect(now.failed).toEqual(shown.slice(1).map(()=>false));
    expect(now.transcript).toEqual(transcript);
    expect(now.key).toBe(last);
    if(revision)expect(now.revision).toBe(revision);
    expect(posts).toEqual([]);
  }
});

test('durable history restores 122 replies twice from the server with no snapshot or repeat question',async({page})=>{
  await mockAuth(page);
  const turns=Array.from({length:122},(_,i)=>({key:(i+1).toString(16).padStart(32,'0'),
    seq:i+1,question:'Question '+(i+1),status:'chat',reply:'Answer '+(i+1)+' '+'x'.repeat(580)}));
  const posts=[];
  await page.route('**/api/conversation?id=*',r=>r.fulfill({json:{...savedChat(chatB),state:null,turns}}));
  await page.route('**/api/conversation/turns?id=*',r=>r.fulfill({json:{conversation_id:chatB,turns}}));
  page.on('request',r=>{if(r.method()==='POST'&&new URL(r.url()).pathname==='/chat')posts.push('chat');});
  for(let i=0;i<2;i++){
    if(i)await page.evaluate(()=>sessionStorage.clear());
    await page.goto('/reason/'+chatB);
    await expect(page.locator('.turn.user')).toHaveCount(122);
    await expect(page.locator('.turn-answer').last()).toContainText('Answer 122');
    const history=await page.evaluate(()=>HISTORY.map(h=>h.content));
    expect(history).toEqual(turns.flatMap(t=>[t.question,t.reply]));
    expect(posts).toEqual([]);
  }
});
