"""Jump to the terminal an agent runs in: `wwi go N`, and the wwi:// links in `wwi ls`.

Hooks run as children of the agent, so they inherit its terminal's environment
(TMUX_PANE, ITERM_SESSION_ID, WEZTERM_PANE, ...) and its controlling tty.
capture() records that; focus() uses it to bring the right tab or pane forward.
Everything here is best effort: it never raises, and says what it could not do.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path

from . import store

SCHEME = "wwi"
_EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin")
_APP_NAMES = {
    "iTerm.app": "iTerm",
    "Apple_Terminal": "Terminal",
    "vscode": "Visual Studio Code",
    "ghostty": "Ghostty",
    "WezTerm": "WezTerm",
    "kitty": "kitty",
    "Hyper": "Hyper",
    "WarpTerminal": "Warp",
}


# ---------------------------------------------------------------- capture (runs in hooks: keep it fast)

def _processes() -> dict:
    """pid -> (ppid, tty) for every process; tty is "" when it has none. {} if ps failed."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,tty="], capture_output=True, text=True,
                             timeout=2).stdout
    except Exception:
        return {}
    procs = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
            tty = parts[2]
            tty = "" if tty in ("?", "??", "-") else (tty if tty.startswith("/dev/") else "/dev/" + tty)
            procs[int(parts[0])] = (int(parts[1]), tty)
    return procs


def process_ttys() -> dict:
    """pid -> tty, for the processes that have one."""
    return {pid: tty for pid, (_, tty) in _processes().items() if tty}


def _controlling_tty(pid: int) -> str:
    """The tty of the nearest ancestor that has one. Hooks themselves usually have none."""
    procs = _processes()
    for _ in range(12):
        if pid not in procs:
            return ""
        ppid, tty = procs[pid]
        if tty:
            return tty
        pid = ppid
    return ""


def capture(env=None, pid=None) -> dict:
    env = os.environ if env is None else env
    term = {"program": env.get("TERM_PROGRAM", "")}
    if env.get("TERM_PROGRAM") == "Wherewasi" and env.get("WWI_TERMINAL_ID"):
        term["wherewasi"] = env["WWI_TERMINAL_ID"]
    if env.get("TMUX") and env.get("TMUX_PANE"):
        term["tmux_pane"] = env["TMUX_PANE"]
        term["tmux_socket"] = env["TMUX"].split(",")[0]
    if env.get("ITERM_SESSION_ID"):
        term["iterm"] = env["ITERM_SESSION_ID"].split(":")[-1]
    if env.get("WEZTERM_PANE"):
        term["wezterm_pane"] = env["WEZTERM_PANE"]
    if env.get("KITTY_WINDOW_ID"):
        term["kitty_window"] = env["KITTY_WINDOW_ID"]
    if env.get("VSCODE_IPC_HOOK_CLI") or term["program"] == "vscode":
        term["vscode"] = "1"
    term["tty"] = _controlling_tty(os.getppid() if pid is None else pid)
    return {k: v for k, v in term.items() if v}


# ---------------------------------------------------------------- focus

def search_path() -> str:
    """PATH plus Homebrew's folders: the link handler and hooks may run with a bare PATH."""
    return os.environ.get("PATH", "") + os.pathsep + os.pathsep.join(_EXTRA_PATH)


def _which(name: str):
    return shutil.which(name, path=search_path())


def _run(cmd, timeout=5) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _as_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _osascript(script: str) -> str:
    try:
        return _run(["osascript", "-e", script]).stdout.strip()
    except Exception:
        return ""


def _app_running(name: str) -> bool:
    return _osascript(f'application {_as_str(name)} is running') == "true"


def _focus_iterm(uuid: str, tty: str) -> bool:
    if not (uuid or tty) or not _app_running("iTerm2"):
        return False
    script = f'''
tell application "iTerm2"
  repeat with w in windows
    repeat with t in tabs of w
      repeat with s in sessions of t
        if (unique id of s is {_as_str(uuid)}) or (tty of s is {_as_str(tty)}) then
          select w
          select t
          select s
          activate
          return "ok"
        end if
      end repeat
    end repeat
  end repeat
end tell
return "miss"'''
    return _osascript(script) == "ok"


def _focus_terminal_app(tty: str) -> bool:
    if not tty or not _app_running("Terminal"):
        return False
    script = f'''
tell application "Terminal"
  repeat with w in windows
    repeat with t in tabs of w
      if tty of t is {_as_str(tty)} then
        set selected of t to true
        set index of w to 1
        activate
        return "ok"
      end if
    end repeat
  end repeat
end tell
return "miss"'''
    return _osascript(script) == "ok"


# ---------------------------------------------------------------- tmux

AGENTS_SESSION = "agents"


def _tmux_base(term: dict):
    tmux = _which("tmux")
    if not tmux:
        return None
    return [tmux] + (["-S", term["tmux_socket"]] if term.get("tmux_socket") else [])


def tmux_pane_alive(term: dict):
    """The tmux command (with its socket) if the recorded pane still exists, else None."""
    pane = term.get("tmux_pane")
    base = _tmux_base(term) if pane else None
    if not base:
        return None
    try:
        r = _run(base + ["display", "-p", "-t", pane, "#{pane_id}"])
    except Exception:
        return None
    return base if r.returncode == 0 and r.stdout.strip() == pane else None


def in_same_tmux(term: dict, env=None) -> bool:
    """Is wwi itself running inside the tmux server that holds the pane?"""
    env = os.environ if env is None else env
    if not env.get("TMUX"):
        return False
    mine = env["TMUX"].split(",")[0]
    return not term.get("tmux_socket") or mine == term["tmux_socket"]


def attach_argv(sess: dict, env=None):
    """For a terminal outside tmux (say, an SSH login from a laptop): the command that attaches to the agent's
    tmux session and selects its pane. None when there is no live pane or we're already in tmux."""
    env = os.environ if env is None else env
    term = sess.get("term") or {}
    if env.get("TMUX"):
        return None
    base = tmux_pane_alive(term)
    if not base:
        return None
    pane = term["tmux_pane"]
    try:
        session = _run(base + ["display", "-p", "-t", pane, "#{session_name}"]).stdout.strip()
    except Exception:
        return None
    if not session:
        return None
    return base + ["attach", "-t", session, ";", "select-window", "-t", pane, ";", "select-pane", "-t", pane]


def _focus_tmux_here(base, pane: str) -> bool:
    """wwi runs in the same tmux server: move this client to the pane."""
    try:
        here = _run(base + ["display", "-p", "#{session_name}"]).stdout.strip()
        there = _run(base + ["display", "-p", "-t", pane, "#{session_name}"]).stdout.strip()
        if there and here != there:
            _run(base + ["switch-client", "-t", pane])
        ok = _run(base + ["select-window", "-t", pane]).returncode == 0
        return _run(base + ["select-pane", "-t", pane]).returncode == 0 and ok
    except Exception:
        return False


def _focus_tmux(base, term: dict):
    """Select the pane; return the tty of a client showing it, so the outer terminal can be raised too."""
    pane = term["tmux_pane"]
    try:
        session = _run(base + ["display", "-p", "-t", pane, "#{session_name}"]).stdout.strip()
        _run(base + ["select-window", "-t", pane])
        _run(base + ["select-pane", "-t", pane])
        clients = _run(base + ["list-clients", "-F", "#{client_tty} #{client_session}"]).stdout.split("\n")
        ttys = [c.split(" ", 1)[0] for c in clients if c.strip()]
        on_session = [c.split(" ", 1)[0] for c in clients if c.strip().endswith(" " + session)]
        client = (on_session or ttys or [""])[0]
        if client and not on_session:
            _run(base + ["switch-client", "-c", client, "-t", pane])
        return True, client
    except Exception:
        return False, ""


def new_agent_window(directory: str, agent: str):
    """Start an agent in a new window of the "agents" tmux session (created if needed). Returns (ok, message)."""
    base = _tmux_base({})
    if not base:
        return False, "tmux is not installed (brew install tmux)"
    directory = os.path.abspath(os.path.expanduser(directory))
    if not os.path.isdir(directory):
        return False, f"no such folder: {directory}"
    name = os.path.basename(directory.rstrip("/")) or directory
    shell = os.environ.get("SHELL") or "/bin/sh"
    # a login shell, so the agent finds its PATH; the window stays open as a shell when the agent exits
    command = f"{shlex.quote(shell)} -lc {shlex.quote(f'{agent}; exec {shlex.quote(shell)} -l')}"
    try:
        exists = _run(base + ["has-session", "-t", AGENTS_SESSION]).returncode == 0
        if exists:
            r = _run(base + ["new-window", "-t", f"{AGENTS_SESSION}:", "-n", name, "-c", directory, command])
        else:
            r = _run(base + ["new-session", "-d", "-s", AGENTS_SESSION, "-n", name, "-c", directory, command])
    except Exception as e:
        return False, f"tmux failed: {e}"
    if r.returncode != 0:
        return False, f"tmux failed: {(r.stderr or r.stdout).strip()}"
    return True, f"{agent} is starting in tmux session {AGENTS_SESSION!r}, window {name!r}"


def _activate_app(program: str) -> bool:
    name = _APP_NAMES.get(program)
    if not name or sys.platform != "darwin":
        return False
    try:
        return _run(["open", "-a", name]).returncode == 0
    except Exception:
        return False


# ---------------------------------------------------------------- desktop apps

APPS = {"chatgpt": ("ChatGPT", "com.openai.codex"), "claude": ("Claude", "com.anthropic.claudefordesktop")}
_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_LOCAL_ID = re.compile("local_" + _ID.pattern)


def _claude_app_session(sid: str) -> str:
    """The Claude app's own id ("local_...") for a Claude Code session, from its session files. "" if unknown."""
    root = Path.home() / "Library" / "Application Support" / "Claude" / "claude-code-sessions"
    for p in root.glob("*/*/local_*.json"):
        try:
            data = json.loads(p.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("cliSessionId") == sid and _LOCAL_ID.fullmatch(str(data.get("sessionId"))):
            return data["sessionId"]
    return ""


def app_link(sess: dict):
    """(url, exact) of a desktop app's conversation. Not exact: it only brings the app's window forward."""
    sid = str(sess.get("session_id") or "")
    if sess.get("app") == "chatgpt":
        return (f"codex://threads/{sid}", True) if _ID.fullmatch(sid) else ("codex://launch", False)
    local = _claude_app_session(sid) if _ID.fullmatch(sid) else ""
    return (f"claude://code/continue?session={local}", True) if local else ("claude://code/main-window", False)


def _focus_app(sess: dict):
    name, bundle = APPS[sess["app"]]
    if sys.platform != "darwin":
        return False, f"只能在 macOS 上打开 {name}"
    url, exact = app_link(sess)
    try:
        opened = _run(["open", "-b", bundle, url]).returncode == 0
    except Exception:
        opened = False
    if not opened:
        return False, f"没能打开 {name}，可能没有安装"
    if not exact:
        return False, f"已打开 {name}，但没找到这个对话，请在 app 里手动选择"
    return True, f"{name} app"


def focus(sess: dict):
    """Bring the agent's terminal or desktop app forward. Returns (ok, where-or-why)."""
    if sess.get("app") in APPS:
        return _focus_app(sess)
    term = sess.get("term") or {}
    if not term:
        return False, "未记录会话终端，无法跳转。请先手动返回原会话；桌面聊天目前没有定位支持。"
    tty = term.get("tty", "")
    if not any(term.get(k) for k in ("tty", "tmux_pane", "iterm", "wezterm_pane", "kitty_window", "vscode")):
        return False, "只记录了终端应用名，没有标签页或 pane 位置，无法定位原会话。请手动切回；桌面聊天目前不支持跳转。"
    done = []

    base = tmux_pane_alive(term) if term.get("tmux_pane") else None
    if base and in_same_tmux(term):
        if _focus_tmux_here(base, term["tmux_pane"]):
            return True, f"tmux pane {term['tmux_pane']}"
    elif base:  # a pane of a server we're not in: select it, then raise the terminal showing it
        ok, client_tty = _focus_tmux(base, term)
        if ok:
            done.append(f"tmux pane {term['tmux_pane']}")
            tty = client_tty or tty

    if term.get("wezterm_pane") and _which("wezterm"):
        try:
            if _run([_which("wezterm"), "cli", "activate-pane", "--pane-id", term["wezterm_pane"]]).returncode == 0:
                _activate_app("WezTerm")
                return True, f"WezTerm pane {term['wezterm_pane']}"
        except Exception:
            pass

    if term.get("kitty_window") and _which("kitty"):
        try:
            if _run([_which("kitty"), "@", "focus-window", "--match", f"id:{term['kitty_window']}"]).returncode == 0:
                return True, f"kitty window {term['kitty_window']}"
        except Exception:
            pass

    if sys.platform == "darwin":
        if _focus_iterm(term.get("iterm", ""), tty):
            return True, " → ".join(done + ["iTerm2 tab"])
        if _focus_terminal_app(tty):
            return True, " → ".join(done + ["Terminal tab"])
        if term.get("vscode"):
            code = _which("code")
            cwd = sess.get("cwd") or ""
            try:
                if code and cwd and _run([code, cwd]).returncode == 0:
                    return True, " → ".join(done + ["VS Code window (pick the terminal tab yourself)"])
            except Exception:
                pass
        outer = term.get("program", "")
        if outer == "tmux":
            outer = ""
        if outer and _activate_app(outer):
            if done:
                return True, " → ".join(done + [_APP_NAMES[outer]])
            return False, f"已打开 {_APP_NAMES[outer]}，但未定位到原会话标签页，请手动选择。原标签页可能已关闭或未授权自动化。"

    if done:
        return True, " → ".join(done)
    return False, f"couldn't reach {term.get('program') or 'the terminal'} ({tty or 'no tty'})"


# ---------------------------------------------------------------- wwi:// links

def url_for(key: str) -> str:
    return f"{SCHEME}://go/{urllib.parse.quote(key, safe='')}"


def key_from_url(url: str):
    m = re.fullmatch(rf"{SCHEME}://go/([A-Za-z0-9%._:-]+)/?", (url or "").strip())
    return urllib.parse.unquote(m.group(1)) if m else None


def links_enabled() -> bool:
    mode = store.load_config().get("links", "auto")
    if mode == "off" or os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return False
    return mode == "on" or (store.home() / "links-installed").exists()


def hyperlink(text: str, url: str) -> str:
    """OSC 8 terminal hyperlink. Terminals without support show the text only."""
    return f"\033]8;;{url}\033\\{text}\033]8;;\033\\"
