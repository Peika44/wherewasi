// Run with: node --test tests/test_remote_ui.js
const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
function panel(){
 const elements = new Map();
 const get = id => {
  if(!elements.has(id)) elements.set(id, {value:'',hidden:false,open:false,textContent:'',
   addEventListener(name,fn){this[name+'Event']=fn;}, showModal(){this.open=true;},
   close(){this.open=false;this.closeEvent?.();}, append(){}, replaceChildren(...items){this.children=items;this.value=items[0]?.value||'';}});
  return elements.get(id);
 };
 const context = vm.createContext({document:{addEventListener(){},getElementById:get,querySelectorAll:()=>[],createElement:()=>get(Symbol())},
  localStorage:{getItem:()=>'',removeItem(){}},setInterval(){},console,crypto:require('node:crypto').webcrypto,confirm:()=>false});
 vm.runInContext(fs.readFileSync('wherewasi/web/app.js','utf8'),context);
 vm.runInContext(`data={tasks:['a','b'].map(id=>({id,state:'failed',session:'s',agent:'codex',title:id,updated:0})),watched:[],commands:[]};`,context);
 return {get,run:code=>vm.runInContext(code,context)};
}
test('failed session remains writable; drafts stay with their block across closing and polling',()=>{
 const p=panel();
 p.run("openDetail('a',false)");
 assert.equal(p.get('sendForm').hidden,false);
 p.get('followup').value='draft a';p.get('followup').oninput();
 p.run("$('detail').close(); openDetail('b',false)");
 assert.equal(p.get('followup').value,'');
 p.get('followup').value='draft b';p.get('followup').oninput();
 p.run("updateDetail();openDetail('a',false)");
 assert.equal(p.get('followup').value,'draft a');
 p.run("data.tasks[0].state='uncertain';updateDetail()");
 assert.equal(p.get('sendForm').hidden,true);
});
test('a send completing after switching blocks does not erase the other draft',async()=>{
 const p=panel();
 p.run("openDetail('a',false)");
 p.get('followup').value='send a';p.get('followup').oninput();
 p.run('let finishSend; send=()=>new Promise(resolve=>{finishSend=resolve;})');
 const pending=p.get('sendForm').onsubmit({preventDefault(){}});
 p.run("openDetail('b',false)");
 p.get('followup').value='draft b';p.get('followup').oninput();
 p.run('finishSend({task:"a"})');await pending;
 assert.equal(p.get('followup').value,'draft b');
 p.run("openDetail('a',false)");assert.equal(p.get('followup').value,'');
});

test('runtime distinguishes a live process, silence, stale heartbeat and disconnection',()=>{
 const p=panel();
 p.run('connected=true;lastOK=Date.now();data.time=1000;');
 assert.match(p.run("runtimeText({state:'running',started:900,heartbeat:999,event_at:950})"),/进程运行中.*50 秒没有新进展/);
 assert.match(p.run("runtimeText({state:'running',started:900,heartbeat:980})"),/超过 15 秒未收到心跳/);
 p.run('connected=false');
 assert.match(p.run("runtimeText({state:'running',started:900,heartbeat:999})"),/连接中断/);
 assert.equal(p.run("runtimeText({state:'idle'})"),'');
});

test('locking discards answers that arrive later, and older snapshots never replace newer ones',async()=>{
 const p=panel();
 p.run("render=()=>{};token='k';waiting=[];api=()=>new Promise(r=>waiting.push(r));");
 const first=p.run('refresh()'), second=p.run('refresh()');
 p.run("settle=()=>{};waiting[1]({tasks:['new']})");await second;
 p.run("waiting[0]({tasks:['old']})");await first;
 assert.equal(p.run('data.tasks[0]'),'new');
 const late=p.run('refresh()');p.run("lock();waiting[2]({tasks:['secret']})");await late;
 assert.equal(p.run('data'),null);
 p.run("token='k';connected=true;lastOK=Date.now()");
 const sent=p.run("send({kind:'create'})");p.run("lock();waiting[3]({task:'a'})");
 assert.equal(await sent,undefined);
});
test('a stop during another request, or while disconnected, says so instead of vanishing',async()=>{
 const p=panel();
 p.run('connected=true;lastOK=Date.now();busy=true');
 await p.run("send({kind:'stop'})");assert.match(p.get('error').textContent,/稍后再点/);
 p.run('busy=false;connected=false');
 await p.run("send({kind:'stop'})");assert.match(p.get('error').textContent,/连接已中断/);
});

test('an unlock answered after locking does not reopen the workspace or keep the key',async()=>{
 const p=panel();
 p.run("render=()=>{};kept=[];localStorage.setItem=(k,v)=>kept.push(v);waiting=[];api=()=>new Promise((r,j)=>waiting.push([r,j]));");
 const a=p.run("unlock('k')"), b=p.run("unlock('k')"), c=p.run("unlock('k')");
 p.run("lock();waiting[0][0]({tasks:['secret']});waiting[1][0]({tasks:['secret']});waiting[2][1](new Error('late'))");
 await Promise.all([a,b,c]);
 assert.equal(p.run("JSON.stringify([kept,token,data])"),'[[],"",null]');
 assert.equal(p.get('workspace').hidden,true);
});
test('a request with an unknown result keeps its number while other tasks are used',async()=>{
 const p=panel();
 p.run("connected=true;lastOK=Date.now();refresh=async()=>{};sent=[];lose=true;api=async(path,body)=>{sent.push(body);if(lose)throw new Error('lost');return {task:body.task};}");
 await p.run("send({kind:'send',task:'a',version:1,prompt:'x'})");
 await p.run("lose=false;send({kind:'send',task:'b',version:1,prompt:'y'})");
 await p.run("send({kind:'send',task:'a',version:3,prompt:'x'})");
 await p.run("send({kind:'send',task:'a',version:5,prompt:'x'})");
 const ids=p.run('sent.map(b=>b.requestId)');
 assert.equal(ids[2],ids[0]);assert.notEqual(ids[1],ids[0]);assert.notEqual(ids[3],ids[0]);
});

test('a request seen on the server gives up its number and draft, so the same words can be sent again',async()=>{
 const p=panel();
 p.run("render=()=>{};token='k';connected=true;lastOK=Date.now();sent=[];lose=true;api=async(path,body)=>{if(!body)return {tasks:data.tasks,watched:[],commands:sent.map(b=>({id:b.requestId,task:b.task}))};sent.push(body);if(lose)throw new Error('lost');return {task:body.task};}");
 p.run("openDetail('a',false)");p.get('followup').value='继续';p.get('followup').oninput();
 await p.run("send({kind:'send',task:'a',version:1,prompt:'继续'})");
 assert.equal(p.get('followup').value,'继续');
 await p.run('refresh()');
 assert.equal(p.get('followup').value,'');assert.equal(p.run("drafts.has('false:a')"),false);
 await p.run("lose=false;send({kind:'send',task:'a',version:9,prompt:'继续'})");
 const ids=p.run('sent.map(b=>b.requestId)');assert.equal(ids.length,2);assert.notEqual(ids[0],ids[1]);
});

test('a lost answer never advises resending what the server already has',async()=>{
 const setup="render=()=>{};token='k';connected=true;lastOK=Date.now();seen=[];fail=null;api=(path,body)=>{if(!body)return Promise.resolve({tasks:data.tasks,watched:[],commands:seen.map(id=>({id}))});last=body;return new Promise((r,j)=>{fail=()=>j(new Error('lost'));});};";
 for(const seenFirst of [true,false]){
  const p=panel();p.run(setup);
  const sent=p.run("send({kind:'send',task:'a',version:1,prompt:'x'})");
  if(!seenFirst){p.run('fail()');await sent;assert.match(p.get('error').textContent,/结果未知/);}
  p.run('seen=[last.requestId]');await p.run('refresh()');
  if(seenFirst){p.run('fail()');await sent;}
  assert.match(p.get('error').textContent,/已经收到/);assert.doesNotMatch(p.get('error').textContent,/重试/);
 }
});
test('a create that arrived clears only its own draft',async()=>{
 const p=panel();
 p.run("retries.set('c',{kind:'create',project:'A',agent:'codex',prompt:'x',requestId:'r'});data.commands=[{id:'r'}]");
 p.get('prompt').value='x';p.get('project').value='B';p.get('agent').value='codex';
 p.run('settle()');assert.equal(p.get('prompt').value,'x');
 p.run("retries.set('c',{kind:'create',project:'B',agent:'codex',prompt:'x',requestId:'r'});settle()");
 assert.equal(p.get('prompt').value,'');
});

test('one request arriving says nothing about another whose result is unknown',async()=>{
 const p=panel();
 p.run("connected=true;lastOK=Date.now();sent=[];api=async(path,body)=>{sent.push(body);throw new Error('lost');}");
 await p.run("send({kind:'send',task:'a',version:1,prompt:'x'})");
 await p.run("send({kind:'send',task:'b',version:1,prompt:'y'})");
 p.run('data.commands=[{id:sent[0].requestId}];settle()');
 assert.match(p.get('error').textContent,/结果未知/);
 p.run('data.commands=[{id:sent[1].requestId}];settle()');
 assert.match(p.get('error').textContent,/已经收到/);
});
test('a created task leaves a draft written meanwhile for another project alone',async()=>{
 for(const switched of [true,false]){
  const p=panel();
  p.run("opened=null;openDetail=id=>{opened=id;};let finish;send=()=>new Promise(r=>{finish=r;})");
  p.get('create').open=true;p.get('project').value='A';p.get('agent').value='codex';p.get('prompt').value='x';
  const pending=p.get('createForm').onsubmit({preventDefault(){}});
  if(switched){p.get('project').value='B';p.get('prompt').value='检查首页';}
  p.run("finish({task:'a'})");await pending;
  assert.equal(p.get('prompt').value,switched?'检查首页':'');assert.equal(p.get('create').open,switched);
 }
});

test('create draft keeps project and agent across reopen, never silently switches a missing project',()=>{
 const p=panel();
 p.run("data.projects=[{id:'a',name:'Alpha'},{id:'b',name:'Beta'}]");
 p.get('new').onclick();
 p.get('project').value='b';p.get('agent').value='codex';p.get('prompt').value='for Beta';
 p.get('create').close();p.get('new').onclick();
 assert.deepEqual(['project','agent','prompt'].map(id=>p.get(id).value),['b','codex','for Beta']);
 p.run('data.projects.pop();fillProjects();fillProjects()');
 assert.equal(p.get('project').value,'');
 assert.equal(p.get('start').disabled,true);
 p.run("data.tasks[0].project='a';fillProjects('a')");
 assert.equal(p.get('start').disabled,true);
 assert.equal(p.get('existing').hidden,false);
 p.get('existing').onclick();
 assert.equal(p.run('selected.id'),'a');
 assert.equal(p.get('prompt').value,'for Beta');
});

test('successful create followed by a failed snapshot clears old detail until its own task arrives',async()=>{
 const p=panel();
 p.run("openDetail('a',false);$('detail').close();token='k';connected=true;lastOK=Date.now();render=()=>{};api=async path=>{if(path==='/api/command')return {task:'new'};throw Error('offline')}");
 p.get('create').open=true;p.get('prompt').value='new task';
 await p.get('createForm').onsubmit({preventDefault(){}});
 assert.equal(p.run('selected.id'),'new');
 assert.match(p.get('detailTitle').textContent,/同步/);
 for(const id of ['stop','sendForm','replySection','pin'])assert.equal(p.get(id).hidden,true);
 p.run("data.tasks.push({...data.tasks[0],id:'new',title:'new task'});updateDetail()");
 assert.equal(p.get('detailTitle').textContent,'new task');
 assert.equal(p.get('sendForm').hidden,false);
});

test('unread is per task version and unchanged replies keep their DOM across polls',()=>{
 const p=panel();
 p.run("const t=data.tasks[0];Object.assign(t,{state:'idle',version:1,reply:'**ready**'});");
 assert.equal(p.run('group(t)'),'unread');
 p.run("openDetail('a',false)");
 assert.equal(p.run('group(t)'),'read');
 const rows=p.get('reply').children;
 p.run('updateDetail()');
 assert.equal(p.get('reply').children,rows);
 p.run("$('detail').close();t.version++");
 assert.equal(p.run('group(t)'),'unread');
 p.run("t.state='stopped';renderList()");
 assert.equal(p.get('archive').hidden,false);
 assert.equal(p.get('stopped').children.length,0);
});

test('notifications only report a transition from active to finished while the page is hidden',()=>{
 const p=panel();
 p.run(`navigator={userAgent:'desktop'}; alerts=[]; Notification=class{constructor(title){alerts.push(title)}};
   document.hidden=true;notify=true;notifications();data.tasks[0].state='running';notifications();
   data.tasks[0].state='needs_you';notifications();notifications();`);
 assert.equal(p.run('alerts.length'),1);
 assert.match(p.run('alerts[0]'),/需要你处理/);
 p.run('lock()');
 assert.equal(p.run('notify'),false);
});

test('a late network failure and subsequent receipt only appear on the original task',async()=>{
 const p=panel();
 p.run("connected=true;lastOK=Date.now();openDetail('a',false);api=(path,body)=>new Promise((resolve,reject)=>{sent=body;lose=()=>reject(Error('断网'));})");
 const pending=p.run("send({kind:'send',task:'a',version:1,prompt:'hello'})");
 p.run("openDetail('b',false);lose()");
 await pending;
 assert.equal(p.get('error').hidden,true);
 p.run("openDetail('a',false)");
 assert.match(p.get('error').textContent,/结果未知/);
 p.run("openDetail('b',false);data.commands=[{id:sent.requestId}];settle()");
 assert.equal(p.get('error').hidden,true);
 p.run("openDetail('a',false)");
 assert.match(p.get('error').textContent,/已经收到/);
});

test('locking and unlocking with the same key invalidates old responses',async()=>{
 const p=panel();
 p.run("token='k';connected=true;lastOK=Date.now();waiting=[];api=()=>new Promise(r=>waiting.push(r))");
 const pending=p.run('refresh()'), send=p.run("send({kind:'create'})");
 p.run("lock();token='k';waiting[0]({tasks:[],commands:[]});waiting[1]({task:'a'})");
 await pending;
 assert.equal(await send,undefined);
 assert.equal(p.run('data'),null);
});
