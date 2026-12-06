"""Jump to the terminal an agent runs in: `wwi go N`, and the wwi:// links in `wwi ls`.

Hooks run as children of the agent, so they inherit its terminal's environment
(TMUX_PANE, ITERM_SESSION_ID, WEZTERM_PANE, ...) and its controlling tty.
capture() records that; focus() uses it to bring the right tab or pane forward.
Everything here is best effort: it never raises, and says what it could not do.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import urllib.parse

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

def _controlling_tty(pid: int) -> str:
    """The tty of the nearest ancestor that has one. Hooks themselves usually have none."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,tty="], capture_output=True, text=True,
                             timeout=2).stdout
    except Exception:
        return ""
    procs = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
            procs[int(parts[0])] = (int(parts[1]), parts[2])
    for _ in range(12):
        if pid not in procs:
            return ""
        ppid, tty = procs[pid]
        if tty not in ("?", "??", "-", ""):
            return tty if tty.startswith("/dev/") else "/dev/" + tty
        pid = ppid
    return ""


def capture(env=None, pid=None) -> dict:
    env = os.environ if env is None else env
    term = {"program": env.get("TERM_PROGRAM", "")}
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


WORKTREES = ".worktrees"


def add_codex_worktree(directory: str, name: str):
    """git worktree add <repo>/.worktrees/<name> -b <name>, kept out of the repo's own `git status`.
    Returns (path, None) or (None, why)."""
    from . import gitinfo

    git = gitinfo.identify(directory)
    if not git:
        return None, f"not a git repository: {directory}"
    repo = git["repo"]
    path = os.path.join(repo, WORKTREES, name)
    try:
        r = subprocess.run(["git", "-C", repo, "worktree", "add", path, "-b", name], capture_output=True,
                           text=True, timeout=60, stdin=subprocess.DEVNULL)
    except Exception as e:
        return None, f"git worktree add failed: {e}"
    if r.returncode != 0:
        return None, f"git worktree add failed: {(r.stderr or r.stdout).strip()}"
    exclude = os.path.join(repo, ".git", "info", "exclude")
    try:
        if os.path.isdir(os.path.dirname(exclude)):
            text = open(exclude).read() if os.path.exists(exclude) else ""
            if f"/{WORKTREES}/" not in text.split("\n"):
                with open(exclude, "a") as f:
                    f.write(("" if text.endswith("\n") or not text else "\n") + f"/{WORKTREES}/\n")
    except OSError:
        pass
    return path, None


def new_agent_window(directory: str, agent: str, worktree: str = ""):
    """Start an agent in a new window of the "agents" tmux session (created if needed). Returns (ok, message).

    worktree: give the agent its own git worktree with that name. Claude Code makes it itself (claude -w);
    for Codex wherewasi runs git worktree add under <repo>/.worktrees/. wherewasi never removes them."""
    base = _tmux_base({})
    if not base:
        return False, "tmux is not installed (brew install tmux)"
    directory = os.path.abspath(os.path.expanduser(directory))
    if not os.path.isdir(directory):
        return False, f"no such folder: {directory}"
    name = os.path.basename(directory.rstrip("/")) or directory
    run = agent
    if worktree:
        if not re.fullmatch(r"[A-Za-z0-9._/-]+", worktree) or worktree.startswith("-") or ".." in worktree:
            return False, f"not a usable worktree name: {worktree!r}"
        name = f"{name}·{worktree}"
        if agent == "claude":
            run = f"claude -w {shlex.quote(worktree)}"
        else:
            path, why = add_codex_worktree(directory, worktree)
            if not path:
                return False, why
            directory = path
    shell = os.environ.get("SHELL") or "/bin/sh"
    # a login shell, so the agent finds its PATH; the window stays open as a shell when the agent exits
    command = f"{shlex.quote(shell)} -lc {shlex.quote(f'{run}; exec {shlex.quote(shell)} -l')}"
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


def focus(sess: dict):
    """Bring the agent's terminal forward. Returns (ok, where-or-why)."""
    term = sess.get("term") or {}
    if not term:
        return False, "no terminal recorded yet (it is recorded the next time the agent runs a hook)"
    tty = term.get("tty", "")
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
            return True, " → ".join(done + [f"{_APP_NAMES[outer]} (pick the tab yourself)"])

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
