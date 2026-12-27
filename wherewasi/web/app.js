'use strict';
const $ = id => document.getElementById(id);
let token = '', data = null, selected = null, filter = 'all', busy = false, lastOK = 0, connected = false, asked = 0, shown = 0;
// Keep a request's ID across uncertain network failures; never silently replay.
const retries = new Map();
let locks = 0;
const drafts = new Map();
const draftKey = () => selected && `${selected.watched}:${selected.id}`;
function saveDraft(){if(selected)drafts.set(draftKey(),$('followup').value);}
const labels = {queued:'等待启动',running:'进行中',stopping:'正在停止',stopped:'已停止',idle:'有新回复',needs_you:'需要你处理',failed:'执行异常',uncertain:'需要本机检查',working:'进行中',ended:'会话结束'};
const deliveryLabels = {queued:'已保存，等待执行',running:'正在执行',completed:'本轮已返回',failed:'执行失败，请查看错误',uncertain:'发送结果不确定，未自动重试',cancelled:'已取消',accepted:'已接收停止请求'};
// Keep asynchronous receipts with the dialog that issued the request.
const messages=new Map();
function viewKey(){
 return draftKey()||($('create').open?'create':'home');
}
function showMessage(){
 const message=messages.get(viewKey())?.text||'';
 const success=message===ARRIVED;
 $('error').className=success?'success':'';
 $('error').textContent=message;
 $('error').hidden=!message;
 for(const el of document.querySelectorAll('.requestError')){
  el.className=success?'requestError success':'requestError failure';
  el.textContent=message;
  el.hidden=!message;
 }
}
function error(text,view=viewKey(),request=null){
 if(text)messages.set(view,{text,request});
 else messages.delete(view);
 if(view===viewKey())showMessage();
}
async function api(path, body){
 const response = await fetch(path,{method:body?'POST':'GET',headers:{Authorization:`Bearer ${token}`,...(body?{'Content-Type':'application/json'}:{})},...(body?{body:JSON.stringify(body)}:{}),signal:AbortSignal.timeout(12000)});
 const result=await response.json();
 if(!response.ok){const e=new Error(result.error||'请求失败');e.status=response.status;throw e;}
 return result;
}
function ago(ts){const seconds=Math.max(0,Math.floor(Date.now()/1000-ts));return seconds<60?`${seconds} 秒前` : seconds<3600?`${Math.floor(seconds/60)} 分钟前`:seconds<172800?`${Math.floor(seconds/3600)} 小时前`:`${Math.floor(seconds/86400)} 天前`;}
function node(tag,text,cls){const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(cls)el.className=cls;return el;}
function runtimeText(task){
 if(!['queued','running','stopping'].includes(task.state))return '';
 if(!connected||Date.now()-lastOK>15000)return '连接中断，当前运行状态待确认';
 if(task.state==='queued')return '已排队，等待启动 Agent';
 const now=(data.time||Date.now()/1000)+(Date.now()-lastOK)/1000;
 const elapsed=task.started?Math.max(0,Math.floor(now-task.started)):null;
 const duration=elapsed===null?'':` · 已运行 ${Math.floor(elapsed/60)} 分 ${elapsed%60} 秒`;
 if(!task.heartbeat)return '本轮尚无心跳记录，等待状态更新'+duration;
 if(now-task.heartbeat>15)return '运行状态待确认：超过 15 秒未收到心跳'+duration;
 const quiet=Math.max(0,Math.floor(now-(task.event_at||task.started||now)));
 return (task.state==='stopping'?'正在停止':'进程运行中')+duration+` · 心跳 ${Math.max(0,Math.floor(now-task.heartbeat))} 秒前`+(quiet>=30?` · ${quiet} 秒没有新进展，等待 Agent 返回`:'');
}
const activeStates = new Set(['queued','running','stopping']);
const running = t => activeStates.has(t.state);
const projectName = t => t.projectName || t.project;
const agentName = t => ({claude:'Claude',codex:'Codex'}[t.agent] || t.agent);
const groups = {attention:'待处理', running:'进行中', unread:'新回复', read:'已读', stopped:'已结束'};
const prefsKey = 'wwi-panel-v1';
function preferences(){
 try { return new Map(JSON.parse(localStorage.getItem(prefsKey) || '[]')); }
 catch { return new Map(); }
}
const prefs = preferences();
function changePref(t,change){
 prefs.set(t.id,{...prefs.get(t.id),...change});
 try { localStorage.setItem(prefsKey,JSON.stringify([...prefs])); } catch {}
}
function group(t){
 if(running(t))return 'running';
 if(t.state==='stopped')return 'stopped';
 if(t.state==='idle')return prefs.get(t.id)?.seen===t.version?'read':'unread';
 return 'attention';
}
const pinned = t => !!prefs.get(t.id)?.pin;
const stateLabel = t => group(t)==='read'?'已读':labels[t.state]||t.state;
function compactRuntime(t){
 const full=runtimeText(t);
 if(!full.startsWith('进程运行中')&&!full.startsWith('正在停止'))return full;
 return full.split(' · ').filter(part=>!part.startsWith('心跳')).slice(1).join(' · ');
}
function card(t,watched=false){
 const state=watched?t.status:t.state;
 const el=node('button',undefined,'card '+state);
 el.type='button';
 const top=node('span',undefined,'topline');
 top.append(node('span',(!watched&&pinned(t)?'★ ':'')+projectName(t),'project'),node('span',agentName(t),'tag'));
 const preview=watched?t.action||t.progress||t.reply:t.error||t.action||(running(t)?t.progress:t.recap||t.reply||t.progress);
 el.append(top,node('span',t.title,'title'));
 if(preview&&preview!==t.title){
  const plain=preview.replace(/^#{1,6} |^```.*$|\*\*|`/gm,'');
  el.append(node('span',plain,'preview'));
 }
 const foot=node('span',undefined,'foot');
 foot.append(node('span',watched?labels[state]||state:stateLabel(t),'badge'),
   node('span',watched?t.time:compactRuntime(t)||ago(t.updated)));
 el.append(foot);
 el.onclick=()=>openDetail(t.id,watched);
 return el;
}
function setText(id,value){
 const el=$(id);
 if(el.textContent!==value)el.textContent=value;
}
function options(id,items,value){
 const signature=JSON.stringify(items);
 if($(id).optionsKey===signature){
  if($(id).value!==value)$(id).value=value;
  return;
 }
 $(id).optionsKey=signature;
 $(id).replaceChildren(...items.map(([key,name])=>{
  const option=node('option',name);
  option.value=key;
  return option;
 }));
 $(id).value=value;
}
function renderList(){
 const query=$('search').value.trim().toLowerCase();
 const scope=$('scope').value;
 const matches=t=>(!scope||projectName(t)===scope)&&
   [projectName(t),t.agent,t.title,t.reply,t.action,t.progress,t.error,t.recap].join(' ').toLowerCase().includes(query);
 const tasks=data.tasks.filter(matches);
 const buckets=Object.fromEntries(Object.keys(groups).map(k=>[k,[]]));
 for(const t of tasks)buckets[group(t)].push(t);
 for(const b of document.querySelectorAll('[data-filter]')){
  const key=b.dataset.filter;
  const text=key==='all'?'全部':groups[key]+' '+buckets[key].length;
  if(b.textContent!==text)b.textContent=text;
  b.setAttribute('aria-pressed',String(filter===key));
 }
 const sections=[];
 for(const [key,items] of Object.entries(buckets)){
  if(key==='stopped'||!items.length||(filter!=='all'&&filter!==key))continue;
  const grid=node('div',undefined,'grid');
  items.sort((a,b)=>Number(pinned(b))-Number(pinned(a)));
  grid.append(...items.map(t=>card(t)));
  sections.push(node('h2',groups[key],'section-title '+key),grid);
 }
 const all=filter==='all';
 const stopped=buckets.stopped;
 $('archive').hidden=!all||!stopped.length;
 setText('archiveLabel','已结束的任务 · '+stopped.length);
 $('stopped').replaceChildren(...(all&&$('archive').open?stopped.map(t=>card(t)):[]));
 const watched=all?data.watched.filter(matches):[];
 $('monitor').hidden=!watched.length;
 $('watched').replaceChildren(...watched.map(t=>card(t,true)));
 if(!sections.length&&!watched.length&&$('archive').hidden)
  sections.push(node('p',query||scope?'没有符合条件的任务或会话。':all?'新建任务后，可以在这里跟进进展。':'这个分组暂时没有任务。','empty'));
 $('cards').replaceChildren(...sections);
}
$('search').oninput=$('scope').onchange=$('archive').ontoggle=()=>{if(data)renderList();};
let previousStates=new Map(),notify=false;
function notifications(){
 if(!('Notification' in globalThis)||/iPhone|iPad|Android/.test(navigator.userAgent))return;
 $('notify').hidden=false;
 setText('notify',notify?'关闭本页通知':'开启本页运行期间的通知');
 for(const t of data.tasks){
  if(!notify||!document.hidden||!activeStates.has(previousStates.get(t.id))||running(t)||t.state==='stopped')continue;
  try { new Notification('Wherewasi · '+stateLabel(t),{tag:t.id}); } catch {}
 }
 previousStates=new Map(data.tasks.map(t=>[t.id,t.state]));
}
$('notify').onclick=async()=>{
 if(notify)notify=false;
 else {
  try {notify=(await Notification.requestPermission())==='granted'&&!!token;}catch{}
  if(!notify){error('请检查浏览器通知权限');return;}
 }
 if(data)notifications();
};
function render(){
 if($('create').open){showLimit();fillProjects();}
 $('limits').replaceChildren(...[['Claude','claude'],['Codex','codex']].map(([name,agent])=>node('span',name+' · '+limitText(agent))));
 const names=[...new Set([...data.tasks,...data.watched].map(projectName))].sort();
 const scope=$('scope').value;
 if(scope&&!names.includes(scope))names.push(scope);
 options('scope',[['','全部项目'],...names.map(n=>[n,n])],scope);
 notifications();
 if(selected&&$('detail').open)updateDetail();
 renderList();
}
// The server lists a request whose answer we lost: it arrived, so its number and its draft are done with.
const UNKNOWN='；结果未知，重试同一内容将使用原发送编号', ARRIVED='刚才的发送服务器已经收到，不需要重发';
const createDraft=r=>$('prompt').value===r.prompt&&$('project').value===r.project&&$('agent').value===r.agent;
function settle(){
 for(const [content,request] of retries){
  if(!data.commands.some(c=>c.id===request.requestId))continue;
  retries.delete(content);
  for(const [view,message] of messages){
   if(message.request===content)error(ARRIVED,view);
  }
  if(request.kind==='create'){if(createDraft(request))$('prompt').value='';continue;}
  const key=`false:${request.task}`;
  if(drafts.get(key)===request.prompt)drafts.delete(key);
  if(draftKey()===key&&$('followup').value===request.prompt)$('followup').value='';
 }
}
async function refresh(){
 if(!token)return;
 // Answers can overtake each other, or arrive after the page was locked: show only newer ones for this key.
 const key=token, session=locks, turn=++asked, stale=()=>session!==locks||token!==key||turn<shown;
 try{const next=await api('/api/snapshot');if(stale())return;shown=turn;data=next;settle();lastOK=Date.now();connected=true;$('connection').textContent=`已连接 · 远程执行`;render();}
 catch(e){if(stale())return;connected=false;if(data)render();$('connection').textContent=`连接中断 · ${lastOK?'最后同步于 '+ago(lastOK/1000):'尚未同步'} · 暂停发送`; if(e.status===401)lock();}
}
function currentTask(){
 if(!selected||!data)return;
 return (selected.watched?data.watched:data.tasks).find(t=>t.id===selected.id);
}
function updateRuntime(task){
 const full=selected.watched?'':runtimeText(task);
 const compact=full?compactRuntime(task):'';
 $('runtime').hidden=!compact;
 setText('runtime',compact);
 setText('heartbeat',full);
}
async function copyText(button,text){
 try {await navigator.clipboard.writeText(text);button.textContent='已复制';}
 catch {button.textContent='请长按选择复制';}
}
// Render a small Markdown subset with text nodes only. Never load agent-supplied URLs.
function renderReply(text){
 const parts=[];
 let code=null;
 function codeBlock(){
  const raw=code.join('\n');
  const copy=node('button','复制代码','quiet');
  copy.onclick=()=>copyText(copy,raw);
  const box=node('div',undefined,'code');
  box.append(copy,node('pre',raw));
  parts.push(box);
  code=null;
 }
 for(const line of text.split('\n')){
  if(/^\s*```/.test(line)){if(code)codeBlock();else code=[];continue;}
  if(code){code.push(line);continue;}
  const row=node(/^#{1,6} /.test(line)?'h4':'div');
  for(const token of line.replace(/^#{1,6} /,'').replace(/^[-*] /,'• ').split(/(`[^`]+`|\*\*.+?\*\*)/g)){
   if(/^`.+`$/.test(token))row.append(node('code',token.slice(1,-1)));
   else if(/^\*\*.+\*\*$/.test(token))row.append(node('strong',token.slice(2,-2)));
   else row.append(token);
  }
  parts.push(row);
 }
 if(code)codeBlock();
 $('reply').replaceChildren(...parts);
}
let lastReply='';
function updateDetail(){
 const task=currentTask();
 $('offline').hidden=connected||!task;
 if(!task){
  setText('detailStatus','等待同步');
  setText('detailTitle',connected?'正在同步任务详情…':'连接中断，恢复后将同步任务详情');
  for(const id of ['detailMeta','liveProgress','recap','action','taskError','delivery','runtime','heartbeat','reply'])setText(id,'');
  for(const id of ['sendForm','stop','pin','diagnostics','decision','replySection','runtime','liveProgress','readOnly'])$(id).hidden=true;
  lastReply='';
  return;
 }
 const {watched}=selected;
 if(!watched&&group(task)==='unread'&&!document.hidden)changePref(task,{seen:task.version});
 setText('detailStatus',watched?labels[task.status]||task.status:task.state==='idle'&&task.session?'可继续':stateLabel(task));
 setText('detailTitle',task.title);
 setText('detailMeta',projectName(task)+' · '+agentName(task)+(watched?' · 只读':' · '+ago(task.updated)+'更新'));
 $('pin').hidden=watched||task.state==='stopped';
 setText('pin',pinned(task)?'取消置顶':'置顶');
 updateRuntime(task);
 const progress=task.progress;
 const active=running(task)||task.status==='working';
 const action=task.action||'';
 setText('action',action);
 $('decision').hidden=!action;
 const reply=task.reply||'';
 const summary=!reply&&!active?task.recap||progress:'';
 setText('recap',summary&&![action,task.title,task.error].includes(summary)?summary:'');
 $('liveProgress').hidden=!active||!progress||progress===action;
 setText('liveProgress',progress||'');
 if(lastReply!==reply){
  $('scroll').scrollTop=0;
  renderReply(reply);
  lastReply=reply;
  setText('copyReply','复制回复');
 }
 $('replySection').hidden=!reply;
 $('omitted').hidden=!reply.includes('\n…\n');
 setText('taskError',task.error||'');
 $('sendForm').hidden=watched||!['idle','needs_you','failed'].includes(task.state)||!task.session;
 $('stop').hidden=watched||['stopped','stopping','uncertain'].includes(task.state);
 const command=!watched&&data.commands.find(c=>c.task===task.id);
 const receipt=command?.kind==='stop'&&command.state==='completed'?'任务已停止':command?(deliveryLabels[command.state]||command.state):'';
 setText('delivery',command?'最近操作 · '+receipt+' · '+ago(command.created):'');
 $('readOnly').hidden=!watched;
 $('diagnostics').hidden=watched||(!command&&!active);
}
$('copyReply').onclick=()=>copyText($('copyReply'),lastReply);
$('pin').onclick=()=>{
 const task=currentTask();
 if(!task||selected.watched)return;
 changePref(task,{pin:!pinned(task)});
 updateDetail();renderList();
};
function openDetail(id,watched){
 saveDraft();
 selected={id,watched};
 $('followup').value=drafts.get(draftKey())||'';
 $('diagnostics').open=false;
 showMessage();
 updateDetail();
 if(!$('detail').open)$('detail').showModal();
 $('scroll').scrollTop=0;
}
$('followup').oninput=saveDraft;
$('detail').addEventListener('close',()=>{if(!$('detail').open){saveDraft();selected=null;showMessage();if(data)renderList();}});
async function send(body){
 if(busy){error('上一个操作还在提交，请稍后再点一次');return;}
 if(!connected||Date.now()-lastOK>15000){error('连接已中断或过期，请等待重新同步后发送');return;}
 busy=true;error('');
 const key=token, session=locks, view=viewKey();
 const content=JSON.stringify({...body,version:undefined});
 const request=retries.get(content)||{...body,requestId:crypto.randomUUID()};
 retries.set(content,request);
 document.querySelectorAll('button[type=submit]').forEach(b=>b.disabled=true);
 const stale=()=>session!==locks||token!==key;
 try{
  const result=await api('/api/command',request);
  if(stale())return;
  retries.delete(content);
  await refresh();
  return stale()?undefined:result;
 }catch(e){
  if(stale())return;
  if(e.status)retries.delete(content);
  const lost=!e.status&&retries.has(content);
  error(e.status?e.message:lost?e.message+UNKNOWN:ARRIVED,view,lost?content:null);
 }finally{
  if(!stale()){
   busy=false;
   document.querySelectorAll('button[type=submit]').forEach(b=>b.disabled=false);
   if(data&&$('create').open)checkProject();
  }
 }
}
// The key stays on this device (localStorage of this origin only) until it stops working or you lock.
// Only a 401 forgets it: a dropped connection must not log you out.
const SAVED='wwi-remote-token';
const saved=()=>{try{return localStorage.getItem(SAVED)||'';}catch(e){return '';}};
const remember=t=>{try{t?localStorage.setItem(SAVED,t):localStorage.removeItem(SAVED);}catch(e){}};
async function unlock(t){const turn=locks;token=t;try{const next=await api('/api/snapshot');if(locks!==turn)return;data=next;lastOK=Date.now();connected=true;remember(t);$('token').value='';$('login').hidden=true;$('workspace').hidden=false;$('logout').hidden=false;error('');render();await refresh();}catch(e){if(locks!==turn)return;token='';if(e.status===401)remember('');error(e.status===401&&t===saved()?'保存的密钥已失效，请重新输入':e.message);}}
$('loginForm').onsubmit=e=>{e.preventDefault();unlock($('token').value.trim());};
function lock(){
 remember('');
 token='';data=null;connected=false;selected=null;locks++;
 notify=false;previousStates.clear();retries.clear();drafts.clear();messages.clear();busy=false;
 document.querySelectorAll('button[type=submit]').forEach(b=>b.disabled=false);
 showMessage();
 for(const id of ['project','scope','stopped','cards','watched','limits']){
  $(id).optionsKey=null;
  $(id).replaceChildren();
 }
 for(const id of ['search','followup','prompt','newProjectName'])$(id).value='';
 updateDetail();
 $('login').hidden=false;$('workspace').hidden=true;$('logout').hidden=true;
 document.querySelectorAll('dialog[open]').forEach(d=>d.close());
}
$('logout').onclick=lock;
// What the agent last reported about its rate limit: the last known value, never a live reading.
const clock=ts=>new Date(ts*1000).toLocaleString('zh-CN',{weekday:'short',hour:'2-digit',minute:'2-digit'});
function windowName(w,fallback){const m=w.window_minutes;if(typeof m!=='number')return fallback;if(m===300)return '5 小时';if(m===10080)return '本周';return m%1440===0?`${m/1440} 天`:m%60===0?`${m/60} 小时`:`${m} 分钟`;}
function windowText(w,fallback){if(!w||typeof w.used_percent!=='number')return '';const name=windowName(w,fallback);const left=`${name}剩余 ${Math.max(0,Math.round(100-w.used_percent))}%`;if(typeof w.resets_at!=='number')return left;return w.resets_at*1000>Date.now()?`${left}（${clock(w.resets_at)} 重置）`:`${name}剩余 100%（已重置）`;}
function limitText(agent){const l=(data&&data.limits||{})[agent];if(!l)return agent==='claude'?'还没有用量记录，跑一次任务后显示':'还没有用量记录';
 if(agent==='codex'){if(l.blocked)return `已达上限${l.until?'，'+l.until+' 恢复':''} · ${ago(l.at)}`;return [windowText(l.primary,'5 小时'),windowText(l.secondary,'本周')].filter(Boolean).join(' · ')+` · 数据来自 ${ago(l.at)}`;}
 const word={allowed:'额度正常',allowed_warning:'接近上限',rejected:'已达上限'}[l.status]||l.status||'状态未知';
 const left=typeof l.utilization==='number'?` · 剩余 ${Math.max(0,Math.round(100-(l.utilization<=1?l.utilization*100:l.utilization)))}%`:'';
 const reset=l.resetsAt&&l.resetsAt*1000>Date.now()?` · ${clock(l.resetsAt)} 重置`:'';
 return `${word}${left}${reset} · 数据来自 ${ago(l.at)}`;}
function showLimit(){$('limit').textContent=limitText($('agent').value);}
$('agent').onchange=showLimit;
function occupied(){
 return data.tasks.find(t=>t.project===$('project').value&&t.state!=='stopped');
}
function checkProject(){
 const task=occupied();
 $('existing').hidden=!task;
 if(task)setText('existing','项目已有任务 · 查看原任务 →');
 $('start').disabled=busy||!!task||!$('project').value;
}
$('project').onchange=checkProject;
$('existing').onclick=()=>{
 const task=occupied();
 if(task){$('create').close();openDetail(task.id,false);}
};
function fillProjects(pick=$('project').value){
 const items=data.projects.map(p=>[p.id,p.name]);
 const valid=items.some(([id])=>id===pick);
 // A draft must never fall back to a different project, even on later refreshes.
 const requireChoice=!valid&&(pick||$('prompt').value);
 if(requireChoice)items.unshift(['','请重新选择项目']);
 options('project',items,valid?pick:items[0]?.[0]||'');
 checkProject();
}
$('new').onclick=()=>{error('');if(!data.projects.length&&!data.canCreateProjects){error('请先在本机运行 wwi remote add-project 名称 项目目录');return;}fillProjects();showLimit();$('newProjectToggle').hidden=!data.canCreateProjects;$('newProject').hidden=!(data.canCreateProjects&&!data.projects.length);$('create').showModal();showMessage();};
$('create').addEventListener('close',showMessage);
$('newProjectToggle').onclick=()=>{$('newProject').hidden=!$('newProject').hidden;if(!$('newProject').hidden)$('newProjectName').focus();};
$('makeProject').onclick=async()=>{const input=$('newProjectName');if(!input.reportValidity()||!input.value)return;
 $('makeProject').disabled=true;const key=token;
 try{const result=await api('/api/project',{name:input.value});const next=await api('/api/snapshot');if(token!==key)return;data=next;lastOK=Date.now();render();fillProjects(result.project);input.value='';$('newProject').hidden=true;$('projectError').textContent='';}
 catch(e){$('projectError').textContent=e.message;}finally{$('makeProject').disabled=false;}};  // the page's own error bar sits under the modal
$('createForm').onsubmit=async e=>{e.preventDefault();const body={kind:'create',project:$('project').value,agent:$('agent').value,prompt:$('prompt').value};const result=await send(body);if(result&&$('project').value===body.project&&$('agent').value===body.agent&&(!$('prompt').value||createDraft(body))){$('prompt').value='';if($('create').open){$('create').close();openDetail(result.task,false);}}};
$('sendForm').onsubmit=async e=>{e.preventDefault();const task=currentTask();if(!task||selected.watched||$('sendForm').hidden)return;const key=draftKey(), prompt=$('followup').value;const result=await send({kind:'send',task:task.id,version:task.version,prompt});if(result&&drafts.get(key)===prompt){drafts.delete(key);if(draftKey()===key)$('followup').value='';}};
$('stop').onclick=async()=>{const task=currentTask();if(!task||selected.watched||$('stop').hidden)return;if(!confirm('结束这个任务后将无法继续追加 prompt。只想收起详情，请点「返回任务列表」。确定结束？'))return;await send({kind:'stop',task:task.id,version:task.version});};
for(const b of document.querySelectorAll('.close'))b.onclick=()=>b.closest('dialog').close();
for(const b of document.querySelectorAll('[data-filter]'))b.onclick=()=>{filter=b.dataset.filter;document.querySelectorAll('[data-filter]').forEach(x=>x.classList.toggle('active',x===b));render();};
// Mobile browsers suspend timers while backgrounded.
document.addEventListener('visibilitychange',()=>{
 if(!document.hidden&&token)refresh();
});
setInterval(refresh,4000);
setInterval(()=>{const task=currentTask();if(task&&running(task)&&$('detail').open)updateRuntime(task);},1000);
if(saved())unlock(saved());
