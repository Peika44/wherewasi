"""Local state: ~/.wherewasi/sessions.json plus an append-only events log.

Hooks from several agents can fire at the same time, so every write goes
through a file lock and an atomic rename.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
import traceback
from pathlib import Path

RETENTION_DAYS = 7


def home() -> Path:
    p = Path(os.environ.get("WWI_HOME") or (Path.home() / ".wherewasi"))
    p.mkdir(parents=True, exist_ok=True)
    return p


@contextlib.contextmanager
def locked():
    f = open(home() / ".lock", "a+")
    try:
        try:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX)
        except ImportError:  # Windows: best effort, no lock
            pass
        yield
    finally:
        f.close()


def _sessions_path() -> Path:
    return home() / "sessions.json"


def load_sessions() -> dict:
    p = _sessions_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text("utf-8"))
    except Exception:
        return {}


def _save_sessions(sessions: dict) -> None:
    cutoff = time.time() - RETENTION_DAYS * 86400
    sessions = {k: v for k, v in sessions.items() if v.get("updated", 0) >= cutoff}
    p = _sessions_path()
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(sessions, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, p)


def update_session(key, fields=None, defaults=None, incr_turn=False, if_turn=None, unless=None):
    """Merge fields into a session and return the new session dict.

    defaults are only set when the session lacks them.
    if_turn: only write when the session is still on that turn; returns None otherwise
    (a newer prompt or turn has made this update stale).
    unless: called with the stored session; a true answer leaves it alone and returns None.
    """
    with locked():
        sessions = load_sessions()
        sess = sessions.get(key)
        if if_turn is not None and (sess is None or sess.get("turn", 0) != if_turn or sess.get("status") == "ended"):
            return None
        if unless is not None and sess is not None and unless(sess):
            return None
        if sess is None:
            sess = {"key": key, "created": time.time(), "turn": 0}
            sessions[key] = sess
        for k, v in (defaults or {}).items():
            if v and not sess.get(k):
                sess[k] = v
        for k, v in (fields or {}).items():
            if v is not None:
                sess[k] = v
        if incr_turn:
            sess["turn"] = sess.get("turn", 0) + 1
        sess["updated"] = time.time()
        _save_sessions(sessions)
        return dict(sess)


def get_session(key):
    return load_sessions().get(key)


def delete_session(key) -> None:
    with locked():
        sessions = load_sessions()
        if sessions.pop(key, None) is not None:
            _save_sessions(sessions)


def merge_session(old_key, new_key, fields) -> None:
    """A row saved under the wrong key: move it to the right one, corrected with fields. If that row exists too,
    it wins, and the notes of both are kept. Call it before any other write: a save drops rows past retention."""
    with locked():
        sessions = load_sessions()
        old = sessions.pop(old_key, None)
        if old is None:
            return
        new = sessions.get(new_key)
        if new is None:
            new = sessions[new_key] = {**old, **fields, "key": new_key}
        elif old.get("note"):
            new["note"] = "\n".join(dict.fromkeys(n for n in (new.get("note"), old["note"]) if n))
            new["note_at"] = max(new.get("note_at") or 0, old.get("note_at") or 0)
        new["updated"] = time.time()
        _save_sessions(sessions)


def delete_older_than(days: float) -> int:
    cutoff = time.time() - days * 86400
    with locked():
        sessions = load_sessions()
        keep = {k: v for k, v in sessions.items() if v.get("updated", 0) >= cutoff}
        removed = len(sessions) - len(keep)
        _save_sessions(keep)
    return removed


# ---------------------------------------------------------------- ideas

def _ideas_path() -> Path:
    return home() / "ideas.json"


def load_ideas() -> list:
    p = _ideas_path()
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text("utf-8"))
    except Exception:
        return []


def _save_ideas(ideas: list) -> None:
    p = _ideas_path()
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(ideas, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, p)


def add_idea(text: str, project: str, cwd: str = "", context: str = "", session: str = "") -> dict:
    with locked():
        ideas = load_ideas()
        idea = {
            "id": max((i["id"] for i in ideas), default=0) + 1,
            "text": text,
            "project": project,
            "cwd": cwd,
            "context": context,
            "session": session,
            "created": time.time(),
            "done_at": None,
        }
        ideas.append(idea)
        _save_ideas(ideas)
    return idea


def mark_ideas_done(ids) -> list:
    ids = set(ids)
    done = []
    with locked():
        ideas = load_ideas()
        for idea in ideas:
            if idea["id"] in ids and not idea.get("done_at"):
                idea["done_at"] = time.time()
                done.append(idea)
        _save_ideas(ideas)
    return done


def append_event(event: dict) -> None:
    event = dict(event, ts=time.time())
    with locked():
        with open(home() / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")


def log_error(where: str) -> None:
    try:
        with open(home() / "error.log", "a", encoding="utf-8") as f:
            f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {where}\n")
            f.write(traceback.format_exc() + "\n")
    except Exception:
        pass


def load_config() -> dict:
    cfg = {"summarizer": "heuristic", "notify": "all", "model": "claude-haiku-5-5", "idea_prefix": "++", "links": "auto",
           "notify_backends": ["desktop"], "ntfy_server": "https://ntfy.sh", "ntfy_topic": "", "ntfy_token": "",
           "ntfy_detail": "minimal", "lang": "auto"}
    cfg.update(_config_file())
    env = {
        "summarizer": os.environ.get("WWI_SUMMARIZER"),
        "notify": os.environ.get("WWI_NOTIFY"),
        "model": os.environ.get("WWI_MODEL"),
        "links": os.environ.get("WWI_LINKS"),
        "lang": os.environ.get("WWI_LANG"),
    }
    cfg.update({k: v for k, v in env.items() if v})
    return cfg


def _config_file() -> dict:
    p = home() / "config.json"
    try:
        data = json.loads(p.read_text("utf-8")) if p.exists() else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(updates: dict) -> dict:
    """Merge updates into config.json (only what's in the file: environment overrides are not written)."""
    with locked():
        data = _config_file()
        data.update(updates)
        p = home() / "config.json"
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
        os.replace(tmp, p)
    return data


def claim_push(key: str, signature: str, now: float, min_gap: float):
    """Lease a changed push, returning an ownership token or None.

    Successful deliveries are deduplicated and rate limited. A 30-second lease
    excludes concurrent senders while allowing recovery if a worker crashes.
    """
    with locked():
        p = home() / "pushed.json"
        try:
            state = json.loads(p.read_text("utf-8")) if p.exists() else {}
        except Exception:
            state = {}
        last = state.get(key) or {}
        if (last.get("sig") == signature or now - last.get("at", 0) < min_gap
                or now - last.get("pending_at", 0) < 30):
            return None
        import uuid
        token = uuid.uuid4().hex
        state[key] = {**last, "pending": token, "pending_at": now}
        state = {k: v for k, v in state.items() if now - max(v.get("at", 0), v.get("pending_at", 0)) < RETENTION_DAYS * 86400}
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), "utf-8")
        os.replace(tmp, p)
        return token


def finish_push(key: str, token: str, signature: str, now: float, success: bool) -> None:
    """Commit a delivered notification, or release a failed attempt for retry.

    The token prevents a timed-out worker from completing another worker's lease.
    """
    with locked():
        p = home() / "pushed.json"
        try:
            state = json.loads(p.read_text("utf-8"))
        except (OSError, ValueError):
            return
        last = state.get(key) or {}
        if last.get("pending") != token:
            return
        last.pop("pending", None)
        last.pop("pending_at", None)
        if success:
            last.update(sig=signature, at=now)
        state[key] = last
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), "utf-8")
        os.replace(tmp, p)
