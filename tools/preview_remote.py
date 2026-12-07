"""Isolated local preview: simulated agents only, never executes project code."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wherewasi import remote

FAKE = '''import json,sys,time
prompt=sys.stdin.read()
print(json.dumps({'type':'thread.started','thread_id':'preview-session'}),flush=True)
time.sleep(1)
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'recap: 已收到你的任务：'+prompt+'。这是本机模拟 agent，用来验证创建、发送和 recap。下一步：请选择继续检查布局，还是检查通知。'}}),flush=True)
print(json.dumps({'type':'result','session_id':'preview-session','result':'recap: 已收到你的任务：'+prompt+'。这是本机模拟 agent，用来验证创建、发送和 recap。下一步：请选择继续检查布局，还是检查通知。'}),flush=True)
'''

def dispatch_demo():
    with remote.db() as c:
        tasks=[r[0] for r in c.execute("SELECT id FROM tasks WHERE state='queued'")]
    for tid in tasks:
        threading.Thread(target=remote.worker,args=(tid,lambda _: [sys.executable,'-u','-c',FAKE]),daemon=True).start()

if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='wwi-preview-') as tmp:
        os.environ['WWI_HOME']=tmp
        remote.register('Open Oura · 模拟项目',tmp)
        (remote.root()/'token').write_text('local-preview-only')
        remote.dispatch=dispatch_demo
        print('仅模拟任务；临时密钥：local-preview-only',flush=True)
        remote.serve(8766)
