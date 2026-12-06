"""Usage limits: notice when Claude Code stops on one, and say when it's back.

- The StopFailure hook (error "rate_limit") marks the session limited, with the limit's kind and when it
  resets: from the transcript's `quotaLimits` when it's there, else from the text Claude Code shows
  ("You've hit your session limit · resets 10:10pm (America/Los_Angeles)").
- Every session that hits the same limit joins one wait (an "episode" in pending_wakes.json). A detached
  `wwi _wake` process sends one push for all of them, then waits until the reset. The time Claude Code shows
  can be hours later than the real reset, so every 20 minutes it asks `claude -p` whether it works again.
- When the limit is over the sessions go back to YOUR TURN and one push lists them. With
  `limit_auto_continue` it also types "continue" into each agent's tmux pane, but only when the screen
  shows the limit message or an empty prompt.
- If a waiter died (say the Mac restarted), the next `wwi` command starts it again; a wait that's already
  due fires at once.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta

from . import focus, store
from .text import has_cjk

STATE = "pending_wakes"
GATHER = 20  # seconds to wait for other sessions hitting the same limit before the one push
PROBE_EVERY = 20 * 60
NO_PROBE_SLEEP = 60 * 60  # without probing, still wake hourly to see changes to the wait

# quotaLimits.rateLimitType -> the name wherewasi uses
TYPES = {"five_hour": "session", "seven_day": "weekly", "seven_day_opus": "opus", "seven_day_sonnet": "sonnet",
         "seven_day_overage_included": "fable", "overage": "credits"}
# words in "You've hit your … limit"
_TEXT_TYPES = (("session", "session"), ("5-hour", "session"), ("five-hour", "session"), ("weekly", "weekly"),
               ("opus", "opus"), ("sonnet", "sonnet"), ("fable", "fable"), ("credit", "credits"),
               ("spend", "credits"))
# A probe has to hit the same limit: a haiku request says nothing about the Opus or Sonnet limits.
PROBE_MODEL = {"session": "haiku", "weekly": "haiku", "opus": "opus", "sonnet": "sonnet"}
TYPE_ZH = {"session": "5 小时额度", "weekly": "每周额度", "opus": "Opus 额度", "sonnet": "Sonnet 额度",
           "fable": "Fable 额度", "credits": "用量额度"}


# ---------------------------------------------------------------- reading the limit

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WHEN = re.compile(
    r"^(?:(?P<wd>mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?"
    r"(?:(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s*"
    r"(?:(?P<year>\d{4}),?\s*)?)?"
    r"(?:at\s+)?"
    r"(?:(?P<h>\d{1,2})(?::(?P<mi>\d{2}))?\s*(?P<ap>[ap])\.?m\.?)?$",
    re.I,
)


def _zone(name):
    """The named zone, or None: naive datetimes in the machine's local time, which Python converts with the
    system's own rules, daylight saving included (a fixed UTC offset would be an hour off across a change)."""
    if name:
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo(name)
        except Exception:
            pass
    return None


def parse_reset(text: str, now=None):
    """Epoch seconds of the reset in a message like "… · resets 3:45pm (America/Los_Angeles)", or None.

    A bare time is today, or tomorrow once it has passed; a weekday is its next one; a date without a
    year is this year's, or next year's once it has passed. No zone given: the machine's."""
    m = re.search(r"\b(?:resets|try again at)\s+([^·\n]+)", text or "", re.I)
    if not m:
        return None
    when = m.group(1).strip().rstrip(".").strip()
    zone = None
    z = re.search(r"\(([^()]+)\)\s*$", when)
    if z:
        zone, when = z.group(1).strip(), when[: z.start()].strip()
    w = _WHEN.match(when)
    if not w or not (w.group("mon") or w.group("h")):
        return None
    tz = _zone(zone)
    now_dt = datetime.fromtimestamp(time.time() if now is None else now, tz)
    hour, minute = 0, int(w.group("mi") or 0)
    if w.group("h"):
        if not 1 <= int(w.group("h")) <= 12:
            return None
        hour = int(w.group("h")) % 12 + (12 if w.group("ap").lower() == "p" else 0)
    if hour > 23 or minute > 59:
        return None
    try:
        if w.group("mon"):
            year = int(w.group("year") or now_dt.year)
            dt = datetime(year, _MONTHS.index(w.group("mon").lower()) + 1, int(w.group("day")), hour, minute,
                          tzinfo=tz)
            if not w.group("year") and dt < now_dt - timedelta(days=1):
                dt = dt.replace(year=year + 1)
        else:
            dt = now_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if w.group("wd"):
                ahead = (_DAYS.index(w.group("wd").lower()[:3]) - now_dt.weekday()) % 7
                dt += timedelta(days=ahead)
                if dt <= now_dt:
                    dt += timedelta(days=7)
            elif dt <= now_dt:
                dt += timedelta(days=1)
            dt = dt.replace(tzinfo=tz)  # keep the wall-clock time across a DST change (None stays local)
    except ValueError:
        return None
    return int(dt.timestamp())


def limit_type(text: str) -> str:
    m = re.search(r"hit your (.{0,40}?)limit", text or "", re.I)
    words = (m.group(1) if m else "").lower()
    for word, name in _TEXT_TYPES:
        if word in words:
            return name
    return ""


def _tail_lines(path: str, size: int = 512 * 1024):
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - size))
        return f.read().decode("utf-8", "replace").splitlines()


def _entry_text(entry: dict) -> str:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def from_transcript(path: str):
    """{type, resets_at, text} from the last API error in a Claude Code transcript, if it's a usage limit."""
    if not path or not os.path.exists(path):
        return None
    for line in reversed(_tail_lines(path)):
        if '"isApiErrorMessage"' not in line and '"rate_limit"' not in line:
            continue
        try:
            entry = json.loads(line)
        except Exception:
            continue
        if not (entry.get("isApiErrorMessage") or entry.get("error") == "rate_limit"):
            continue
        if entry.get("error") != "rate_limit":
            return None  # the last error was something else
        text = _entry_text(entry)
        quota = entry.get("quotaLimits") or {}
        resets = quota.get("resetsAt")
        kind = TYPES.get(quota.get("rateLimitType") or "") or limit_type(text)
        if not isinstance(resets, (int, float)) or resets <= 0:
            resets = parse_reset(text)
        return {"type": kind, "resets_at": int(resets), "text": text} if resets else None
    return None


def detect(payload: dict):
    """The limit a StopFailure hook payload is about: transcript first, then the message Claude Code shows."""
    if payload.get("error") != "rate_limit":
        return None
    try:
        info = from_transcript(payload.get("transcript_path") or "")
    except Exception:
        store.log_error("limit transcript")
        info = None
    if info:
        return info
    text = payload.get("last_assistant_message") or payload.get("error_details") or ""
    resets = parse_reset(text)
    return {"type": limit_type(text), "resets_at": resets, "text": text} if resets else None


# ---------------------------------------------------------------- showing it

def clock(ts) -> str:
    """5:40pm, or Mon 5:40pm / Apr 26 5:40pm further out, in the machine's time zone."""
    dt = datetime.fromtimestamp(ts)
    t = dt.strftime("%I:%M%p").lstrip("0").lower().replace(":00", "")
    days = (dt.date() - datetime.now().date()).days
    if days <= 0:
        return t
    if days < 7:
        return f"{dt.strftime('%a')} {t}"
    return f"{dt.strftime('%b')} {dt.day} {t}"


def countdown(ts, now=None) -> str:
    left = int(ts - (time.time() if now is None else now))
    if left <= 0:
        return "now"
    d, h, m = left // 86400, left % 86400 // 3600, left % 3600 // 60
    if d:
        return f"{d}d{h}h"
    if h:
        return f"{h}h{m:02d}m"
    return f"{max(m, 1)}m"


def describe(sess: dict, now=None) -> str:
    """resets 5:40pm · 2h13m"""
    lim = sess.get("limit") or {}
    if not lim.get("resets_at"):
        return "limit reached"
    return f"resets {clock(lim['resets_at'])} · {countdown(lim['resets_at'], now)}"


def type_label(kind: str, zh: bool) -> str:
    if zh:
        return TYPE_ZH.get(kind, "额度")
    return f"{kind} limit" if kind else "usage limit"


# ---------------------------------------------------------------- waiting

def _alive(pid, episode: str = "") -> bool:
    """Is this pid still our waiter for this episode? After a restart the pid can belong to anything else,
    so check its command line too."""
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except Exception:
        pass  # exists, owned by someone else: let ps decide
    try:
        cmd = subprocess.run(["ps", "-p", str(int(pid)), "-o", "command="], capture_output=True, text=True,
                             timeout=2).stdout
    except Exception:
        return True  # can't tell: don't start a second waiter
    return "_wake" in cmd and (not episode or episode in cmd)


def episode_id(agent: str, info: dict) -> str:
    """Sessions on the same limit of the same account wait together."""
    return f"{agent}:{info.get('type') or 'limit'}"


def start(key: str, agent: str, info: dict) -> None:
    """Add a session to the wait for its limit; start the waiter unless one is running."""
    episode = info.get("episode") or episode_id(agent, info)

    def add(state):
        ep = state.get(episode)
        if not ep or ep.get("done"):
            ep = state[episode] = {"id": episode, "agent": agent, "type": info.get("type", ""), "sessions": [],
                                   "created": time.time(), "pid": None, "hit_pushed": False, "done": False}
        if key not in ep["sessions"]:
            ep["sessions"].append(key)
        ep["resets_at"] = info["resets_at"]
        return not _alive(ep.get("pid"), episode)

    if store.edit_state(STATE, add):
        spawn(episode)


def spawn(episode: str) -> None:
    if os.environ.get("WWI_SYNC"):  # tests drive the waiter themselves
        return
    try:
        p = subprocess.Popen([sys.executable, "-m", "wherewasi", "_wake", episode], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                             close_fds=True)
        _set(episode, pid=p.pid)
    except Exception:
        store.log_error("wake spawn")


def _set(episode: str, **fields):
    def upd(state):
        if episode in state:
            state[episode].update(fields)
    store.edit_state(STATE, upd)


def _claim(episode: str, flag: str) -> bool:
    """Set a once-only flag; True for the one caller that set it."""
    def upd(state):
        ep = state.get(episode)
        if not ep or ep.get(flag):
            return False
        ep[flag] = True
        if flag == "done":
            ep["done_at"] = time.time()
        return True
    return store.edit_state(STATE, upd)


def _episode(episode: str):
    return store.read_state(STATE).get(episode)


def wait(episode: str, now=time.time, sleep=time.sleep, probe=None) -> None:
    """The detached waiter: one push now for everyone who hit the limit, one when it's over."""
    probe = probe or run_probe
    _set(episode, pid=os.getpid())
    ep = _episode(episode)
    if not ep or ep.get("done"):
        return
    if not ep.get("hit_pushed"):
        sleep(GATHER)
        announce(episode)
    early = False
    while True:
        ep = _episode(episode)
        if not ep or ep.get("done"):
            return
        left = ep["resets_at"] - now()
        if left <= 0:
            break
        model = PROBE_MODEL.get(ep.get("type", "")) if store.load_config().get("limit_probe", True) else None
        if not model:
            sleep(min(left, NO_PROBE_SLEEP))
            continue
        sleep(min(left, PROBE_EVERY))
        ep = _episode(episode) or ep
        if now() < ep["resets_at"] and probe(model):
            early = True
            break
    recover(episode, early=early)


def run_probe(model: str) -> bool:
    """Does a one-word request go through again? Hooks are off for it (WWI_INTERNAL), and it runs in
    wherewasi's own folder with no tools, MCP servers or saved session, so it's quick and leaves no trace."""
    claude = shutil.which("claude", path=focus.search_path() + os.pathsep + os.path.expanduser("~/.local/bin"))
    if not claude:
        return False
    cmd = [claude, "-p", "ok", "--model", model, "--no-session-persistence", "--tools", "", "--strict-mcp-config"]
    try:
        r = subprocess.run(cmd, cwd=str(store.home()), env=dict(os.environ, WWI_INTERNAL="1"),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    except Exception:
        return False
    out = (r.stdout or "") + (r.stderr or "")
    return r.returncode == 0 and not re.search(r"hit your .{0,40}limit|usage limit|rate limit", out, re.I)


def catch_up() -> None:
    """Run by every wwi command: restart waiters that died (a reboot, say). One that's due fires at once."""
    state = store.read_state(STATE)
    for episode, ep in state.items():
        if ep.get("done") or _alive(ep.get("pid"), episode):
            continue
        if os.environ.get("WWI_SYNC"):
            if ep.get("resets_at", 0) <= time.time():
                recover(episode)
        else:
            spawn(episode)


# ---------------------------------------------------------------- telling

def _zh(sessions) -> bool:
    return any(has_cjk(" ".join(str(v) for v in (s.get("card") or {}).values()) + (s.get("goal") or ""))
               for s in sessions)


def _names(sessions, zh: bool) -> str:
    names = []
    for s in sessions:
        if s.get("project") not in names:
            names.append(s.get("project") or "?")
    return ("、" if zh else ", ").join(names)


def _agent_name(agent: str) -> str:
    return {"claude": "Claude", "codex": "Codex"}.get(agent, agent)


def announce(episode: str) -> None:
    """The one push when a limit is hit, naming every session waiting on it."""
    if not _claim(episode, "hit_pushed"):
        return
    ep = _episode(episode) or {}
    sessions = [s for s in (store.get_session(k) for k in ep.get("sessions", [])) if s and s.get("status") == "limited"]
    if not sessions:
        return
    zh = _zh(sessions)
    when = clock(ep["resets_at"])
    agent = _agent_name(ep.get("agent", ""))
    if zh:
        line = f"{agent} {type_label(ep.get('type', ''), True)}用完了：{_names(sessions, True)} · {when} 恢复"
    else:
        line = f"{agent} {type_label(ep.get('type', ''), False)} reached: {_names(sessions, False)} · resets {when}"
    from . import notify

    notify.broadcast(line, "default", ["hourglass"])


LEASE = 10 * 60  # a recovery that hasn't finished in this long (the process died) can be taken over


def _take_lease(episode: str) -> bool:
    def upd(state):
        ep = state.get(episode)
        if not ep or ep.get("done") or time.time() - ep.get("recovering_at", 0) < LEASE:
            return False
        ep["recovering_at"] = time.time()
        ep["recovering_pid"] = os.getpid()
        return True
    return store.edit_state(STATE, upd)


def _held_by(episode: str, sess: dict) -> bool:
    """Is this session still stopped on this limit (and not on another one it hit since)?"""
    lim = sess.get("limit") or {}
    return sess.get("status") == "limited" and lim.get("episode", episode) == episode


def recover(episode: str, early: bool = False) -> list:
    """The limit is over: sessions still stuck on it go back to YOUR TURN, with one push for all of them.
    Returns their keys. Marked done only at the end, so a crash halfway is retried by catch_up."""
    if not _take_lease(episode):
        return []
    ep = _episode(episode) or {}
    now = time.time()
    done_keys = list(ep.get("back") or [])  # a retry after a crash: the sessions it had already moved
    for key in ep.get("sessions", []):
        sess = store.update_session(key, {"status": "idle", "status_since": now},
                                    only_if=lambda s: _held_by(episode, s))
        if sess:  # resumed by hand, ended or on another limit: left alone
            store.update_session(key, {"limit": dict(sess.get("limit") or {}, recovered_at=now, early=early)})
            if key not in done_keys:
                done_keys.append(key)
                _set(episode, back=done_keys)
    back = [s for s in (store.get_session(k) for k in done_keys) if s]
    if back:
        from . import notify

        zh = _zh(back)
        agent = _agent_name(ep.get("agent", ""))
        line = (f"{agent} 额度恢复了：{_names(back, True)} 可以继续" if zh
                else f"{agent} limit reset: {_names(back, False)} can continue")
        notify.broadcast(line, "high", ["white_check_mark"])
        if store.load_config().get("limit_auto_continue"):
            for sess in back:
                if auto_continue(sess):
                    notify.broadcast(f"已自动继续 {sess.get('project')}" if zh
                                     else f"Auto-continued {sess.get('project')}", "default", ["arrow_forward"])
    store.append_event({"event": "limit_reset", "episode": episode, "sessions": [s["key"] for s in back],
                        "early": early})
    _set(episode, done=True, done_at=time.time())
    return [s["key"] for s in back]


# ---------------------------------------------------------------- auto-continue

_MENU = re.compile(r"^\s*[│┃|]?\s*[❯›>]\s*\d+[.)]|do you want|esc to cancel|enter to (select|confirm)|\(y/n\)|\[y/n\]",
                   re.I | re.M)
_PROMPT = re.compile(r"^\s*[│┃|]?\s*[>❯›](?:\s(.*?))?\s*[│┃|]?\s*$")
_RULE = re.compile(r"^\s*[─━═╭╮╰╯┌┐└┘\-]{8,}\s*$|^\s*[╰└][─━]+[╯┘]\s*$|^\s*[╭┌][─━]+[╮┐]\s*$")
_LIMIT_TEXT = re.compile(r"hit your .{0,40}limit|limit reached|resets \d", re.I)
_AGENT_COMMAND = re.compile(r"^(claude|node|\d+\.\d+\.\d+)$")  # Claude Code runs as claude, node or its version


def screen_ready(screen: str) -> bool:
    """Is the agent sitting at an empty Claude Code input box, with no menu open?

    The input box is a prompt line between two rules (or inside a box). The last one on screen must be
    empty, and nothing but its closing rule and footer may come after it: that rules out a shell prompt,
    a second line already typed, and anything that merely looks like "> "."""
    lines = [l.rstrip() for l in (screen or "").splitlines() if l.strip()]
    tail = lines[-20:]
    if not tail or _MENU.search("\n".join(tail)):
        return False
    idx = [i for i, l in enumerate(tail) if _PROMPT.match(l) and not _RULE.match(l)]
    if not idx:
        return False
    i = idx[-1]
    if (_PROMPT.match(tail[i]).group(1) or "").strip():
        return False  # something is typed
    above = tail[i - 1] if i > 0 else ""
    below = tail[i + 1] if i + 1 < len(tail) else ""
    return bool(_RULE.match(above) and _RULE.match(below))


def _pane_runs_agent(base, pane: str, term: dict) -> bool:
    """The pane id can outlive the agent (or be reused): check it's still Claude Code on the same tty."""
    out = focus._run(base + ["display", "-p", "-t", pane, "#{pane_current_command}\t#{pane_tty}"]).stdout.strip()
    command, _, tty = out.partition("\t")
    if not _AGENT_COMMAND.match(command.strip()):
        return False
    return not term.get("tty") or not tty or tty.strip() == term["tty"]


def auto_continue(sess: dict) -> bool:
    """Type "continue" + Enter into the session's tmux pane, if the screen shows it's safe. Never raises."""
    term = sess.get("term") or {}
    pane = term.get("tmux_pane")
    event = {"key": sess.get("key"), "pane": pane}
    try:
        base = focus.tmux_pane_alive(term) if pane else None
        if not base or not _pane_runs_agent(base, pane, term):
            store.append_event({**event, "event": "auto_continue_skipped", "why": "no agent pane"})
            return False
        screen = focus._run(base + ["capture-pane", "-p", "-t", pane]).stdout
        if not screen_ready(screen):
            store.append_event({**event, "event": "auto_continue_skipped", "why": "screen"})
            return False
        if focus._run(base + ["send-keys", "-t", pane, "-l", "continue"]).returncode != 0:
            store.append_event({**event, "event": "auto_continue_failed", "why": "typing"})
            return False
        if focus._run(base + ["send-keys", "-t", pane, "Enter"]).returncode != 0:
            store.append_event({**event, "event": "auto_continue_failed", "why": "enter"})
            return False
        store.append_event({**event, "event": "auto_continue", "limit_text": bool(_LIMIT_TEXT.search(screen))})
        return True
    except Exception:
        store.log_error("auto continue")
        return False
