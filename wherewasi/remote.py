"""Opt-in private task service. No agent orchestration and no arbitrary shell input."""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime
import fcntl
import hashlib
import hmac
import re
import json
import math
import os
from pathlib import Path
import secrets
import select
import socket
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from . import store, semantics
from .text import heuristic_card, trunc


class Conflict(ValueError):
    pass


def root():
    path = store.home() / 'remote'
    path.mkdir(mode=0o700, exist_ok=True)
    return path


@contextlib.contextmanager
def db():
    conn = sqlite3.connect(root() / 'tasks.db', timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA foreign_keys=ON')
        conn.executescript('''
        CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, name TEXT, path TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, project TEXT REFERENCES projects(id),
          agent TEXT, title TEXT, state TEXT, session TEXT, reply TEXT DEFAULT '', error TEXT DEFAULT '',
          version INTEGER DEFAULT 1, cancel INTEGER DEFAULT 0, updated REAL);
        CREATE TABLE IF NOT EXISTS activity(task TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
          started REAL, heartbeat REAL, event_at REAL, progress TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS leftovers(task TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
          pgid INTEGER, reply TEXT);
        CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY, fingerprint TEXT, task TEXT REFERENCES tasks(id),
          kind TEXT, prompt TEXT, state TEXT, created REAL);
        ''')
        conn.execute('BEGIN IMMEDIATE')
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def register(name, directory):
    path = str(Path(directory).expanduser().resolve(strict=True))
    if not Path(path).is_dir() or not name.strip():
        raise ValueError('需要有效的项目名称和目录')
    with db() as c:
        found = c.execute('SELECT id FROM projects WHERE path=?', (path,)).fetchone()
        pid = found['id'] if found else uuid.uuid4().hex
        if found:
            c.execute('UPDATE projects SET name=? WHERE id=?', (name.strip()[:80], pid))
        else:
            c.execute('INSERT INTO projects VALUES(?,?,?)', (pid, name.strip()[:80], path))
    return pid


PROJECT_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')


def project_root():
    """Where the panel may create new projects, set only on this machine (`wwi remote project-root`).
    None: creating projects from the browser is off."""
    try:
        value = (root() / 'project_root').read_text().strip()
    except OSError:
        return None
    path = Path(value)
    return path if path.is_absolute() and path.is_dir() else None


def set_project_root(directory):
    path = root() / 'project_root'
    if directory is None:
        path.unlink(missing_ok=True)
        return None
    resolved = Path(directory).expanduser().resolve(strict=True)
    if not resolved.is_dir() or resolved == Path(resolved.anchor) or resolved == Path.home().resolve():
        raise ValueError('需要一个专门放项目的目录（不能是根目录或家目录）')
    path.write_text(str(resolved) + '\n')
    return resolved


def create_project(name):
    """A new empty git repo named name, directly under the project root, registered for tasks.
    Never adopts a folder that already exists, unless it is the very one this created (a retried request)."""
    base = project_root()
    if base is None:
        raise ValueError('本机没有开启新建项目；在本机运行 wwi remote project-root 目录')
    if not isinstance(name, str) or not PROJECT_NAME.fullmatch(name):
        raise ValueError('项目名只能用字母、数字、- 和 _，以字母或数字开头，最多 64 个字符')
    path = base / name
    try:
        path.mkdir(mode=0o755)
    except FileExistsError:
        with db() as c:
            found = c.execute('SELECT id,name FROM projects WHERE path=?', (str(path.resolve()),)).fetchone()
        if found and found['name'] == name:
            return found['id']
        raise Conflict('同名目录已存在；为避免误用已有文件，不会登记它')
    # A repo from the start: agents' changes can be reviewed and undone, and Codex runs in it without extra flags.
    subprocess.run(['git', 'init', '-q'], cwd=path, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=20, check=False)
    return register(name, path)


def token():
    path = root() / 'token'
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return path.read_text().strip()
    value = secrets.token_urlsafe(32)
    with os.fdopen(fd, 'w') as f:
        f.write(value)
    return value


def task_row(c, tid):
    row = c.execute('SELECT t.*,p.path,p.name FROM tasks t JOIN projects p ON p.id=t.project WHERE t.id=?', (tid,)).fetchone()
    if not row:
        raise ValueError('任务不存在')
    return dict(row)


def submit(data):
    if not isinstance(data, dict):
        raise ValueError('需要 JSON 对象')
    cid = data.get('requestId')
    if not isinstance(cid, str) or len(cid) > 80 or len(cid) < 16:
        raise ValueError('缺少有效 requestId')
    fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    kind = data.get('kind')
    if kind not in ('create', 'send', 'stop'):
        raise ValueError('不支持的操作')
    prompt = data.get('prompt', '')
    if not isinstance(prompt, str) or len(prompt) > 6000 or (kind != 'stop' and not prompt.strip()):
        raise ValueError('prompt 需要 1–6000 个字符')
    now = time.time()
    receipt_state = 'queued' if kind != 'stop' else 'accepted'
    with db() as c:
        previous = c.execute('SELECT * FROM commands WHERE id=?', (cid,)).fetchone()
        if previous:
            if previous['fingerprint'] != fingerprint:
                raise Conflict('同一发送编号不能用于不同内容')
            return dict(previous) | {'prompt': ''}
        if kind == 'create':
            if data.get('agent') not in ('claude', 'codex'):
                raise ValueError('请选择 Claude 或 Codex')
            project = c.execute('SELECT * FROM projects WHERE id=?', (data.get('project'),)).fetchone()
            if not project:
                raise ValueError('只能使用本机登记的项目')
            if c.execute("SELECT 1 FROM tasks WHERE project=? AND state!='stopped'", (project['id'],)).fetchone():
                raise Conflict('此项目已有任务；请继续原任务，或先停止它')
            tid = uuid.uuid4().hex
            c.execute('INSERT INTO tasks(id,project,agent,title,state,updated) VALUES(?,?,?,?,?,?)',
                      (tid, project['id'], data['agent'], trunc(prompt, 72), 'queued', now))
        else:
            tid = data.get('task')
            task = task_row(c, tid)
            if data.get('version') != task['version']:
                raise Conflict('任务已更新，请刷新后重试')
            if kind == 'send':
                if task['state'] not in ('idle', 'needs_you', 'failed') or not task['session']:
                    raise Conflict('当前不能追加输入；请等待本轮结束，异常任务请先在本机检查')
                if c.execute('SELECT 1 FROM leftovers WHERE task=?', (tid,)).fetchone() and not supervised(task['project']):
                    raise Conflict('上一轮留下的进程失去了监督，正在确认它是否结束；请几秒后再发')
                c.execute('DELETE FROM activity WHERE task=?', (tid,))
                c.execute("UPDATE tasks SET title=?,state='queued',reply='',error='',version=version+1,updated=? WHERE id=?",
                          (trunc(prompt, 72), now, tid))
            else:
                if task['state'] == 'uncertain':
                    raise Conflict('无法确认旧进程是否结束；请在本机确认后处理，避免重复执行')
                pending = c.execute('SELECT 1 FROM leftovers WHERE task=?', (tid,)).fetchone()
                state = 'stopping' if pending or task['state'] in ('running', 'stopping') else 'stopped'
                if state == 'stopped':
                    receipt_state = 'completed'
                c.execute('UPDATE tasks SET cancel=1,state=?,version=version+1,updated=? WHERE id=?', (state, now, tid))
                c.execute("UPDATE commands SET state='cancelled',prompt='' WHERE task=? AND state='queued'", (tid,))
        c.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?)',
                  (cid, fingerprint, tid, kind, prompt if kind != 'stop' else '', receipt_state, now))
        return {'id': cid, 'task': tid, 'state': receipt_state}


def snapshot():
    with db() as c:
        projects = [dict(r) for r in c.execute('SELECT id,name FROM projects ORDER BY name')]
        can_create = project_root() is not None  # never the path itself
        tasks = [dict(r) for r in c.execute('SELECT t.*,p.name projectName,a.started,a.heartbeat,a.event_at,a.progress FROM tasks t JOIN projects p ON p.id=t.project LEFT JOIN activity a ON a.task=t.id ORDER BY updated DESC')]
        commands = [dict(r) for r in c.execute('SELECT id,task,kind,state,created FROM commands ORDER BY created DESC LIMIT 100')]
    for task in tasks:
        recent = [{'role': 'assistant', 'text': task['reply']}]
        card = heuristic_card(task['title'], recent)
        task['recap'] = card['done']
        task['action'] = card['decide'] if task['state'] in ('idle', 'needs_you') else ''
    # Existing hook sessions remain read-only. Never expose local paths or a terminal-control API.
    from .desktop import snapshot as local_snapshot
    watched = [{k: s[k] for k in ('id', 'title', 'project', 'agent', 'status', 'time', 'progress', 'reply', 'action')}
               for s in local_snapshot()['cards']]
    return {'projects': projects, 'canCreateProjects': can_create, 'tasks': tasks, 'watched': watched,
            'limits': {'claude': claude_limit(), 'codex': codex_status()},
            'commands': commands, 'time': time.time()}


def agent_argv(task):
    if task['agent'] == 'codex':
        args = ['codex', 'exec', '-s', 'workspace-write']
        if task['session']:
            args += ['resume', task['session']]
        return args + ['--json', '-']
    # auto (Claude Code 2.x): edits and routine commands (git, builds, tests) go through; a built-in check refuses
    # what it judges risky. Refusals are reported on the task. Never bypassPermissions.
    args = ['claude', '-p', '--output-format', 'stream-json', '--verbose', '--permission-mode', 'auto']
    if task['session']:
        args += ['--resume', task['session']]
    return args


def save_json(name, value):
    """Workers of different projects may write the same file at once: each uses its own temporary file. Only
    a number for display, so a failure is dropped rather than costing the turn its result."""
    tmp = root() / f'{name}.{uuid.uuid4().hex}.tmp'
    try:
        tmp.write_text(json.dumps(value))
        os.replace(tmp, root() / name)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()


def save_claude_limit(info):
    """Claude reports its rate limit only while it runs (rate_limit_event): keep the latest, for the agent picker.
    Only these fields; nothing about the conversation."""
    if not isinstance(info, dict):
        return
    keep = {k: info[k] for k in ('status', 'resetsAt', 'rateLimitType', 'utilization')
            if isinstance(info.get(k), (str, int, float)) and not isinstance(info.get(k), bool)}
    if keep:
        save_json('claude-limit.json', dict(keep, at=time.time()))


def claude_limit():
    try:
        value = json.loads((root() / 'claude-limit.json').read_text())
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def save_codex_block(message):
    """Codex refused a turn for its usage limit. Its logs then get no new numbers, so remember this instead:
    when it said it resets ("try again at …"), as it said it."""
    found = re.search(r'try again (?:at|in) ([^.]{3,60})', message, re.I)
    save_json('codex-block.json', {'until': found.group(1).strip() if found else '', 'at': time.time()})


def codex_windows(limits, used='used_percent', minutes='window_minutes', resets='resets_at'):
    """The 5-hour (primary) and weekly (secondary) windows, only these numbers. A window without a usable
    used % is dropped: never shown as "100% left"."""
    windows = {}
    if not isinstance(limits, dict):
        return windows
    number = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0
    for name in ('primary', 'secondary'):
        w = limits.get(name)
        if isinstance(w, dict) and number(w.get(used)) and w[used] <= 100:
            windows[name] = {key: w[src] for key, src in (('used_percent', used), ('window_minutes', minutes),
                                                          ('resets_at', resets)) if number(w.get(src))}
    return windows


def event_time(event, fallback):
    """When Codex wrote this line (its ISO timestamp), not when the log file last changed."""
    stamp = event.get('timestamp') if isinstance(event, dict) else None
    if isinstance(stamp, str):
        with contextlib.suppress(ValueError):
            return datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()
    return fallback


def codex_limit():
    """The latest rate_limits Codex wrote into a session log on this machine (5-hour and weekly windows, % used).
    Reads only the tail of the newest few logs; None if there is none."""
    base = Path(os.environ.get('CODEX_HOME') or (Path.home() / '.codex')) / 'sessions'
    try:
        logs = sorted(base.glob('*/*/*/*.jsonl'), key=lambda f: f.stat().st_mtime, reverse=True)[:5]
    except OSError:
        return None
    latest = None
    for log in logs:
        try:
            with open(log, 'rb') as f:
                f.seek(max(0, log.stat().st_size - 512 * 1024))
                lines = f.read().splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if b'rate_limits' not in line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            payload = event.get('payload') if isinstance(event, dict) else None
            windows = codex_windows(payload.get('rate_limits') if isinstance(payload, dict) else None)
            if windows:
                with contextlib.suppress(OSError):
                    at = event_time(event, log.stat().st_mtime)
                    if not latest or at > latest['at']:
                        latest = dict(windows, at=at)
                break  # this log's newest numbers; another session may have newer ones
    return latest


CODEX_APP_SERVER = ['codex', 'app-server']  # tests replace this; None turns the live reading off
CODEX_LIVE_TIMEOUT = 15  # seconds
_codex_live_lock = threading.Lock()
_codex_live_started = 0.0
_codex_live_thread = None


def read_codex_live(timeout=None):
    """Ask this machine's Codex for its current limits (app-server `account/rateLimits/read`: a read, it spends
    nothing). Same shape as codex_limit(), `at` = now. None if Codex isn't there, isn't signed in, or is slow."""
    if not CODEX_APP_SERVER:
        return None
    deadline = time.monotonic() + (timeout or CODEX_LIVE_TIMEOUT)
    try:
        process = subprocess.Popen(CODEX_APP_SERVER, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return None
    pending = b''

    def send(message):  # stdin stays open: app-server quits on EOF before it answers
        process.stdin.write(json.dumps(message).encode() + b'\n')
        process.stdin.flush()

    def reply(want):
        """The answer to request `want`, read against the deadline (never a blocking read)."""
        nonlocal pending
        while True:
            while b'\n' in pending:
                line, pending = pending.split(b'\n', 1)
                with contextlib.suppress(ValueError):
                    message = json.loads(line)
                    if isinstance(message, dict) and message.get('id') == want:
                        return message
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([process.stdout], [], [], left)[0]:
                return None
            chunk = os.read(process.stdout.fileno(), 65536)
            if not chunk:
                return None
            pending += chunk

    try:
        send({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
              'params': {'clientInfo': {'name': 'wherewasi', 'version': '0'}}})
        hello = reply(1)
        if not hello or 'result' not in hello:
            return None
        send({'jsonrpc': '2.0', 'method': 'initialized'})
        send({'jsonrpc': '2.0', 'id': 2, 'method': 'account/rateLimits/read'})
        answer = reply(2)
        result = answer.get('result') if answer else None
        windows = codex_windows(result.get('rateLimits') if isinstance(result, dict) else None,
                                'usedPercent', 'windowDurationMins', 'resetsAt')
        return dict(windows, at=time.time()) if windows else None
    except (OSError, ValueError):
        return None
    finally:
        with contextlib.suppress(OSError):  # the whole group: a wrapper's children too
            os.killpg(process.pid, signal.SIGKILL)
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            process.wait(timeout=5)
        for pipe in (process.stdin, process.stdout):
            with contextlib.suppress(OSError):
                pipe.close()


def refresh_codex_live(every=60):
    """At most once a minute, in the background: /api/snapshot never waits for Codex. Kept in codex-live.json."""
    global _codex_live_started, _codex_live_thread
    with _codex_live_lock:
        if not CODEX_APP_SERVER or (_codex_live_started and time.monotonic() - _codex_live_started < every):
            return None
        _codex_live_started = time.monotonic()

    def run():
        live = read_codex_live()
        if live:
            tmp = root() / 'codex-live.json.tmp'
            tmp.write_text(json.dumps(live))
            os.replace(tmp, root() / 'codex-live.json')
    thread = _codex_live_thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def codex_status(refresh=True):
    """The latest of: Codex's live reading, the numbers in its logs, or a refusal for its usage limit seen by a
    task here."""
    if refresh:
        refresh_codex_live()
    limit = codex_limit()
    try:
        live = json.loads((root() / 'codex-live.json').read_text())
    except (OSError, ValueError):
        live = None
    finite = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    if isinstance(live, dict) and codex_windows(live) and finite(live.get('at')) \
            and (not limit or live['at'] > limit['at']):
        limit = dict(codex_windows(live), at=live['at'])
    try:
        block = json.loads((root() / 'codex-block.json').read_text())
    except (OSError, ValueError):
        block = None
    if isinstance(block, dict) and finite(block.get('at')) and (not limit or block['at'] > limit['at']):
        return {'blocked': True, 'until': str(block.get('until', ''))[:60], 'at': block.get('at', 0)}
    return limit


def where_note():
    """Said before every prompt: which machine the agent is on. A project's notes often say "edit on the laptop,
    build on the mini"; an agent started here then ssh-es into the very machine it runs on."""
    names = [socket.gethostname()]
    try:
        out = subprocess.run(['tailscale', 'ip', '-4'], capture_output=True, text=True, timeout=5).stdout.split()
        names += [ip for ip in out if ip.count('.') == 3][:2]
    except (OSError, subprocess.SubprocessError):
        pass
    return (f"[wherewasi 面板] 这个会话运行在 {' / '.join(n for n in names if n)} 本机，由手机或浏览器上的 wherewasi 任务面板启动。"
            "命令直接在这台电脑上执行：不要 ssh 或 rsync 到这台电脑自己；项目里写给另一台电脑、用来同步或远程构建到这里的脚本，"
            "在这里改为直接运行它们对应的本地命令。"
            "需要一直开着的服务（开发服务器、网页、监听进程）不要挂在本轮的前台或后台任务里，"
            "否则本轮结束不了：用 `nohup 命令 > 日志文件 2>&1 &` 让它脱离当前任务单独运行，再告诉用户地址和日志位置。\n\n")


def stderr_tail(data: bytes, limit=300) -> str:
    """The end of what the agent printed to stderr, one line, for the task's error: why it stopped."""
    text = ' '.join(data.decode('utf-8', 'replace').split())
    return ('…' + text[-limit:]) if len(text) > limit else text


def parse_event(agent, event):
    """Return session, final assistant text, explicit failure. Ignore tool output."""
    sid, reply, error = '', '', ''
    if not isinstance(event, dict):
        return sid, reply, error
    if agent == 'codex':
        if event.get('type') == 'thread.started':
            sid = event.get('thread_id', '')
        item = event.get('item') or {}
        if event.get('type') == 'item.completed' and isinstance(item, dict) and item.get('type') == 'agent_message':
            reply = item.get('text', '')
        if event.get('type') in ('error', 'turn.failed'):
            # Codex says why (a usage limit and when it resets, a login problem): pass that on.
            detail = event.get('message') if event.get('type') == 'error' else (event.get('error') or {}).get('message')
            detail = ' '.join(detail.split())[:300] if isinstance(detail, str) else ''
            error = f'Codex 报告失败：{detail}' if detail else 'Agent 报告执行失败，请在本机检查会话'
            if 'usage limit' in detail.lower():
                save_codex_block(detail)
    else:
        sid = event.get('session_id', '')
        if event.get('type') == 'result':
            reply = event.get('result', '')
            if event.get('is_error'):
                error = '本轮失败，请在本机检查'
    return (sid if isinstance(sid, str) else '', reply if isinstance(reply, str) else '', error)


def progress_event(agent, event):
    """Public activity only: no reasoning, tool arguments, command output or file contents."""
    if not isinstance(event, dict) or event.get('parent_tool_use_id') or event.get('isSidechain'):
        return ''  # a sub-agent's text may quote what it read
    kind = event.get('type')
    if agent == 'codex':
        if kind == 'turn.started':
            return 'Agent 已开始处理本轮请求'
        item = event.get('item')
        if kind not in ('item.started', 'item.completed') or not isinstance(item, dict):
            return ''
        item_type = item.get('type')
        if item_type == 'agent_message' and kind == 'item.completed':
            text = item.get('text')
            return trunc(text, 240) if isinstance(text, str) else ''
        label = {'command_execution': '命令', 'file_change': '文件修改',
                 'web_search': '网页搜索', 'mcp_tool_call': '外部工具'}.get(item_type)
        return (('正在执行：' if kind == 'item.started' else '已返回：') + label) if label else ''
    if kind == 'system' and event.get('subtype') == 'init':
        return 'Agent 已连接，正在处理请求'
    if kind == 'assistant':
        message = event.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        if not isinstance(content, list):
            return ''
        updates = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get('type') == 'text' and isinstance(block.get('text'), str):
                updates.append(trunc(block['text'], 240))
            elif block.get('type') == 'tool_use':
                label = {'Bash': '命令', 'Read': '读取文件', 'Edit': '修改文件', 'Write': '写入文件',
                         'Grep': '搜索代码', 'Glob': '查找文件', 'WebSearch': '网页搜索',
                         'WebFetch': '读取网页'}.get(block.get('name'), '工具')
                updates.append('正在执行：' + label)
        return ' · '.join(updates)[-480:]
    if kind == 'user':
        message = event.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        if isinstance(content, list) and any(isinstance(b, dict) and b.get('type') == 'tool_result' for b in content):
            return '工具已返回，等待 Agent 继续'
    return ''


def denial_note(event):
    """A turn can finish with a reply although some tool calls were refused (nobody is there to approve
    them). That is not a failure: say which tools, and keep the task open for the next prompt."""
    denials = event.get('permission_denials') if isinstance(event, dict) and event.get('type') == 'result' else None
    if not denials or not isinstance(denials, list):
        return ''
    names = []
    for d in denials:
        name = d.get('tool_name') if isinstance(d, dict) else None
        if isinstance(name, str) and name and name not in names:
            names.append(name[:40])
    which = '、'.join(names[:5]) if names else '部分操作'
    return f'{which} 需要授权，已被拒绝（面板不会自动批准）；回复照常保存，可继续对话或在本机处理'


LINGER_GRACE = 5  # seconds after the turn's end event before a still-running agent counts as lingering
LINGER_NOTE = ('本轮已完成，但 Agent 留下了仍在运行的后台进程（如开发服务器），面板没有结束它。'
               '发送下一条 prompt 或停止任务时会一并关掉它；需要长期运行的服务，请让 agent 用 nohup 单独启动。')


def without_linger_note(error):
    return (error or '').replace(LINGER_NOTE, '').strip()


def turn_ended(agent, event):
    """The agent's own end-of-turn event. Claude Code then keeps running until its background tasks exit."""
    return isinstance(event, dict) and event.get('type') in (('turn.completed', 'turn.failed') if agent == 'codex' else ('result',))


@contextlib.contextmanager
def task_lock(tid, project=False, supervisor=False):
    if len(tid) != 32 or any(c not in '0123456789abcdef' for c in tid):
        raise ValueError('无效任务编号')
    with open(root() / (('supervisor-' if supervisor else 'project-' if project else '') + tid + '.lock'), 'a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
            return
        yield f


def supervised(project):
    with task_lock(project, supervisor=True) as mine:
        return mine is None


def group_alive(pgid):
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):  # gone, only unreaped members left, or not ours
        return False
    return True


def keep_unsent(c, tid):
    """A prompt that was accepted but never reached an agent: show it instead of losing it, along with the
    reply that accepting it cleared."""
    row = c.execute("SELECT prompt FROM commands WHERE task=? AND state='queued' AND prompt!='' ORDER BY created DESC LIMIT 1",
                    (tid,)).fetchone()
    if row:
        last = c.execute('SELECT reply FROM leftovers WHERE task=?', (tid,)).fetchone()
        text = '这条 prompt 没有执行，原文如下：\n\n' + row['prompt']
        if last and last['reply']:
            text += '\n\n上一轮的回复：\n\n' + last['reply']
        c.execute('UPDATE tasks SET reply=? WHERE id=?', (text, tid))


ORPHAN_GRACE = 30  # seconds; Codex's own end-of-turn helper keeps the locks about 4s after each turn
_orphans = {}  # task -> when its locks were first seen held with no worker


def orphaned(tid, project):
    """Something has kept this work's locks for a while and no worker is looking after it: the agent
    inherits the task and project locks, never the supervisor lock."""
    with task_lock(project, supervisor=True) as mine:
        if mine is not None:
            with task_lock(project, project=True) as project_lock, task_lock(tid) as lock:
                if project_lock is None or lock is None:
                    return time.monotonic() - _orphans.setdefault(tid, time.monotonic()) >= ORPHAN_GRACE
    _orphans.pop(tid, None)
    return False


EVENT_LIMIT = 4 * 1024 * 1024


def compact_event(line, stream):
    """Drain one oversized JSONL record, retaining structure and short metadata strings."""
    result = bytearray()
    start = None
    escaped = False
    # Find unescaped quotes even when an escape sequence straddles two reads.
    while line:
        if escaped:
            result.extend(line[:1])
            line = line[1:]
            escaped = False
        pos = 0
        for match in re.finditer(rb'\\.|\\$|"', line, re.DOTALL):
            if match[0] != b'"':
                escaped = match[0] == b'\\'
                continue
            if start is None:
                result.extend(line[pos:match.end()])
                start = len(result)
            else:
                result.extend(line[pos:match.start()])
                # Thousands of short strings add up too: past half the limit only ids and flags are kept.
                if len(result) - start > (1024 if start < EVENT_LIMIT // 2 else 64):
                    del result[start:]
                    result.extend(b'[omitted]')
                result.extend(b'"')
                start = None
            pos = match.end()
        result.extend(line[pos:])
        if start is not None and len(result) - start > 1024:
            del result[start + 1025:]
        if len(result) > EVENT_LIMIT:
            while line and not line.endswith(b'\n'):
                line = stream.readline(EVENT_LIMIT)
            return b''
        if line.endswith(b'\n'):
            break
        line = stream.readline(EVENT_LIMIT)
    return result


def terminate_group(process):
    """Bound cleanup even if the leader exits before its children."""
    def reap_leader():
        try:
            process.wait(timeout=1)
            return True
        except subprocess.TimeoutExpired:
            return False

    # macOS answers PermissionError for a group whose members have exited but aren't reaped yet: keep
    # checking until the deadline instead of taking it as "can't tell".
    for sig, grace in ((signal.SIGTERM, 3), (signal.SIGKILL, 1)):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            return reap_leader()
        except PermissionError:
            pass
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            process.poll()  # reap the leader before checking the group
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                return reap_leader()
            except PermissionError:
                pass
            time.sleep(.05)
    return False


def finish_readers(readers, timeout):
    # A descendant outside our group may still hold a writer. Closing a buffered
    # pipe from here would wait indefinitely for the reader's internal lock.
    deadline = time.monotonic() + timeout
    for reader in readers:
        reader.join(max(0, deadline - time.monotonic()))
    return all(not reader.is_alive() for reader in readers)


def worker(tid, argv_factory=agent_argv):
    with db() as c:
        project = task_row(c, tid)['project']
    with task_lock(project, supervisor=True) as mine, task_lock(project, project=True) as project_lock:
        if mine is not None and project_lock is not None:
            _worker(tid, argv_factory, project_lock)


def _worker(tid, argv_factory, project_lock):
    with task_lock(tid) as lock:
        if lock is None:
            return
        with db() as c:
            task = task_row(c, tid)
            left = c.execute('SELECT pgid FROM leftovers WHERE task=?', (tid,)).fetchone()
            alive = bool(left and left['pgid'] and group_alive(left['pgid']))
            if left and not alive:  # all of it is gone, after a reboot, say
                c.execute('DELETE FROM leftovers WHERE task=?', (tid,))
                c.execute('UPDATE tasks SET error=? WHERE id=?', (without_linger_note(task['error']), tid))
            if alive or task['state'] in ('running', 'stopping'):
                keep_unsent(c, tid)
                c.execute("UPDATE tasks SET state='uncertain',error='监督进程中断，未自动重发；请在本机检查',version=version+1 WHERE id=?", (tid,))
                c.execute("UPDATE commands SET state='uncertain',prompt='' WHERE task=? AND state IN ('running','accepted','queued')", (tid,))
                return
            if task['state'] != 'queued' or task['cancel']:
                return
            command = c.execute("SELECT * FROM commands WHERE task=? AND state='queued' ORDER BY created LIMIT 1", (tid,)).fetchone()
            if command is None:
                return
            command = dict(command)
            started = time.time()
            c.execute('INSERT OR REPLACE INTO activity(task,started,heartbeat,event_at,progress) VALUES(?,?,?,?,?)',
                      (tid, started, started, None, '正在启动 Agent'))
            c.execute("UPDATE tasks SET state='running',updated=?,version=version+1 WHERE id=?", (time.time(), tid))
            c.execute("UPDATE commands SET state='running' WHERE id=?", (command['id'],))
        reply, error, note, sid = '', '', '', task['session'] or ''
        output_omitted = False
        process = None
        cancelled = False
        ended_group = False
        uncertain = False
        lingering = False
        ended = threading.Event()
        readers = ()
        try:
            prompt = (where_note() + command['prompt']).encode()
            # Child inherits the lock: a surviving orphan blocks another writer in this project.
            process = subprocess.Popen(argv_factory(task), cwd=task['path'], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       start_new_session=True, pass_fds=(lock.fileno(), project_lock.fileno()))
            def read_output():
                nonlocal reply, error, note, sid, output_omitted
                while True:
                    line = process.stdout.readline(EVENT_LIMIT + 1)
                    if not line:
                        break
                    if len(line) > EVENT_LIMIT:
                        line = compact_event(line, process.stdout)
                        output_omitted = True
                    try:
                        event = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if task['agent'] == 'claude' and isinstance(event, dict) and event.get('type') == 'rate_limit_event':
                        save_claude_limit(event.get('rate_limit_info'))
                    if ended.is_set():
                        continue
                    with contextlib.suppress(Exception):  # progress is a courtesy; never lose the result over it
                        progress = progress_event(task['agent'], event)
                        if progress:
                            with db() as c:
                                c.execute('UPDATE activity SET progress=?,event_at=? WHERE task=?', (progress, time.time(), tid))
                    new_sid, text, failure = parse_event(task['agent'], event)
                    if new_sid:
                        sid = new_sid[:200]
                        with db() as c:
                            c.execute('UPDATE tasks SET session=? WHERE id=?', (sid, tid))
                    if text:
                        reply = text if len(text) <= 3000 else text[:1500] + '\n…\n' + text[-1500:]
                    if failure:
                        error = failure
                    if turn_ended(task['agent'], event):
                        ended.set()
                    if task['agent'] == 'claude':
                        note = denial_note(event) or note
            err = bytearray()

            def read_errors():  # drained so the agent never blocks on a full pipe; only the end is kept
                for chunk in iter(lambda: process.stderr.read(4096), b''):
                    err.extend(chunk)
                    del err[:-4096]
            def drain(pipe, read):
                nonlocal error
                with pipe:
                    try:
                        read()
                    except Exception as exc:  # an unread failure must not look like success
                        error = '无法解析 Agent 输出：' + type(exc).__name__ + '；请在本机检查'
                        for _ in iter(lambda: pipe.read(65536), b''):
                            pass

            def feed():  # an agent that never reads its input must not keep us from stopping it
                with contextlib.suppress(OSError):
                    process.stdin.write(prompt)
                with contextlib.suppress(OSError):
                    process.stdin.close()

            reader = threading.Thread(target=drain, args=(process.stdout, read_output), daemon=True)
            reader.start()
            err_reader = threading.Thread(target=drain, args=(process.stderr, read_errors), daemon=True)
            err_reader.start()
            readers = (reader, err_reader)
            threading.Thread(target=feed, daemon=True).start()
            last_heartbeat = 0
            ended_seen = None
            while process.poll() is None:
                with db() as c:
                    cancelled = bool(task_row(c, tid)['cancel'])
                    if time.monotonic() - last_heartbeat >= 2:
                        c.execute('UPDATE activity SET heartbeat=? WHERE task=?', (time.time(), tid))
                        last_heartbeat = time.monotonic()
                if cancelled:
                    uncertain = not terminate_group(process)
                    ended_group = True
                    break
                if ended.is_set():
                    # The turn is over but the agent waits on something it started (a dev server).
                    ended_seen = ended_seen or time.monotonic()
                    if time.monotonic() - ended_seen >= LINGER_GRACE:
                        lingering = True
                        break
                time.sleep(.2)
            if not lingering and not finish_readers(readers, 5):
                # The agent left, but something it started still holds its output.
                if ended.is_set() and not cancelled:
                    lingering = True
                else:
                    uncertain = True
            if lingering:
                note = LINGER_NOTE + ('\n' + note if note else '')
            if uncertain:
                error = '无法确认 Agent 子进程已退出，请在本机检查'
            if process.returncode and not cancelled:
                why = stderr_tail(bytes(err))
                error = error or ('Agent 未正常结束' + (f'：{why}' if why else '，请在本机检查登录、权限及 CLI 版本'))
            if output_omitted:
                note = '部分输出记录过大，面板已省略；可继续发送 prompt，请 agent 简短总结。' + ('\n' + note if note else '')
            if not cancelled and (not sid or not reply):
                error = error or '没有收到可恢复的会话及回复，请在本机检查'
        except Exception as exc:
            error = '无法执行 Agent：' + type(exc).__name__ + '；请检查本机安装、登录和项目目录'
            if process and process.poll() is None:
                uncertain = not terminate_group(process)
            if process and readers:
                uncertain = not finish_readers(readers, 2) or uncertain
        while True:
            with db() as c:
                cancelled = cancelled or bool(task_row(c, tid)['cancel'])
                # A stop can land just as the agent exits by itself: what it started is still ours to end.
                if not cancelled or lingering or ended_group or process is None:
                    if lingering:
                        c.execute('INSERT OR REPLACE INTO leftovers VALUES(?,?,?)', (tid, process.pid, reply))
                    card = heuristic_card(task['title'], [{'role': 'assistant', 'text': reply}])
                    if uncertain:
                        state = 'uncertain'
                    elif cancelled:
                        state = 'stopping' if lingering else 'stopped'
                    else:
                        state = 'failed' if error else 'needs_you' if card['decide'] else 'idle'
                    c.execute('UPDATE tasks SET state=?,session=?,reply=?,error=?,updated=?,version=version+1 WHERE id=?',
                              (state, sid, reply, error or note, time.time(), tid))
                    c.execute('UPDATE commands SET state=?,prompt=? WHERE id=?',
                              ('uncertain' if uncertain else 'cancelled' if cancelled else 'failed' if error else 'completed', '', command['id']))
                    if not lingering:
                        c.execute("UPDATE commands SET state=? WHERE task=? AND kind='stop' AND state='accepted'",
                                  ('uncertain' if uncertain else 'completed', tid))
                    break
            ended_group = True
            uncertain = not terminate_group(process)
            uncertain = not finish_readers(readers, 2) or uncertain
            error = '无法确认 Agent 子进程已退出，请在本机检查' if uncertain else ''
        if lingering:
            linger(tid, process, readers)


def linger(tid, process, readers):
    """The turn is recorded; the agent still runs for what it left behind and holds the task's locks.
    Leave it be until the next prompt or a stop needs the task, then end it so a new worker can start."""
    ended_group = False
    cleaned = True
    while process.poll() is None or any(reader.is_alive() for reader in readers):
        with db() as c:
            row = task_row(c, tid)
        if row['cancel'] or row['state'] == 'queued':
            cleaned = terminate_group(process)
            ended_group = True
            break
        time.sleep(.5)
    while True:
        cleaned = finish_readers(readers, 2) and cleaned
        with db() as c:
            row = task_row(c, tid)
            # A stop or a prompt can land just as the agent exits by itself: end the rest of its group first.
            if ended_group or not (row['cancel'] or row['state'] == 'queued'):
                if not cleaned:
                    keep_unsent(c, tid)
                c.execute('DELETE FROM leftovers WHERE task=?', (tid,))
                c.execute('UPDATE tasks SET error=? WHERE id=?', (without_linger_note(row['error']), tid))
                if not cleaned:
                    c.execute("UPDATE tasks SET state='uncertain',error=?,version=version+1,updated=? WHERE id=?",
                              ('无法确认后台进程已退出，未启动下一轮；请在本机检查', time.time(), tid))
                    c.execute("UPDATE commands SET state='uncertain',prompt='' WHERE task=? AND state IN ('queued','accepted')", (tid,))
                elif row['cancel']:
                    c.execute("UPDATE tasks SET state='stopped',version=version+1,updated=? WHERE id=?", (time.time(), tid))
                    c.execute("UPDATE commands SET state='completed' WHERE task=? AND state='accepted'", (tid,))
                return
        cleaned = terminate_group(process)
        ended_group = True


def dispatch():
    with db() as c:
        rows = [tuple(r) for r in c.execute("""SELECT id,project FROM tasks WHERE state IN ('queued','running','stopping')
            OR (state NOT IN ('uncertain','stopped') AND id IN (SELECT task FROM leftovers))""")]
    for tid, project in rows:
        if orphaned(tid, project):
            with db() as c:
                keep_unsent(c, tid)
                c.execute("UPDATE tasks SET state='uncertain',error=?,version=version+1,updated=? WHERE id=?",
                          ('监督进程已中断，但仍有进程占用这个项目，未启动下一轮；请在本机结束它', time.time(), tid))
                c.execute("UPDATE commands SET state='uncertain',prompt='' WHERE task=? AND state IN ('running','accepted','queued')", (tid,))
            continue
        with task_lock(tid) as lock:
            if lock is None:
                continue
        # Worker claims under its own lock and transaction; duplicate launch is harmless.
        subprocess.Popen([sys.executable, '-m', 'wherewasi.remote', '_worker', tid],
                         cwd=str(Path(__file__).resolve().parent.parent), stdin=subprocess.DEVNULL,
                         env=dict(os.environ, WWI_HOME=str(store.home().resolve())),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def close_task(tid):
    """Local-only recovery after checking the agent; never closes a held process lock."""
    with db() as c:
        project = task_row(c, tid)['project']
    with task_lock(project, supervisor=True) as mine, task_lock(project, project=True) as project_lock, task_lock(tid) as lock:
        if mine is None or project_lock is None or lock is None:
            raise Conflict('仍有进程持有任务或项目锁；请先在本机停止该进程')
        with db() as c:
            c.execute('DELETE FROM leftovers WHERE task=?', (tid,))
            c.execute("UPDATE tasks SET state='stopped',cancel=1,version=version+1,updated=? WHERE id=?", (time.time(), tid))
            c.execute("UPDATE commands SET state='cancelled',prompt='' WHERE task=? AND state IN ('queued','running','uncertain','accepted')", (tid,))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # tokens, prompts and paths never enter access logs

    def send(self, status, body, mime='application/json; charset=utf-8'):
        raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        for k, v in {'Content-Type': mime, 'Content-Length': str(len(raw)), 'Cache-Control': 'no-store',
                     'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
                     'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def authorized(self):
        if self.headers.get('Host') != urlsplit(self.server.origin).netloc:
            self.send(403, {'error': '不允许的 Host'})
            return False
        origin = self.headers.get('Origin')
        if origin and origin != self.server.origin:
            self.send(403, {'error': '不允许的来源'})
            return False
        if self.path.startswith('/api/'):
            value = self.headers.get('Authorization', '')
            if not hmac.compare_digest(value.encode(), ('Bearer ' + self.server.secret).encode()):
                self.send(401, {'error': '请输入本机访问密钥'})
                return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        if self.path == '/api/snapshot':
            self.send(200, snapshot())
        elif self.path in ('/', '/app.js', '/style.css'):
            name, mime = {'/': ('index.html', 'text/html; charset=utf-8'), '/app.js': ('app.js', 'text/javascript; charset=utf-8'), '/style.css': ('style.css', 'text/css; charset=utf-8')}[self.path]
            self.send(200, (Path(__file__).parent / 'web' / name).read_bytes(), mime)
        else:
            self.send(404, {'error': '不存在'})

    def do_POST(self):
        if not self.authorized():
            return
        if self.path not in ('/api/command', '/api/project'):
            self.send(404, {'error': '不存在'})
            return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 40000:
                raise ValueError('请求过大或为空')
            self.connection.settimeout(5)
            data = json.loads(self.rfile.read(size))
            if self.path == '/api/project':
                if not isinstance(data, dict):
                    raise ValueError('需要 JSON 对象')
                result = {'project': create_project(data.get('name'))}
            else:
                result = submit(data)
            self.send(200, result)
        except Conflict as exc:
            self.send(409, {'error': str(exc)})
        except (ValueError, TypeError) as exc:
            self.send(400, {'error': str(exc)})


def serve(port, origin=None):
    if origin and (urlsplit(origin).scheme != 'https' or urlsplit(origin).path or urlsplit(origin).query or urlsplit(origin).fragment or urlsplit(origin).username):
        raise ValueError('--origin 需要 HTTPS 来源，不含路径')
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.origin = origin or f'http://127.0.0.1:{server.server_port}'
    server.secret = token()
    stop = threading.Event()
    def loop():
        while not stop.is_set():
            dispatch()
            stop.wait(3)
    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    print(f'wherewasi: {server.origin}\n访问密钥保存在 {root() / "token"}（不在 URL 中）', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog='wwi remote')
    sub = parser.add_subparsers(dest='action', required=True)
    p = sub.add_parser('add-project'); p.add_argument('name'); p.add_argument('path')
    sub.add_parser('token')
    p = sub.add_parser('serve'); p.add_argument('--port', type=int, default=8765); p.add_argument('--origin')
    p = sub.add_parser('project-root', help='let the panel create new projects in this folder; --off disables it')
    p.add_argument('path', nargs='?'); p.add_argument('--off', action='store_true')
    p = sub.add_parser('_worker'); p.add_argument('task')
    p = sub.add_parser('close-task', help='local recovery; refuses while a process holds the lock'); p.add_argument('task')
    args = parser.parse_args(argv)
    if args.action == 'add-project':
        print(register(args.name, args.path))
    elif args.action == 'project-root':
        if args.off:
            set_project_root(None)
            print('已关闭面板新建项目')
        elif args.path:
            print(f'面板可在 {set_project_root(args.path)} 下新建项目')
        else:
            print(project_root() or '未开启；用 wwi remote project-root 目录 开启')
    elif args.action == 'token':
        print(token())
    elif args.action == '_worker':
        worker(args.task)
    elif args.action == 'close-task':
        close_task(args.task)
        print('任务已关闭')
    else:
        serve(args.port, args.origin)
    return 0


if __name__ == '__main__':
    main()
