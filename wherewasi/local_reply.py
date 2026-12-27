"""Resume an existing local CLI conversation. No terminal keystrokes or shell commands."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time

from . import cli, semantics, store
from .text import cap_recent, heuristic_card, strip_wrappers, trunc


def unavailable(sess, state):
    if sess.get('app'):
        return '桌面应用会话，请在原应用中回复。'
    if state == 'working':
        return '正在处理，完成后可以继续发送。'
    if state not in ('idle', 'needs_you'):
        return '这条会话已结束。'
    if sess.get('waiting_kind') or sess.get('waiting_reason'):
        return '需要在原窗口确认，暂不能从这里发送。'
    sid, agent = sess.get('session_id', ''), sess.get('agent')
    if (agent not in ('claude', 'codex') or not isinstance(sid, str) or
            not re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', sid) or
            sess.get('key') != f'{agent}:{sid}' or semantics.auxiliary_reason(sess)):
        return '无法确认本机 CLI 会话，请回原窗口。'
    cwd = sess.get('cwd') or ''
    if not os.path.isabs(cwd) or not os.path.isdir(cwd):
        return '原项目目录不可用。'
    path = sess.get('transcript_path' if agent == 'claude' else 'rollout_path')
    if not path or not os.path.isfile(path):
        return '本机找不到原会话记录。'
    return ''


def _executable(sess, env):
    agent = sess['agent']
    if agent == 'codex':
        # Prefer the managed runtime only for threads written by that release.
        # Never execute a path supplied by a transcript.
        managed = Path(env.get('CODEX_HOME') or Path.home() / '.codex') / 'packages/app-server-daemon/current'
        try:
            with open(sess['rollout_path'], 'rb') as log:
                meta = json.loads(log.readline(1024 * 1024))
            info = meta.get('payload') if isinstance(meta, dict) else None
            version = info.get('cli_version') if isinstance(info, dict) else None
            binary = managed / 'bin/codex'
            if (version and info.get('id') == sess['session_id'] and
                    managed.resolve().name.startswith(str(version) + '-') and
                    binary.is_file() and os.access(binary, os.X_OK)):
                return str(binary.resolve())
        except (KeyError, OSError, ValueError):
            pass
    return shutil.which(agent, path=env['PATH'])


def _problem(detail, code, stage):
    # Diagnostics may include the prompt, command output, or credentials. Surface
    # only known categories and the exit code, never raw subprocess logs.
    detail = detail.lower()
    reasons = (
        (('already has an active writer', 'thread-store conflict'), '原窗口持有会话，请在原窗口继续'),
        (('already in use', 'already active', 'already running', 'thread is busy', 'locked by'), '原会话正在使用，请等本轮完成'),
        (('not logged in', 'unauthorized', '401 ', 'login required', 'authentication failed', 'invalid api key'), '登录已失效，请在原客户端重新登录'),
        (('rate limit', 'usage limit', 'quota', '429 '), '使用额度或请求频率已达上限'),
        (('not inside a trusted', 'untrusted', 'not a git repository'), '原目录未受信任或不是 Git 仓库'),
        (('no conversation found', 'no rollout found', 'session not found', 'thread not found', 'no saved session'), 'CLI 找不到原会话，请核对登录账号和项目'),
        (('permission denied', 'operation not permitted', 'access denied'), '本机权限不足，请检查项目和 CLI 的访问权限'),
        (('unexpected argument', 'unrecognized option', 'unknown option', 'unknown variant'), 'CLI 版本与会话或启动参数不兼容'),
        (('failed to load config', 'error loading config', 'invalid configuration'), 'CLI 配置无法加载'),
        (('connection', 'network', 'timed out', 'disconnected', 'dns error'), '连接中断，请检查网络'),
    )
    cause = next((message for patterns, message in reasons if any(p in detail for p in patterns)), '')
    if not cause:
        cause = '未收到完整回复' if not code else 'CLI 异常退出'
    return ValueError(f'{stage} · {cause}（退出码 {code}）。请先核对原会话。')


def _read_result(agent, sid, output, diagnostics, code):
    output.seek(0)
    confirmed = started = completed = failed = False
    reply = detail = ''
    for line in output:
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(event, dict) or event.get('parent_tool_use_id'):
            continue
        kind = event.get('type')
        if agent == 'claude':
            if kind != 'result':
                continue
            found = event.get('session_id')
            failed = bool(event.get('is_error'))
            reply = event.get('result') or ''
            if failed:
                detail = str(reply)
        else:
            found = event.get('thread_id') if kind == 'thread.started' else None
            if kind == 'turn.started':
                started = True
            elif kind == 'item.completed':
                item = event.get('item')
                if isinstance(item, dict) and item.get('type') == 'agent_message' and item.get('phase') != 'commentary':
                    reply = item.get('text')
            elif kind == 'error':
                # Recoverable disconnects can be followed by a successful completion.
                detail = str(event.get('message') or 'connection')
            elif kind == 'turn.failed':
                detail = str(event.get('error') or detail)
                failed = True
            elif kind == 'turn.completed':
                completed = True
        if found:
            if found != sid:
                raise ValueError('返回的会话 ID 不一致，请在原窗口核对。')
            confirmed = True
    if (not code and confirmed and not failed and isinstance(reply, str) and reply.strip()
            and (agent == 'claude' or completed)):
        return reply
    diagnostics.seek(max(0, diagnostics.tell() - 8192))
    stage = '本轮已启动' if started else '已连接会话' if confirmed else '未确认连接到原会话'
    raise _problem(detail + ' ' + diagnostics.read().decode('utf-8', 'replace'), code, stage)


def _read_thread(path, sid):
    """Ask only for metadata. Never attach to a thread or send the prompt during discovery."""
    from websockets.sync.client import unix_connect

    with unix_connect(str(path), open_timeout=3, close_timeout=1, proxy=None) as ws:
        deadline = time.monotonic() + 5

        def call(number, method, params):
            request = dict(method=method, params=params)
            if number:
                request['id'] = number
            ws.send(json.dumps(request))
            if number:
                while time.monotonic() < deadline:
                    response = json.loads(ws.recv(timeout=max(0, deadline - time.monotonic())))
                    if response.get('id') == number:
                        if 'error' in response:
                            raise RuntimeError('Codex metadata unavailable')
                        return response['result']
                raise TimeoutError

        call(1, 'initialize', {'clientInfo': {'name': 'wherewasi', 'version': '0.1.0'}})
        call(None, 'initialized', {})
        return call(2, 'thread/read', {'threadId': sid, 'includeTurns': False})['thread']


def _codex_route(sess, env):
    # The terminal can retain exclusive write ownership even between turns.
    # Route once, before stdin is sent. Never retry an ambiguous delivery.
    home = Path(env.get('CODEX_HOME') or Path.home() / '.codex')
    path = home / 'app-server-control/app-server-control.sock'
    if not path.is_socket():
        return []
    if path.stat().st_uid != os.getuid():
        raise ValueError('本机 Codex 服务不属于当前用户，未发送。')
    try:
        thread = _read_thread(path, sess['session_id'])
        state = thread['status']['type']
    except ImportError:
        raise ValueError('本机缺少 websockets 依赖，未发送。') from None
    except Exception:
        raise ValueError('无法读取本机 Codex 会话状态，未发送。请检查原窗口。') from None
    if thread.get('id') != sess['session_id']:
        raise ValueError('本机 Codex 会话不匹配，未发送。')
    if state == 'notLoaded':
        return []
    if state != 'idle':
        raise ValueError('原窗口正在处理或等待确认，未发送。请等本轮结束。')
    if thread.get('cwd') and os.path.realpath(thread['cwd']) != os.path.realpath(sess['cwd']):
        raise ValueError('原会话的项目目录已经变化，未发送。')
    return ['--remote', 'unix://' + str(path)]


def run_agent(sess, prompt, lock, timeout=1800):
    env = dict(os.environ, WWI_INTERNAL='1')
    env['PATH'] = os.pathsep.join([str(Path.home() / '.local/bin'), '/opt/homebrew/bin',
                                  '/usr/local/bin', '/usr/bin', '/bin', env.get('PATH', '')])
    agent, sid = sess['agent'], sess['session_id']
    exe = _executable(sess, env)
    if not exe:
        raise ValueError(f'找不到本机 {agent} 命令。')
    # Keep the CLI's own permissions. Never type into a terminal that could be back at a shell.
    args = ([exe, 'exec', 'resume', *_codex_route(sess, env), sid, '--json', '-'] if agent == 'codex' else
            [exe, '-p', '--resume', sid, '--output-format', 'json'])
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as diagnostics:
        with subprocess.Popen(args, cwd=sess['cwd'], env=env, stdin=subprocess.PIPE,
                              stdout=output, stderr=diagnostics, start_new_session=True,
                              pass_fds=(lock.fileno(),)) as process:
            try:
                process.communicate(prompt.encode(), timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                raise ValueError('等待超过 30 分钟，已停止等待。请核对原会话，不要重复发送。')
        return _read_result(agent, sid, output, diagnostics, process.returncode)


def send(key, turn, prompt):
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 6000:
        raise ValueError('请输入 1 到 6000 个字符。')
    if not isinstance(key, str) or type(turn) is not int:
        raise ValueError('请重新打开会话。')
    # Serialize sends across windows and app restarts, but never block the hook store.
    sess = store.get_session(key)
    if not sess:
        raise ValueError('找不到会话。')
    reason = unavailable(sess, cli.live_status(sess))
    if reason:
        raise ValueError(reason)
    with (store.home() / ('reply-' + sess['session_id'] + '.lock')).open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('这条会话已有请求正在处理。')
        current = store.get_session(key)
        if current != sess or sess.get('turn', 0) != turn or unavailable(sess, cli.live_status(sess)):
            raise ValueError('会话已有变化，请查看最新消息再发送。')
        reply = run_agent(sess, prompt, lock)
        recent = cap_recent([*(sess.get('recent') or []), {'role': 'user', 'text': prompt},
                             {'role': 'assistant', 'text': reply}])
        now = time.time()
        card = heuristic_card(prompt, recent)
        updated = store.update_session(key, dict(
            recent=recent, last_user=trunc(prompt, 300), card=card, card_source='heuristic',
            card_turn=turn + 1, status='needs_you' if card['decide'] else 'idle',
            status_since=now, activity_at=now, waiting_kind='', waiting_reason='',
        ), if_turn=turn, incr_turn=True,
            unless=lambda s: s.get('status') != sess.get('status') or s.get('cwd') != sess.get('cwd'))
        if not updated:
            # A shared daemon runs its own notification hooks. A matching turn
            # is already recorded; never append it twice or flag it as a race.
            latest = store.get_session(key) or {}
            # Or its prompt is, and the notification with the reply is on its way.
            pending = latest.get('prompted') and latest.get('last_user') == trunc(strip_wrappers(prompt), 300)
            if latest.get('turn') == turn + 1 and (pending or (latest.get('recent') or [])[-2:] == recent[-2:]):
                return dict(ok=True, message='')
            return dict(ok=True, message='已收到回复，但原会话也有更新，未覆盖新消息。', reply=reply)
        return dict(ok=True, message='')
