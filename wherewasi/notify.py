"""Notifications. Never blocks a hook, never raises.

Backends (config `notify_backends`, default ["desktop"]):
- desktop: macOS terminal-notifier if it's installed (clicking the notification jumps to the agent's
  terminal), otherwise osascript (clicking it does nothing useful). Linux: notify-send.
- ntfy: a push to your phone through an ntfy server (`wwi phone setup`). By default it says only
  "project · agent needs you": ntfy.sh is a public server and a card can be private (a health question,
  say). `ntfy_detail: "full"` sends the question too.
"""
from __future__ import annotations

import base64
import os
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request

from . import focus, store
from .text import has_cjk, trunc

PUSH_GAP = 60  # seconds between two pushes for one session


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


def for_session(sess: dict, in_hook: bool = False) -> None:
    """Tell every configured backend. in_hook: we're inside an agent's hook, so nothing may wait on the network."""
    cfg = store.load_config()
    mode = cfg.get("notify", "all")
    status = sess.get("status")
    if mode == "off" or (mode == "needs_you" and status != "needs_you"):
        return
    backends = cfg.get("notify_backends") or ["desktop"]
    if "desktop" in backends:
        card = sess.get("card") or {}
        label = "needs you" if status == "needs_you" else "your turn"
        title = f"{sess.get('project', '?')} · {sess.get('agent', '?')} {label}"
        body = card.get("decide") or sess.get("waiting_reason") or card.get("done") or "finished a turn"
        send(title, body, sess.get("key", ""))
    if "ntfy" in backends and cfg.get("ntfy_topic"):
        if in_hook and not os.environ.get("WWI_SYNC"):
            push_later(sess.get("key", ""))
        else:
            push_session(sess, cfg)


def broadcast(line: str, priority: str = "default", tags=()) -> None:
    """One message that isn't about a single session (a usage limit, say) to every backend.
    It names projects only, so it's the same in ntfy's minimal and full modes."""
    try:
        cfg = store.load_config()
        if cfg.get("notify", "all") == "off":
            return
        backends = cfg.get("notify_backends") or ["desktop"]
        if "desktop" in backends:
            send("wherewasi", line)
        if "ntfy" in backends and cfg.get("ntfy_topic"):
            ntfy_post(cfg, "wherewasi", line, priority, list(tags))
    except Exception:
        store.log_error("broadcast")


# ---------------------------------------------------------------- ntfy

def push_later(key: str) -> None:
    """Send the push from a detached process, so the hook returns at once."""
    try:
        subprocess.Popen([sys.executable, "-m", "wherewasi", "_push", key], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except Exception:
        store.log_error("push spawn")


def push_message(sess: dict, detail: str = "minimal"):
    """(title, body). minimal never includes anything the agent or you wrote."""
    card = sess.get("card") or {}
    status = sess.get("status")
    zh = has_cjk(" ".join(str(v) for v in card.values()) + (sess.get("goal") or ""))
    if status == "needs_you":
        label = "在等你" if zh else "needs you"
    else:
        label = "轮到你了" if zh else "your turn"
    line = f"{sess.get('project', '?')} · {sess.get('agent', '?')} {label}"
    if detail != "full":
        return "wherewasi", line
    body = card.get("decide") or sess.get("waiting_reason") or card.get("done") or line
    opts = card.get("options") or []
    if card.get("decide") and opts:
        body += "\n" + "\n".join(f"{i}) {o}" for i, o in enumerate(opts, 1))
    return line, body[:2000]


def _header(value: str) -> str:
    """HTTP headers are latin-1: send anything else as an RFC 2047 word, which ntfy decodes."""
    try:
        value.encode("ascii")
        return value
    except UnicodeEncodeError:
        return "=?UTF-8?B?" + base64.b64encode(value.encode("utf-8")).decode("ascii") + "?="


def ntfy_post(cfg: dict, title: str, body: str, priority: str = "default", tags=()):
    """POST one message. Returns None when it was accepted, else what went wrong (also written to error.log)."""
    try:
        url = cfg.get("ntfy_server", "https://ntfy.sh").rstrip("/") + "/" + cfg["ntfy_topic"]
        headers = {"Title": _header(title), "Priority": priority}
        if tags:
            headers["Tags"] = ",".join(tags)
        if cfg.get("ntfy_token"):
            headers["Authorization"] = f"Bearer {cfg['ntfy_token']}"
        req = urllib.request.Request(url, data=body.encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            resp.read()
        return None
    except Exception as e:
        store.log_error("ntfy")
        return f"{type(e).__name__}: {e}"


def push_session(sess: dict, cfg=None) -> bool:
    """Push one session's state, once per change and at most every PUSH_GAP seconds. True if it was sent."""
    try:
        cfg = cfg or store.load_config()
        if not sess or not cfg.get("ntfy_topic"):
            return False
        status = sess.get("status")
        if status not in ("needs_you", "idle"):
            return False
        decide = (sess.get("card") or {}).get("decide") or sess.get("waiting_reason") or ""
        if not store.claim_push(sess["key"], f"{status}|{decide}", time.time(), PUSH_GAP):
            return False
        title, body = push_message(sess, cfg.get("ntfy_detail", "minimal"))
        priority = "high" if status == "needs_you" else "default"
        tags = ["warning" if status == "needs_you" else "white_check_mark", str(sess.get("agent") or "agent")]
        return ntfy_post(cfg, title, body, priority, tags) is None
    except Exception:
        store.log_error("push")
        return False
