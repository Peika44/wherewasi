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

from . import cli, remote, semantics, store
from .text import cap_recent, heuristic_card, trunc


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


def run_agent(sess, prompt, lock, timeout=1800):
    env = dict(os.environ, WWI_INTERNAL='1')
    env['PATH'] = os.pathsep.join([str(Path.home() / '.local/bin'), '/opt/homebrew/bin',
                                  '/usr/local/bin', '/usr/bin', '/bin', env.get('PATH', '')])
    agent, sid = sess['agent'], sess['session_id']
    exe = shutil.which(agent, path=env['PATH'])
    if not exe:
        raise ValueError(f'找不到本机 {agent} 命令。')
    # Keep the CLI's own permissions. Never type into a terminal that could be back at a shell.
    args = ([exe, 'exec', 'resume', sid, '--json', '-'] if agent == 'codex' else
            [exe, '-p', '--resume', sid, '--output-format', 'json'])
    with tempfile.TemporaryFile() as output:
        with subprocess.Popen(args, cwd=sess['cwd'], env=env, stdin=subprocess.PIPE,
                              stdout=output, stderr=subprocess.DEVNULL, start_new_session=True,
                              pass_fds=(lock.fileno(),)) as process:
            try:
                process.communicate(prompt.encode(), timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                raise ValueError('等待超过 30 分钟，已停止等待。请核对原会话，不要重复发送。')
        output.seek(0)
        confirmed = False
        reply = error = ''
        for line in output:
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(event, dict) or event.get('parent_tool_use_id'):
                continue
            found, text, failure = remote.parse_event(agent, event)
            if found and found != sid:
                raise ValueError('返回的会话 ID 不一致，请在原窗口核对。')
            confirmed = confirmed or found == sid
            reply = text or reply
            error = failure or error
        if process.returncode or not confirmed or error or not reply.strip():
            raise ValueError('未能确认本轮回复。请检查原会话、CLI 登录和权限，不要直接重发。')
        return reply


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
            return dict(ok=True, message='已收到回复，但原会话也有更新，未覆盖新消息。', reply=reply)
        return dict(ok=True, message='')
