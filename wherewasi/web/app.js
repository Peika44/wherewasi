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
function error(message){$('error').textContent=message; $('error').hidden=!message; document.querySelectorAll('.requestError').forEach(el=>{el.textContent=message;el.hidden=!message;});}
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
function card(task,watched=false){
 const state=watched?task.status:task.state, el=node('button',undefined,`card ${state}`); el.type='button';
 el.append(node('span',`${watched?task.project:task.projectName} · ${task.agent}${watched?' · 只读':''}`,'tag'),node('h2',task.title),node('p',(['running','stopping'].includes(state)&&task.progress)||task.recap||task.progress||task.error||'任务已收到，等待新的进展。'));
 if(!watched&&runtimeText(task))el.append(node('p',runtimeText(task),'runtime'));
 if(task.action)el.append(node('p',task.action,'todo'));
 const footer=node('footer');footer.append(node('span',labels[state]||state,'badge'),node('span',watched?task.time:`更新于 ${ago(task.updated)}`));el.append(footer);
 el.onclick=()=>openDetail(task.id,watched);return el;
}
function render(){
 const tasks=data.tasks;
 if($('create').open)showLimit();
 $('limits').replaceChildren(...[['Claude','claude'],['Codex','codex']].map(([name,agent])=>{const e=node('span');e.append(node('strong',name),document.createTextNode(' '+limitText(agent)));return e;}));
 $('stats').replaceChildren(...[['需要你',tasks.filter(t=>t.state==='needs_you').length],['进行中',tasks.filter(t=>['running','queued','stopping'].includes(t.state)).length],['任务',tasks.length]].map(([label,count])=>{const e=node('span');e.append(node('strong',String(count)),document.createTextNode(label));return e;}));
 const visible=tasks.filter(t=>filter==='all'||(filter==='running'?['running','queued','stopping'].includes(t.state):filter==='idle'?['idle','failed','uncertain','stopped'].includes(t.state):t.state===filter));
 const order={needs_you:0,failed:1,uncertain:1,idle:2,running:3,queued:3,stopping:3,stopped:4};visible.sort((a,b)=>order[a.state]-order[b.state]);
 $('cards').replaceChildren(...visible.map(t=>card(t)));
 if(!visible.length)$('cards').append(node('p',tasks.length?'这个分组暂无任务。':'还没有远程任务。新建一个 block，让这台电脑上的 agent 开始工作。','empty'));
 $('watched').replaceChildren(...data.watched.map(t=>card(t,true)));
 if(!data.watched.length)$('watched').append(node('p','暂无已有会话；运行已安装 hook 的 agent 后会显示在这里。','empty'));
 if(selected&&$('detail').open)updateDetail();
}
// The server lists a request whose answer we lost: it arrived, so its number and its draft are done with.
const UNKNOWN='；结果未知，重试同一内容将使用原发送编号', ARRIVED='刚才的发送服务器已经收到，不需要重发';
let unknown = null;  // the request the message on screen is about
const createDraft=r=>$('prompt').value===r.prompt&&$('project').value===r.project&&$('agent').value===r.agent;
function settle(){
 for(const [content,request] of retries){
  if(!data.commands.some(c=>c.id===request.requestId))continue;
  retries.delete(content);
  if(unknown===content){unknown=null;if($('error').textContent.endsWith(UNKNOWN))error(ARRIVED);}
  if(request.kind==='create'){if(createDraft(request))$('prompt').value='';continue;}
  const key=`false:${request.task}`;
  if(drafts.get(key)===request.prompt)drafts.delete(key);
  if(draftKey()===key&&$('followup').value===request.prompt)$('followup').value='';
 }
}
async function refresh(){
 if(!token)return;
 // Answers can overtake each other, or arrive after the page was locked: show only newer ones for this key.
 const key=token, turn=++asked, stale=()=>token!==key||turn<shown;
 try{const next=await api('/api/snapshot');if(stale())return;shown=turn;data=next;settle();lastOK=Date.now();connected=true;$('connection').textContent=`已连接 · 刚刚同步 · 执行在服务所在电脑`;render();}
 catch(e){if(stale())return;connected=false;if(data)render();$('connection').textContent=`连接中断 · ${lastOK?'最后同步于 '+ago(lastOK/1000):'尚未同步'} · 暂停发送`; if(e.status===401)lock();}
}
function updateDetail(){
 const task=(selected.watched?data.watched:data.tasks).find(t=>t.id===selected.id);if(!task)return;
 const state=selected.watched?task.status:task.state;
 $('detailStatus').textContent=labels[state]||state;$('detailTitle').textContent=task.title;
 $('detailMeta').textContent=`${selected.watched?task.project:task.projectName} · ${task.agent}${selected.watched?' · 只读监控': ' · 更新于 '+ago(task.updated)}`;
 $('runtime').hidden=selected.watched||!runtimeText(task);$('runtime').textContent=runtimeText(task);
 $('liveProgress').hidden=selected.watched||!task.progress;$('liveProgress').textContent=task.progress?`最近进展：${task.progress}`:'';
 $('recap').textContent=task.recap||task.progress||'暂无可用进展摘要';$('action').textContent=task.action||'未识别到明确待办';
 $('reply').textContent=task.reply||'';$('replySection').hidden=!task.reply;$('taskError').textContent=task.error||'';
 $('sendForm').hidden=selected.watched||!['idle','needs_you','failed'].includes(state)||!task.session;
 $('stop').hidden=selected.watched||['stopped','stopping','uncertain'].includes(state);
 const command=data.commands.find(c=>c.task===task.id);
 const receipt=command?.kind==='stop'&&command.state==='completed'?'任务已停止':command?(deliveryLabels[command.state]||command.state):'';
 $('delivery').textContent=selected.watched?'这是已有终端会话，请在原会话继续；远程输入只支持本面板创建的任务。':command?`最近操作：${receipt} · ${ago(command.created)}`:'';
}
function openDetail(id,watched){saveDraft();selected={id,watched};$('followup').value=drafts.get(draftKey())||'';error('');updateDetail();if(!$('detail').open)$('detail').showModal();$('detail').scrollTop=0;}
$('followup').oninput=saveDraft;
$('detail').addEventListener('close',()=>{if(!$('detail').open){saveDraft();selected=null;}});
async function send(body){
 if(busy){error('上一个操作还在提交，请稍后再点一次');return;}
 if(!connected||Date.now()-lastOK>15000){error('连接已中断或过期，请等待重新同步后发送');return;}
 busy=true;error('');
 const key=token;
 const content=JSON.stringify({...body,version:undefined});
 const request=retries.get(content)||{...body,requestId:crypto.randomUUID()};
 retries.set(content,request);
 document.querySelectorAll('button[type=submit]').forEach(b=>b.disabled=true);
 try{const result=await api('/api/command',request);if(token!==key)return;retries.delete(content);await refresh();return token===key?result:undefined;}
 catch(e){if(token!==key)return;if(e.status)retries.delete(content);const lost=!e.status&&retries.has(content);unknown=lost?content:null;error(e.status?e.message:lost?e.message+UNKNOWN:ARRIVED);}
 finally{busy=false;document.querySelectorAll('button[type=submit]').forEach(b=>b.disabled=false);}
}
// The key stays on this device (localStorage of this origin only) until it stops working or you lock.
// Only a 401 forgets it: a dropped connection must not log you out.
const SAVED='wwi-remote-token';
const saved=()=>{try{return localStorage.getItem(SAVED)||'';}catch(e){return '';}};
const remember=t=>{try{t?localStorage.setItem(SAVED,t):localStorage.removeItem(SAVED);}catch(e){}};
async function unlock(t){const turn=locks;token=t;try{const next=await api('/api/snapshot');if(locks!==turn)return;data=next;lastOK=Date.now();connected=true;remember(t);$('token').value='';$('login').hidden=true;$('workspace').hidden=false;$('logout').hidden=false;error('');render();await refresh();}catch(e){if(locks!==turn)return;token='';if(e.status===401)remember('');error(e.status===401&&t===saved()?'保存的密钥已失效，请重新输入':e.message);}}
$('loginForm').onsubmit=e=>{e.preventDefault();unlock($('token').value.trim());};
function lock(){remember('');token='';data=null;connected=false;selected=null;locks++;retries.clear();drafts.clear();$('followup').value='';$('prompt').value='';$('login').hidden=false;$('workspace').hidden=true;$('logout').hidden=true;document.querySelectorAll('dialog[open]').forEach(d=>d.close());$('cards').replaceChildren();$('watched').replaceChildren();}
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
function fillProjects(pick){$('project').replaceChildren(...data.projects.map(p=>{const option=node('option',p.name);option.value=p.id;return option;}));if(pick)$('project').value=pick;}
$('new').onclick=()=>{error('');if(!data.projects.length&&!data.canCreateProjects){error('请先在本机运行 wwi remote add-project 名称 项目目录');return;}fillProjects();showLimit();$('newProjectToggle').hidden=!data.canCreateProjects;$('newProject').hidden=!(data.canCreateProjects&&!data.projects.length);$('create').showModal();};
$('newProjectToggle').onclick=()=>{$('newProject').hidden=!$('newProject').hidden;if(!$('newProject').hidden)$('newProjectName').focus();};
$('makeProject').onclick=async()=>{const input=$('newProjectName');if(!input.reportValidity()||!input.value)return;
 $('makeProject').disabled=true;const key=token;
 try{const result=await api('/api/project',{name:input.value});const next=await api('/api/snapshot');if(token!==key)return;data=next;lastOK=Date.now();render();fillProjects(result.project);input.value='';$('newProject').hidden=true;$('projectError').textContent='';}
 catch(e){$('projectError').textContent=e.message;}finally{$('makeProject').disabled=false;}};  // the page's own error bar sits under the modal
$('createForm').onsubmit=async e=>{e.preventDefault();const body={kind:'create',project:$('project').value,agent:$('agent').value,prompt:$('prompt').value};const result=await send(body);if(result&&(createDraft(body)||!$('prompt').value)){$('create').close();$('prompt').value='';openDetail(result.task,false);}};
$('sendForm').onsubmit=async e=>{e.preventDefault();const task=data.tasks.find(t=>t.id===selected.id);const key=draftKey(), prompt=$('followup').value;const result=await send({kind:'send',task:task.id,version:task.version,prompt});if(result&&drafts.get(key)===prompt){drafts.delete(key);if(draftKey()===key)$('followup').value='';}};
$('stop').onclick=async()=>{const task=data.tasks.find(t=>t.id===selected.id);if(!confirm('结束这个任务后将无法继续追加 prompt。只想收起详情，请点「返回任务列表」。确定结束？'))return;await send({kind:'stop',task:task.id,version:task.version});};
for(const b of document.querySelectorAll('.close'))b.onclick=()=>b.closest('dialog').close();
for(const b of document.querySelectorAll('[data-filter]'))b.onclick=()=>{filter=b.dataset.filter;document.querySelectorAll('[data-filter]').forEach(x=>x.classList.toggle('active',x===b));render();};
setInterval(refresh,4000);
setInterval(()=>{if(selected&&$('detail').open&&data)updateDetail();},1000);
if(saved())unlock(saved());
