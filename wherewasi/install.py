"""Add or remove wherewasi's hooks in Claude Code and Codex config files (with backups)."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
import time
from pathlib import Path

from . import self_command

MARK = "wherewasi"
CLAUDE_EVENTS = ("UserPromptSubmit", "Stop", "Notification", "SessionStart", "SessionEnd")


def claude_settings_path() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude")
    return Path(base) / "settings.json"


def codex_config_path() -> Path:
    base = os.environ.get("CODEX_HOME") or (Path.home() / ".codex")
    return Path(base) / "config.toml"


def _backup(p: Path) -> None:
    if p.exists():
        shutil.copy2(p, p.with_name(p.name + f".wwi-backup-{time.strftime('%Y%m%d-%H%M%S')}"))


def hook_command(agent: str) -> list:
    return self_command("hook", agent)


def _upgrade(argv, agent: str):
    """argv with a hook of the old form, `python -m wherewasi hook AGENT`, replaced: that one imports from the
    project folder. Also inside another tool's argument that holds a command as JSON (--previous-notify)."""
    old = ["-m", MARK, "hook", agent]
    out, i = list(argv), 1
    while i < len(out):
        if out[i:i + 4] == old:
            out[i - 1:i + 4] = hook_command(agent)
        i += 1
    for i, arg in enumerate(out):
        if isinstance(arg, str) and arg.startswith("[") and MARK in arg:
            try:
                inner = json.loads(arg)
            except ValueError:
                continue
            if isinstance(inner, list) and _upgrade(inner, agent) != inner:
                out[i] = json.dumps(_upgrade(inner, agent), ensure_ascii=False)
    return out


def _upgrade_hooks(hooks) -> int:
    """The same for the shell commands of a Claude Code style hooks table. How many changed."""
    changed = 0
    for groups in hooks.values() if isinstance(hooks, dict) else ():
        for h in (h for g in groups for h in g.get("hooks", [])):
            try:
                argv = shlex.split(h.get("command", ""))
            except ValueError:
                continue
            if argv[1:] == ["-m", MARK, "hook", "claude"]:
                h["command"] = shlex.join(hook_command("claude"))
                changed += 1
    return changed


# ---------------------------------------------------------------- Claude Code

def install_claude() -> str:
    p = claude_settings_path()
    data = {}
    if p.exists():
        try:
            data = json.loads(p.read_text("utf-8") or "{}")
        except json.JSONDecodeError as e:
            return f"! {p} is not valid JSON ({e}); not touching it"
    hooks = data.setdefault("hooks", {})
    cmd = shlex.join(hook_command("claude"))
    upgraded = _upgrade_hooks(hooks)
    added = []
    for event in CLAUDE_EVENTS:
        groups = hooks.setdefault(event, [])
        if any(MARK in h.get("command", "") for g in groups for h in g.get("hooks", [])):
            continue
        group = {"hooks": [{"type": "command", "command": cmd}]}
        if event == "Notification":
            group = {"matcher": "", **group}
        groups.append(group)
        added.append(event)
    if not added and not upgraded:
        return f"= Claude Code: already installed in {p}"
    p.parent.mkdir(parents=True, exist_ok=True)
    _backup(p)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    done = [f"added {', '.join(added)} hooks"] if added else []
    done += [f"made {upgraded} older hooks safe in untrusted folders"] if upgraded else []
    return f"+ Claude Code: {', '.join(done)} in {p}"


def uninstall_claude() -> str:
    p = claude_settings_path()
    if not p.exists():
        return f"= Claude Code: {p} does not exist"
    data = json.loads(p.read_text("utf-8") or "{}")
    hooks = data.get("hooks") or {}
    removed = 0
    for event in list(hooks):
        new_groups = []
        for g in hooks[event]:
            kept = [h for h in g.get("hooks", []) if MARK not in h.get("command", "")]
            removed += len(g.get("hooks", [])) - len(kept)
            if kept:
                new_groups.append({**g, "hooks": kept})
        if new_groups:
            hooks[event] = new_groups
        else:
            del hooks[event]
    if not hooks:
        data.pop("hooks", None)
    if not removed:
        return "= Claude Code: nothing to remove"
    _backup(p)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return f"- Claude Code: removed {removed} hooks from {p}"


# ---------------------------------------------------------------- Codex

_NOTIFY_LINE = re.compile(r"^\s*notify\s*=\s*(\[.*\])\s*(#.*)?$")


def _toml_array(items) -> str:
    return "[" + ", ".join(json.dumps(str(i), ensure_ascii=False) for i in items) + "]"


def _top_level_end(lines) -> int:
    for i, line in enumerate(lines):
        if re.match(r"^\s*\[", line):
            return i
    return len(lines)


def _upgrade_codex_hooks() -> str:
    """Codex may have copied Claude Code's hooks into its own hooks.json. It runs only the commands you approved,
    so a changed one waits for you."""
    p = codex_config_path().with_name("hooks.json")
    try:
        data = json.loads(p.read_text("utf-8"))
        changed = _upgrade_hooks(data.get("hooks"))
    except (OSError, ValueError, AttributeError, TypeError):
        return ""
    if not changed:
        return ""
    _backup(p)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return f"\n! Codex: updated {changed} hooks in {p}. Open `codex`, run /hooks and approve them: until then they don't run"


def install_codex() -> str:
    p = codex_config_path()
    text = p.read_text("utf-8") if p.exists() else ""
    lines = text.splitlines()
    top = _top_level_end(lines)
    ours = hook_command("codex")
    for i in range(top):
        if re.match(r"^\s*notify\s*=", lines[i]):
            m = _NOTIFY_LINE.match(lines[i])
            if MARK in lines[i]:
                try:
                    old = json.loads(m.group(1)) if m else []
                except ValueError:
                    old = []
                new = _upgrade(old, "codex")
                if new == old:
                    return f"= Codex: already installed in {p}" + _upgrade_codex_hooks()
                _backup(p)
                lines[i] = f"notify = {_toml_array(new)}" + (f"  {m.group(2)}" if m.group(2) else "")
                p.write_text("\n".join(lines) + "\n", "utf-8")
                return f"+ Codex: made the older notify safe in untrusted folders in {p}" + _upgrade_codex_hooks()
            try:
                old = json.loads(m.group(1)) if m else None
            except Exception:
                old = None
            if not isinstance(old, list):
                return (f"! Codex: {p} already has a multi-line or unusual `notify`. Add this yourself:\n"
                        f"  notify = {_toml_array(ours + ['--chain'])[:-1]}, <your old command…>]")
            _backup(p)
            lines[i] = f"notify = {_toml_array(ours + ['--chain'] + old)}  # {MARK} (chains your old notify)"
            p.write_text("\n".join(lines) + "\n", "utf-8")
            return f"+ Codex: wrapped your existing notify in {p} (it still runs)"
    _backup(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = [f"# added by {MARK}", f"notify = {_toml_array(ours)}"]
    p.write_text("\n".join(new + lines) + "\n", "utf-8")
    return f"+ Codex: added notify to {p}"


def uninstall_codex() -> str:
    p = codex_config_path()
    if not p.exists():
        return f"= Codex: {p} does not exist"
    lines = p.read_text("utf-8").splitlines()
    out, changed = [], False
    for line in lines:
        if line.strip() == f"# added by {MARK}":
            changed = True
            continue
        if re.match(r"^\s*notify\s*=", line) and MARK in line:
            changed = True
            m = _NOTIFY_LINE.match(line)
            arr = json.loads(m.group(1)) if m else []
            if "--chain" in arr:
                old = arr[arr.index("--chain") + 1 :]
                if old:
                    out.append(f"notify = {_toml_array(old)}")
            continue
        out.append(line)
    if not changed:
        return "= Codex: nothing to remove"
    _backup(p)
    p.write_text("\n".join(out) + ("\n" if out else ""), "utf-8")
    return f"- Codex: removed notify from {p}"


# ---------------------------------------------------------------- wwi:// link handler

APP_ID = "dev.wherewasi.links"
_LSREGISTER = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework"
               "/Support/lsregister")


def _links_marker() -> Path:
    from . import store

    return store.home() / "links-installed"


def links_app_path() -> Path:
    return Path(os.environ.get("WWI_APPS_DIR") or (Path.home() / "Applications")) / "wherewasi.app"


def linux_desktop_path() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")
    return Path(base) / "applications" / "wherewasi-links.desktop"


def _applescript_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def handler_command() -> list:
    return self_command("_open")


def install_links() -> str:
    """Register a handler for wwi://go/<session> so links in `wwi ls` jump to the agent's terminal."""
    import subprocess

    cmd = " ".join(shlex.quote(a) for a in handler_command())
    if sys.platform == "darwin":
        if not shutil.which("osacompile"):
            return "! links: osacompile not found; `wwi go N` still works"
        import plistlib

        app = links_app_path()
        app.parent.mkdir(parents=True, exist_ok=True)
        if app.exists():
            shutil.rmtree(app)
        source = ("on open location theURL\n"
                  f"  do shell script {_applescript_str(cmd + ' ')} & quoted form of theURL\n"
                  "end open location\n")
        r = subprocess.run(["osacompile", "-o", str(app), "-e", source], capture_output=True, text=True)
        if r.returncode != 0:
            return f"! links: osacompile failed: {r.stderr.strip()}"
        info_path = app / "Contents" / "Info.plist"
        with open(info_path, "rb") as f:
            info = plistlib.load(f)
        info.update({
            "CFBundleIdentifier": APP_ID,
            "CFBundleName": "wherewasi",
            "LSUIElement": True,
            "CFBundleURLTypes": [{"CFBundleURLName": "wherewasi link", "CFBundleURLSchemes": ["wwi"]}],
        })
        with open(info_path, "wb") as f:
            plistlib.dump(info, f)
        subprocess.run(["codesign", "--force", "--sign", "-", str(app)], capture_output=True)
        if os.path.exists(_LSREGISTER):
            subprocess.run([_LSREGISTER, "-f", str(app)], capture_output=True)
        _links_marker().write_text(str(app), "utf-8")
        return f"+ links: wwi:// opens via {app} (macOS may ask once to let it control your terminal)"
    if sys.platform.startswith("linux"):
        p = linux_desktop_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("[Desktop Entry]\nType=Application\nName=wherewasi links\nNoDisplay=true\n"
                     f"Exec={cmd} %u\nMimeType=x-scheme-handler/wwi;\n", "utf-8")
        if shutil.which("xdg-mime"):
            subprocess.run(["xdg-mime", "default", p.name, "x-scheme-handler/wwi"], capture_output=True)
        _links_marker().write_text(str(p), "utf-8")
        return f"+ links: wwi:// opens via {p}"
    return "= links: not supported on this platform; `wwi go N` may still work"


def uninstall_links() -> str:
    removed = []
    for p in (links_app_path(), linux_desktop_path()):
        if p.exists():
            if p.is_dir():
                import subprocess

                if sys.platform == "darwin" and os.path.exists(_LSREGISTER):
                    subprocess.run([_LSREGISTER, "-u", str(p)], capture_output=True)
                shutil.rmtree(p)
            else:
                p.unlink()
            removed.append(str(p))
    marker = _links_marker()
    if marker.exists():
        marker.unlink()
    return f"- links: removed {', '.join(removed)}" if removed else "= links: nothing to remove"
