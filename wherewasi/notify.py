"""Desktop notifications. Never blocks, never raises.

macOS: terminal-notifier if it's installed (clicking the notification jumps to the agent's terminal),
otherwise osascript (clicking it does nothing useful). Linux: notify-send.
"""
from __future__ import annotations

import shlex
import shutil
import subprocess
import sys

from . import focus, store
from .text import trunc


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _terminal_notifier():
    return shutil.which("terminal-notifier", path=focus.search_path())


def click_action(key: str) -> list:
    """What clicking the notification does: open the wwi:// link if its handler is installed, else run wwi go."""
    if (store.home() / "links-installed").exists():
        return ["-open", focus.url_for(key)]
    cmd = " ".join(shlex.quote(a) for a in [sys.executable, "-m", "wherewasi", "go", key])
    return ["-execute", cmd]


def send(title: str, body: str, key: str = "") -> None:
    try:
        title, body = trunc(title, 80), trunc(body, 180)
        tn = _terminal_notifier() if sys.platform == "darwin" else None
        if tn:
            # a leading - or [ is read as an option by terminal-notifier
            safe = (lambda s: "\u200b" + s if s and s[0] in "-[" else s)
            cmd = [tn, "-title", safe(title), "-message", safe(body) or " ", "-sound", "Glass"]
            if key:
                cmd += ["-group", key] + click_action(key)
        elif sys.platform == "darwin":
            script = f'display notification "{_esc(body)}" with title "{_esc(title)}" sound name "Glass"'
            cmd = ["osascript", "-e", script]
        elif shutil.which("notify-send"):
            cmd = ["notify-send", title, body]
        else:
            return
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        store.log_error("notify")


def for_session(sess: dict) -> None:
    mode = store.load_config().get("notify", "all")
    status = sess.get("status")
    if mode == "off" or (mode == "needs_you" and status != "needs_you"):
        return
    card = sess.get("card") or {}
    label = "needs you" if status == "needs_you" else "your turn"
    title = f"{sess.get('project', '?')} · {sess.get('agent', '?')} {label}"
    body = card.get("decide") or sess.get("waiting_reason") or card.get("done") or "finished a turn"
    send(title, body, sess.get("key", ""))
