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
   close(){this.open=false;this.closeEvent?.();}, replaceChildren(){}});
  return elements.get(id);
 };
 const context = vm.createContext({document:{getElementById:get,querySelectorAll:()=>[]},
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
 p.run("waiting[1]({tasks:['new']})");await second;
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
