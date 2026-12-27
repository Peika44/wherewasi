"""Hook entry points for Claude Code and Codex, and the background card worker.

Rules for hooks: return fast, print nothing (Claude Code adds UserPromptSubmit
stdout to the prompt), exit 0 no matter what.
"""
from __future__ import annotations

import glob
import json
import os
import re
import stat
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

from . import focus, notify, store, semantics
from .summarize import summarize
from .text import cap_recent, heuristic_card, read_claude_transcript, read_codex_rollout, strip_wrappers, trunc


def project_name(cwd: str) -> str:
    return Path(cwd).name or cwd if cwd else "?"


def git_branch(cwd: str) -> str:
    """The branch checked out in the repo cwd is in, from .git/HEAD (no subprocess: hooks must be fast).
    "" outside a repo, on a detached HEAD, or on any error."""
    try:
        d = Path(cwd).resolve()
        for folder in (d, *d.parents):
            git = folder / ".git"
            if git.is_file():  # a worktree or submodule: "gitdir: <path>"
                line = _small_file(git)
                if not line.startswith("gitdir:"):
                    return ""
                git = (folder / line[len("gitdir:"):].strip()).resolve()
            if git.is_dir():
                head = _small_file(git / "HEAD")
                prefix = "ref: refs/heads/"
                branch = head[len(prefix):] if head.startswith(prefix) else ""
                return branch if _BRANCH.fullmatch(branch) else ""
    except Exception:
        pass
    return ""


_BRANCH = re.compile(r"[^\x00-\x20\x7f~^:?*\[\\]{1,200}")  # what git allows, roughly; no control characters


def _small_file(p: Path, limit: int = 4096) -> str:
    """A regular file's text, at most limit bytes: a FIFO or a huge file must not hold up a hook."""
    if not stat.S_ISREG(os.stat(p).st_mode):
        return ""
    with open(p, "rb") as f:
        return f.read(limit).decode("utf-8", "replace").strip()


def _sync() -> bool:
    return bool(os.environ.get("WWI_SYNC"))


def _term():
    """Where the agent runs, so `wwi go` can jump there. None (keep the old value) if nothing was found."""
    if os.environ.get("WWI_NO_TERM"):
        return None
    try:
        return focus.capture() or None
    except Exception:
        return None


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


def idea_text(prompt: str, prefix: str):
    """'++ some idea' -> 'some idea'. Also accepts the full-width ＋＋ a Chinese IME types."""
    prompt = (prompt or "").lstrip()
    if prefix and unicodedata.normalize("NFKC", prompt[: len(prefix)]) == prefix:
        return prompt[len(prefix):].strip()
    return None


def session_context(sess) -> str:
    if not sess:
        return ""
    return trunc(sess.get("last_user") or sess.get("goal") or "", 120)


def capture_idea_from_prompt(key: str, base: dict, prompt: str):
    """If the prompt is an idea, save it and return the hook output that stops it reaching the agent."""
    text = idea_text(prompt, store.load_config().get("idea_prefix", "++"))
    if text is None:
        return None
    if not text:
        return json.dumps({"decision": "block", "reason": "wherewasi: empty idea, nothing saved"})
    idea = store.add_idea(text, base["project"], base["cwd"], session_context(store.get_session(key)), key)
    store.append_event({"agent": base["agent"], "event": "idea", "key": key, "idea": idea["id"]})
    reason = f"💡 #{idea['id']} saved to wherewasi ({base['project']}). Not sent to the agent. `wwi ideas` lists them."
    return json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False)


def claude_app(transcript):
    """"claude" when the Claude desktop app runs this session, "" for a terminal, None if it can't be told."""
    entry = os.environ.get("CLAUDE_CODE_ENTRYPOINT")
    if entry:
        return "claude" if entry == "claude-desktop" else ""
    try:
        with open(transcript, encoding="utf-8", errors="replace") as f:
            return "claude" if '"entrypoint":"claude-desktop"' in f.read(64 * 1024) else ""
    except (OSError, TypeError):
        return None


def handle_claude(payload: dict):
    rollout = codex_hook_rollout(payload)
    if rollout is not None:
        return handle_codex_hook(payload, rollout)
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
        "branch": git_branch(cwd) or None,  # None: not written outside a repo
        "app": claude_app(payload.get("transcript_path")),
    }
    now = time.time()

    if event == "UserPromptSubmit":
        prompt = (payload.get("prompt") or "").strip()
        out = capture_idea_from_prompt(key, base, prompt)
        if out:
            return out
        base["term"] = _term()  # only after the idea check: an idea never touches the session
        store.append_event({"agent": "claude", "event": event, "key": key})
        prompt = strip_wrappers(prompt)
        store.update_session(
            key,
            {**base, "status": "working", "status_since": now, "waiting_reason": "", "last_user": trunc(prompt, 300),
             "ended_at": 0, "card": {}, "waiting_kind": "", "activity_at": now},
            defaults={"goal": trunc(prompt, 300)},
            incr_turn=True,
        )
        return None
    if event == "SessionEnd":
        store.append_event({"agent": "claude", "event": event, "key": key, "reason": payload.get("reason", "")})
        app = base["app"] if base["app"] is not None else (store.get_session(key) or {}).get("app")
        if app and payload.get("reason") != "clear":
            app_unloaded(key, now)
        elif store.get_session(key):  # never create a row just to say it ended
            store.update_session(key, {"status": "ended", "status_since": now, "ended_at": now}, incr_turn=True)
        return None
    base["term"] = _term()
    store.append_event({"agent": "claude", "event": event, "key": key})
    if event == "SessionStart":
        if payload.get("source") == "clear" and base["term"]:
            end_cleared(key, cwd, base["term"], now)
        return None  # the session shows up with its first prompt
    if event == "Stop":
        sess = store.update_session(key, {**base, "status": "idle", "status_since": now, "activity_at": now, "waiting_reason": "", "waiting_kind": ""})
        spawn_worker(key, sess["turn"], do_notify=True)
    elif event == "Notification":
        ntype = payload.get("notification_type") or ""
        message = payload.get("message") or ""
        current = store.get_session(key) or {}
        is_idle_nag = ntype in _IDLE_NOTICE or "waiting for your input" in message.lower()
        if is_idle_nag and current.get("status") in ("idle", "needs_you"):
            return  # already told the user at Stop
        request, _ = semantics.find_question(message)
        if ntype not in semantics.ACTION_NOTICES and not request:
            return  # e.g. auth_success: nothing for you to do, and no reason to touch the card
        # A new wait: bump the turn so a late card worker can't overwrite it, and drop the
        # previous turn's reply so it isn't shown as this turn's progress.
        sess = store.update_session(
            key, {**base, "status": "needs_you", "status_since": now, "activity_at": now,
                  "waiting_reason": trunc(message, 200), "waiting_kind": ntype or "request",
                  "card": {}, "recent": []}, incr_turn=True,
        )
        notify.for_session(sess, in_hook=True)


_SAME_TERM = (("tmux_socket", "tmux_pane"), ("wezterm_pane",), ("kitty_window",), ("iterm",), ("tty",))


def same_terminal(a, b) -> bool:
    """Do two captured terminals name the same tab or pane? The most specific id both have decides."""
    a, b = a or {}, b or {}
    for keys in _SAME_TERM:
        if all(a.get(k) for k in keys) and all(b.get(k) for k in keys):
            return all(a[k] == b[k] for k in keys)
    return False


def end_cleared(key: str, cwd: str, term: dict, now: float) -> None:
    """/clear starts a new session in the same terminal: the earlier one there is over."""
    for old in store.load_sessions().values():
        if (old["key"] != key and old.get("agent") == "claude" and old.get("cwd") == cwd
                and old.get("status") != "ended" and (old.get("created") or 0) < now
                and same_terminal(old.get("term"), term)):
            store.update_session(old["key"], {"status": "ended", "status_since": now, "ended_at": now}, incr_turn=True)


def app_unloaded(key: str, now: float) -> None:
    """A desktop app stopped a conversation's process (idle, or the app quit). The conversation is still there
    to go back to; only a turn that was running is over."""
    sess = store.get_session(key) or {}
    if sess.get("status") == "working":  # say the question went unanswered, not what was answered before it
        recent = list(sess.get("recent") or []) + [{"role": "user", "text": sess.get("last_user") or ""}]
        store.update_session(key, {"status": "idle", "status_since": now, "recent": recent, "card_turn": sess.get("turn", 0)},
                             if_turn=sess.get("turn", 0))


# ---------------------------------------------------------------- Codex

_UUID7 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def codex_hook_rollout(payload: dict):
    """Codex can run Claude Code's hooks too (it imports them into ~/.codex/hooks.json). None: a real Claude
    session. Otherwise the Codex thread's rollout, "" when it has none (a background model call)."""
    path = payload.get("transcript_path") or ""
    if path:
        return path if os.path.basename(path).startswith("rollout-") else None
    sid = str(payload.get("session_id") or "")
    # Codex thread ids are UUIDv7 and Claude's are v4; Claude always names its transcript
    return (find_codex_rollout(sid) or "") if _UUID7.fullmatch(sid) else None


def refile_codex(sid: str, app: str, rollout: str) -> None:
    """Threads were saved as Claude sessions before wherewasi could tell them apart."""
    if store.get_session(f"claude:{sid}"):
        store.merge_session(f"claude:{sid}", f"codex:{sid}", {
            "agent": "codex", "app": app, "hooked": bool(app), "rollout_path": rollout, "transcript_path": None})


def handle_codex_hook(payload: dict, rollout: str):
    """A hook event from Codex. The ChatGPT app's threads live by these; for a terminal's, only the prompt counts:
    its reply arrives through `notify`, which says nothing of a turn that is running or failed."""
    sid = payload.get("session_id") or "unknown"
    key = f"codex:{sid}"
    event, now = payload.get("hook_event_name", ""), time.time()
    if not (codex_app(rollout) or (store.get_session(key) or {}).get("app")):
        if event == "UserPromptSubmit" and terminal_codex(rollout):
            terminal_codex_prompt(key, sid, payload, rollout, now)
        return None
    refile_codex(sid, "chatgpt", rollout)
    store.append_event({"agent": "codex", "event": event, "key": key})
    if event == "SessionEnd":
        if not store.get_session(key):
            return None
        if payload.get("reason") != "clear":
            app_unloaded(key, now)
        else:
            store.update_session(key, {"status": "ended", "status_since": now, "ended_at": now, "hooked": True}, incr_turn=True)
        return None
    if event not in ("UserPromptSubmit", "Stop"):
        return None
    cwd = payload.get("cwd") or os.getcwd()
    fields = {
        "agent": "codex", "app": "chatgpt", "hooked": True, "session_id": sid, "cwd": cwd,
        "project": project_name(cwd), "branch": git_branch(cwd) or None, "rollout_path": rollout,
        "status_since": now, "activity_at": now, "waiting_reason": "", "waiting_kind": "", "ended_at": 0,
    }
    if event == "UserPromptSubmit":
        out = capture_idea_from_prompt(key, fields, payload.get("prompt") or "")
        if out:
            return out
        prompt = trunc(strip_wrappers(payload.get("prompt") or ""), 300)
        store.update_session(key, {**fields, "status": "working", "last_user": prompt, "card": {}, "asked_at": now,
                                   "prompt_missed": False},
                             defaults={"goal": prompt}, incr_turn=True)
    else:
        missed = (store.get_session(key) or {}).get("status") != "working"  # a second Stop, or no prompt event
        sess = store.update_session(key, {**fields, "status": "idle", "prompt_missed": missed})
        spawn_worker(key, sess.get("turn", 0), do_notify=False)
    return None


def terminal_codex(rollout) -> bool:
    """A conversation someone types in a terminal: not a subagent, a background call or `codex exec`."""
    meta = codex_meta(rollout) if rollout else {}
    origin = str(meta.get("originator") or "").lower()
    return bool(origin) and "exec" not in origin and not _is_desktop(meta) and not _is_subagent(meta)


def terminal_codex_prompt(key: str, sid: str, payload: dict, rollout: str, now: float) -> None:
    prompt = trunc(strip_wrappers(payload.get("prompt") or ""), 300)
    cwd = payload.get("cwd") or os.getcwd()
    turn_id = str(payload.get("turn_id") or "")
    refile_codex(sid, "", rollout)
    store.append_event({"agent": "codex", "event": "UserPromptSubmit", "key": key})
    store.update_session(key, {
        "agent": "codex", "app": "", "session_id": sid, "cwd": cwd, "project": project_name(cwd),
        "branch": git_branch(cwd) or None, "rollout_path": rollout, "term": _term(), "status": "working",
        "status_since": now, "activity_at": now, "waiting_reason": "", "waiting_kind": "", "ended_at": 0,
        "last_user": prompt, "card": {}, "turn_id": turn_id if _UUID7.fullmatch(turn_id) else None,
        "prompted": True,  # this turn is counted: notify only completes it
    }, defaults={"goal": prompt}, incr_turn=True)


def find_codex_rollout(thread_id: str):
    if not thread_id:
        return None
    root = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex")) / "sessions"
    hits = glob.glob(str(root / "*" / "*" / "*" / f"*{thread_id}*.jsonl"))
    return max(hits, key=os.path.getmtime) if hits else None


def codex_meta(rollout: str) -> dict:
    """The rollout's first line (session_meta): which client ran the thread, and why. {} if it can't be read."""
    try:
        with open(rollout, encoding="utf-8") as f:
            meta = json.loads(f.readline())
        payload = meta.get("payload") if meta.get("type") == "session_meta" else None
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _is_desktop(meta: dict) -> bool:
    return "desktop" in str(meta.get("originator") or "").lower()


def _is_subagent(meta: dict) -> bool:
    source = meta.get("source")  # {"subagent": ...}; a person's thread has a plain string
    return isinstance(source, dict) and "subagent" in source


def codex_app(rollout) -> str:
    """"chatgpt" for a conversation you have in the ChatGPT app (Codex Desktop), else ""."""
    meta = codex_meta(rollout) if rollout else {}
    return "chatgpt" if _is_desktop(meta) and not _is_subagent(meta) else ""


def ignored_codex_thread(rollout) -> bool:
    """Not a conversation: the ChatGPT app's background model calls (safety checks, suggestions, titles), which
    leave no rollout, and any client's subagents. An unreadable rollout is not ignored: better one notification too
    many than a missed one."""
    if not rollout:
        return True
    return _is_subagent(codex_meta(rollout))


def handle_codex(payload: dict) -> None:
    if payload.get("type") != "agent-turn-complete":
        return
    tid = payload.get("thread-id") or payload.get("thread_id") or "unknown"
    key = f"codex:{tid}"
    current = store.get_session(key) or {}
    rollout = current.get("rollout_path")
    if not (rollout and os.path.isfile(rollout)):  # moved or deleted since: look again
        rollout = find_codex_rollout(tid)
    if ignored_codex_thread(rollout):
        if current or (store.get_session(f"claude:{tid}") or {}).get("note"):  # a note outlives its rollout
            refile_codex(tid, current.get("app") or "", rollout or "")
            current = store.get_session(key) or {}
        if current and not (current.get("app") or current.get("note")):
            store.delete_session(key)
        return
    app = codex_app(rollout) or current.get("app") or ""  # a rollout we can't read now doesn't make it a terminal
    refile_codex(tid, app, rollout)
    current = store.get_session(key) or {}
    if app and current.get("hooked"):
        return  # one source per thread: notify can come late, and would undo what the hooks said since
    cwd = payload.get("cwd") or os.getcwd()
    inputs = [strip_wrappers(m) for m in (payload.get("input-messages") or []) if isinstance(m, str)]
    inputs = [m for m in inputs if m]
    user_text = inputs[-1] if inputs else ""
    asst = (payload.get("last-assistant-message") or "").strip()
    store.append_event({"agent": "codex", "event": "agent-turn-complete", "key": key})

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
        "activity_at": time.time(),
        "waiting_kind": "",
        "card": {},
        "waiting_reason": "",
        "last_user": trunc(user_text, 300),
        "recent": cap_recent(recent),
        "term": _term(),
        "branch": git_branch(cwd) or None,  # None: not written outside a repo
        "rollout_path": rollout,
        "app": app,
        "prompted": False,
    }
    turn_id = str(payload.get("turn-id") or "")  # UUIDv7: later turns sort later
    if _UUID7.fullmatch(turn_id):
        fields["turn_id"] = turn_id
    sess = store.update_session(
        key, fields, defaults={"goal": trunc(user_text, 300)}, incr_turn=not current.get("prompted"),
        unless=lambda s: (app and s.get("hooked")) or (fields.get("turn_id") or "~") < (s.get("turn_id") or ""))
    if sess is None:
        return
    spawn_worker(key, sess["turn"], do_notify=not app)  # the ChatGPT app notifies on its own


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

def _status_after(key: str, status: str):
    """The card's status, unless the session ended meanwhile (None leaves the status alone)."""
    return None if (store.get_session(key) or {}).get("status") == "ended" else status


def finished_codex_turn(sess: dict, delay: float):
    """(first_user_text, recent) once the rollout holds the reply to the latest prompt. If it never comes
    (cancelled, unreadable), the prompt stands without one: never under an earlier turn's reply."""
    asked = sess.get("last_user") or ""
    first_user, recent = "", []
    for wait in (delay, 1, 2):
        time.sleep(wait)
        first_user, found, answered_at = read_codex_rollout(sess["rollout_path"])
        recent = found or sess.get("recent") or []
        said = next((m["text"] for m in reversed(recent) if m["role"] == "user"), "")
        if (recent and recent[-1]["role"] == "assistant" and (not asked or sess.get("prompt_missed") or trunc(said, 300) == asked)
                and answered_at >= (sess.get("asked_at") or 0)):  # the same question may have been asked before
            return first_user, recent
    if asked and not (recent and recent[-1]["role"] == "user" and trunc(said, 300) == asked):
        recent = recent + [{"role": "user", "text": asked}]
    return first_user, recent


def work(key: str, turn: int, do_notify: bool, delay: float = 0.8) -> None:
    """Build the card for one finished turn: heuristic first (fast), then a model card."""
    sess = store.get_session(key)
    if not sess or sess.get("turn", 0) != turn:
        return
    recent = sess.get("recent") or []
    goal = sess.get("goal") or ""
    defaults = {}
    # Read the origin once: the same answer decides what this thread is and whether a model may see it.
    meta = codex_meta(sess["rollout_path"]) if sess.get("rollout_path") else {}
    if not sess.get("hooked") and _is_subagent(meta):  # the same, for a helper's thread
        if sess.get("note"):  # yours: keep it, out of the inbox
            store.update_session(key, {"status": "ended"}, if_turn=turn)
        else:
            store.delete_session(key)
        return
    if not sess.get("app") and _is_desktop(meta):  # unreadable when the turn came in, readable now
        sess = store.update_session(key, {"app": "chatgpt"}, if_turn=turn) or {**sess, "app": "chatgpt"}
        do_notify = False
    if sess.get("agent") == "claude" and sess.get("transcript_path"):
        time.sleep(delay)  # let Claude Code flush the last message to the transcript
        first_user, recent = read_claude_transcript(sess["transcript_path"])
        goal = goal or trunc(first_user, 300)
        defaults["goal"] = trunc(first_user, 300)
    elif sess.get("hooked") and sess.get("rollout_path"):  # notify brings the reply with it; hooks don't
        first_user, recent = finished_codex_turn(sess, delay)
        goal = goal or trunc(first_user, 300)
        defaults["goal"] = trunc(first_user, 300)
        if sess.get("prompt_missed"):
            asked = next((m["text"] for m in reversed(recent) if m["role"] == "user"), "")
            store.update_session(key, {"last_user": trunc(asked, 300)}, if_turn=turn)

    card = heuristic_card(goal, recent)
    status = _status_after(key, "needs_you" if card["decide"] else "idle")
    sess = store.update_session(
        key, {"recent": recent, "card": card, "card_source": "heuristic", "card_turn": turn, "status": status},
        defaults=defaults, if_turn=turn,
    )
    if sess is None:
        return
    if do_notify:
        notify.for_session(sess)
    if sess.get("app") == "chatgpt" or (sess.get("rollout_path") and not meta.get("originator")):
        return  # personal chats, and threads that may be one, stay on this machine: no model card

    try:
        llm_card, source = summarize(goal, recent)
    except Exception:
        store.log_error(f"summarize {key}")
        return
    if llm_card:
        llm_card = semantics.grounded_card(llm_card, recent)
        llm_card["goal"] = llm_card.get("goal") or card["goal"]
        status = _status_after(key, "needs_you" if llm_card.get("decide") else "idle")
        updated = store.update_session(key, {"card": llm_card, "card_source": source, "card_turn": turn, "status": status}, if_turn=turn)
        # Notify when the model discovers a wait that the heuristic missed. Merely
        # rephrasing the same question must not produce a second desktop alert.
        if updated and do_notify and updated.get("status") == "needs_you" and sess.get("status") != "needs_you":
            notify.for_session(updated)


# ---------------------------------------------------------------- entry

def run_hook(agent: str, argv) -> int:
    if os.environ.get("WWI_INTERNAL"):
        return 0
    try:
        if agent == "claude":
            raw = sys.stdin.read()
            out = handle_claude(json.loads(raw) if raw.strip() else {})
            if out:
                sys.stdout.write(out)  # only ever a JSON decision; plain stdout would reach the prompt
        elif agent == "codex":
            try:
                handle_codex(json.loads(argv[-1]) if argv else {})
            finally:
                chain(argv)
    except Exception:
        store.log_error(f"hook {agent}")
    return 0
