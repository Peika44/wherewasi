"""Desktop notifications (macOS osascript, Linux notify-send). Never blocks, never raises."""
from __future__ import annotations

import shutil
import subprocess
import sys

from . import store
from .text import trunc


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def send(title: str, body: str) -> None:
    try:
        title, body = trunc(title, 80), trunc(body, 180)
        if sys.platform == "darwin":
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
    send(title, body)
