"""How much of the Claude and Codex usage limits is left, for the Mac app's terminal page."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import sys
import time

from . import remote
from .install import claude_settings_path

CLAUDE_FILE = 'claude-windows.json'


def save_claude(status):
    """Claude Code gives its status line command the current limits. Keep those numbers, nothing else it says."""
    found = status.get('rate_limits') if isinstance(status, dict) else None
    if not isinstance(found, dict):
        return
    def window(name):  # over the limit is nothing left, not an unknown window
        w = found.get(name)
        used = w.get('used_percentage') if isinstance(w, dict) else None
        return dict(w, used_percentage=min(used, 100)) if isinstance(used, (int, float)) else None
    windows = remote.codex_windows({'primary': window('five_hour'), 'secondary': window('seven_day')},
                                   used='used_percentage')
    if windows:
        remote.save_json(CLAUDE_FILE, dict(windows, at=time.time()))


def claude_settings():
    """Settings for a Claude started in the app, so it reports its limits. "" if you have a status line of your own."""
    try:
        if json.loads(claude_settings_path().read_text('utf-8')).get('statusLine'):
            return ''
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError):
        return ''
    source = str(Path(__file__).resolve().parents[1])
    # `python -m` imports from the current folder first: never run a project's own json.py or wherewasi/.
    command = f'cd / && PYTHONPATH={shlex.quote(source)} {shlex.quote(sys.executable)} -m wherewasi.desktop claude-status'
    return json.dumps({'statusLine': {'type': 'command', 'command': command}})


def _claude():
    try:
        saved = json.loads((remote.root() / CLAUDE_FILE).read_text())
        windows = remote.codex_windows(saved)
        return dict(windows, at=float(saved['at'])) if windows else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _age(at, now):
    minutes = int((now - at) / 60)
    if minutes < 10:
        return []
    return [f'{minutes} 分钟前' if minutes < 60 else f'{minutes // 60} 小时前' if minutes < 1440 else f'{minutes // 1440} 天前']


def _clock(resets, now):
    try:
        return time.strftime('%H:%M' if resets - now < 86400 else '%m-%d %H:%M', time.localtime(resets))
    except (OverflowError, ValueError, OSError):  # not a real time: say nothing about it
        return ''


def describe(limit, now=None):
    """One line: what is left of each window, and when a nearly spent one resets. low: under 20% left."""
    now = time.time() if now is None else now
    if limit.get('blocked'):
        text = '额度已用完' + (f"，{limit['until']} 恢复" if limit.get('until') else '')
        return dict(text=' · '.join([text] + _age(limit['at'], now)), low=True)
    parts, low = [], False
    for key, fallback in (('primary', '5 小时'), ('secondary', '本周')):
        window = limit.get(key)
        if not window:
            continue
        name = {300: '5 小时', 10080: '本周'}.get(window.get('window_minutes'), fallback)
        resets = window.get('resets_at')
        if resets and resets <= now:
            parts.append(f'{name}额度已重置')
            continue
        left = int(100 - window['used_percent'])  # round down: never "1% left" when it is less
        text = f'{name}剩 {left}%'
        if left < 20:
            low = True
            clock = _clock(resets, now) if resets else ''
            if clock:
                text += f'（{clock} 重置）'
        parts.append(text)
    return dict(text=' · '.join(parts + _age(limit['at'], now)), low=low)


def snapshot(live=True):
    """live: ask Codex now (about a second). Without it, only what is already on this machine."""
    if live:
        path = [str(Path.home() / '.local/bin'), '/opt/homebrew/bin', '/usr/local/bin', os.environ.get('PATH', '')]
        os.environ['PATH'] = os.pathsep.join(path)  # an app opened from the Dock has a short PATH
        reading = remote.read_codex_live(8)
        if reading:
            remote.save_json('codex-live.json', reading)
    claude, codex = _claude(), remote.codex_status(refresh=False)
    return dict(claude=describe(claude) if claude else dict(text='在这里对话一次后显示剩余额度', low=False),
                codex=describe(codex) if codex else dict(text='暂时读不到剩余额度', low=False),
                claudeSettings=claude_settings())
