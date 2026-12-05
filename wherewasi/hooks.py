"""Hook entry points for Claude Code and Codex, and the background card worker.

Rules for hooks: return fast, print nothing (Claude Code adds UserPromptSubmit
stdout to the prompt), exit 0 no matter what.
"""
from __future__ import annotations

import glob
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import notify, store
from .summarize import summarize
from .text import cap_recent, heuristic_card, read_claude_transcript, strip_codex_context, trunc


def project_name(cwd: str) -> str:
    return Path(cwd).name or cwd if cwd else "?"


def _sync() -> bool:
    return bool(os.environ.get("WWI_SYNC"))


def spawn_worker(key: str, turn: int, do_notify: bool) -> None:
    if _sync():
        work(key, turn, do_notify, delay=0)
        return
    args = [sys.executable, "-m", "wherewasi", "_work", key, str(turn)]
    if do_notify:
        args.append("--notify")
    subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


# ---------------------------------------------------------------- Claude Code

_IDLE_NOTICE = ("idle_prompt",)


def handle_claude(payload: dict) -> None:
    event = payload.get("hook_event_name", "")
    sid = payload.get("session_id") or "unknown"
    key = f"claude:{sid}"
    cwd = payload.get("cwd") or os.getcwd()
    base = {
        "agent": "claude",
        "session_id": sid,
        "cwd": cwd,
        "project": project_name(cwd),
        "transcript_path": payload.get("transcript_path"),
    }
    now = time.time()
    store.append_event({"agent": "claude", "event": event, "key": key})

    if event == "UserPromptSubmit":
        prompt = (payload.get("prompt") or "").strip()
        store.update_session(
            key,
            {**base, "status": "working", "status_since": now, "waiting_reason": "", "last_user": trunc(prompt, 300)},
            defaults={"goal": trunc(prompt, 300)},
            incr_turn=True,
        )
    elif event == "Stop":
        sess = store.update_session(key, {**base, "status": "idle", "status_since": now, "waiting_reason": ""})
        spawn_worker(key, sess["turn"], do_notify=True)
    elif event == "Notification":
        ntype = payload.get("notification_type") or ""
        message = payload.get("message") or ""
        current = store.get_session(key) or {}
        is_idle_nag = ntype in _IDLE_NOTICE or "waiting for your input" in message.lower()
        if is_idle_nag and current.get("status") in ("idle", "needs_you"):
            return  # already told the user at Stop
        sess = store.update_session(
            key, {**base, "status": "needs_you", "status_since": now, "waiting_reason": trunc(message, 200)}
        )
        notify.for_session(sess)


# ---------------------------------------------------------------- Codex

def find_codex_rollout(thread_id: str):
    if not thread_id:
        return None
    root = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex")) / "sessions"
    hits = glob.glob(str(root / "*" / "*" / "*" / f"*{thread_id}*.jsonl"))
    return max(hits, key=os.path.getmtime) if hits else None


def handle_codex(payload: dict) -> None:
    if payload.get("type") != "agent-turn-complete":
        return
    tid = payload.get("thread-id") or payload.get("thread_id") or "unknown"
    key = f"codex:{tid}"
    cwd = payload.get("cwd") or os.getcwd()
    inputs = [strip_codex_context(m) for m in (payload.get("input-messages") or []) if isinstance(m, str)]
    inputs = [m for m in inputs if m]
    user_text = inputs[-1] if inputs else ""
    asst = (payload.get("last-assistant-message") or "").strip()
    store.append_event({"agent": "codex", "event": "agent-turn-complete", "key": key})

    current = store.get_session(key) or {}
    recent = list(current.get("recent") or [])
    if user_text:
        recent.append({"role": "user", "text": user_text})
    if asst:
        recent.append({"role": "assistant", "text": asst})
    fields = {
        "agent": "codex",
        "session_id": tid,
        "cwd": cwd,
        "project": project_name(cwd),
        "status": "idle",
        "status_since": time.time(),
        "waiting_reason": "",
        "last_user": trunc(user_text, 300),
        "recent": cap_recent(recent),
    }
    if not current.get("rollout_path"):
        fields["rollout_path"] = find_codex_rollout(tid)
    sess = store.update_session(key, fields, defaults={"goal": trunc(user_text, 300)}, incr_turn=True)
    spawn_worker(key, sess["turn"], do_notify=True)


def chain(argv) -> None:
    """Run a previously configured Codex notify command after ours."""
    if "--chain" not in argv or len(argv) < 2:
        return
    i = argv.index("--chain")
    cmd = argv[i + 1 : -1]
    if cmd:
        subprocess.Popen(cmd + [argv[-1]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)


# ---------------------------------------------------------------- worker

def work(key: str, turn: int, do_notify: bool, delay: float = 0.8) -> None:
    """Build the card for one finished turn: heuristic first (fast), then a model card."""
    sess = store.get_session(key)
    if not sess or sess.get("turn", 0) != turn:
        return
    recent = sess.get("recent") or []
    goal = sess.get("goal") or ""
    defaults = {}
    if sess.get("agent") == "claude" and sess.get("transcript_path"):
        time.sleep(delay)  # let Claude Code flush the last message to the transcript
        first_user, recent = read_claude_transcript(sess["transcript_path"])
        goal = goal or trunc(first_user, 300)
        defaults["goal"] = trunc(first_user, 300)

    card = heuristic_card(goal, recent)
    status = "needs_you" if card["decide"] else "idle"
    sess = store.update_session(
        key, {"recent": recent, "card": card, "card_source": "heuristic", "status": status},
        defaults=defaults, if_turn=turn,
    )
    if sess is None:
        return
    if do_notify:
        notify.for_session(sess)

    try:
        llm_card, source = summarize(goal, recent)
    except Exception:
        store.log_error(f"summarize {key}")
        return
    if llm_card:
        llm_card["goal"] = llm_card.get("goal") or card["goal"]
        status = "needs_you" if llm_card.get("decide") else "idle"
        store.update_session(key, {"card": llm_card, "card_source": source, "status": status}, if_turn=turn)


# ---------------------------------------------------------------- entry

def run_hook(agent: str, argv) -> int:
    if os.environ.get("WWI_INTERNAL"):
        return 0
    try:
        if agent == "claude":
            raw = sys.stdin.read()
            handle_claude(json.loads(raw) if raw.strip() else {})
        elif agent == "codex":
            try:
                handle_codex(json.loads(argv[-1]) if argv else {})
            finally:
                chain(argv)
    except Exception:
        store.log_error(f"hook {agent}")
    return 0
