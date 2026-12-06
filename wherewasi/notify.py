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

from . import focus, i18n, store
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


def send(title: str, body: str, key: str = "", subtitle: str = "") -> None:
    try:
        title, body, subtitle = trunc(title, 80), trunc(body, 180), trunc(subtitle, SUBTITLE_MAX + 20)
        tn = _terminal_notifier() if sys.platform == "darwin" else None
        if tn:
            # a leading - or [ is read as an option by terminal-notifier
            safe = (lambda s: "\u200b" + s if s and s[0] in "-[" else s)
            cmd = [tn, "-title", safe(title), "-message", safe(body) or " ", "-sound", "Glass"]
            if subtitle:
                cmd += ["-subtitle", safe(subtitle)]
            if key:
                cmd += ["-group", key] + click_action(key)
        elif sys.platform == "darwin":
            extra = f' subtitle "{_esc(subtitle)}"' if subtitle else ""
            script = f'display notification "{_esc(body)}" with title "{_esc(title)}"{extra} sound name "Glass"'
            cmd = ["osascript", "-e", script]
        elif shutil.which("notify-send"):
            cmd = ["notify-send", "--", f"{title} · {subtitle}" if subtitle else title, body]
        else:
            return
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        store.log_error("notify")


AGENT_NAMES = {"claude": "Claude", "codex": "Codex"}
SUBTITLE_MAX = 60  # display columns; a long project name gives way, never its tag


def headline(sess: dict):
    """(title, subtitle) of a desktop notification: "Codex 在等你" over "stock_tracking feat-x".
    The status word is in the conversation's language when it has Chinese, else in wherewasi's (`lang`)."""
    card = sess.get("card") or {}
    zh = has_cjk(" ".join(str(v) for v in card.values()) + (sess.get("goal") or ""))
    words = i18n.STATUS["zh" if zh else i18n.lang()]
    status = sess.get("status")
    word = words.get(status) or words["idle"]
    agent = sess.get("agent") or "?"
    name = AGENT_NAMES.get(agent, agent)
    title = f"{name} {word}" if zh or i18n.lang() == "zh" else f"{name} · {word.lower()}"
    return title, project_label(sess)


def project_label(sess: dict) -> str:
    """The project, with the tag `wwi ls` would give it when other open sessions share the project."""
    project = sess.get("project") or "?"
    try:
        from . import cli  # late: cli imports this module
        rows = [("", s) for s in store.load_sessions().values()
                if s.get("project") == sess.get("project") and s.get("status") != "ended"
                and s.get("key") != sess.get("key")]
        rows.append(("", sess))
        return cli.join_tag(project, cli.project_tags(rows).get(sess.get("key"), ""), SUBTITLE_MAX)
    except Exception:
        store.log_error("notify label")
        return trunc(project, SUBTITLE_MAX)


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
        title, subtitle = headline(sess)
        body = card.get("decide") or sess.get("waiting_reason") or card.get("done") or "finished a turn"
        send(title, body, sess.get("key", ""), subtitle)
    if "ntfy" in backends and cfg.get("ntfy_topic"):
        if in_hook and not os.environ.get("WWI_SYNC"):
            push_later(sess.get("key", ""))
        else:
            push_session(sess, cfg)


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
    line = f"{sess.get('project', '?')} · {sess.get('agent', '?')} {i18n.phrase(status)}"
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
