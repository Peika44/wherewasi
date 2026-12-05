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

MARK = "wherewasi"
CLAUDE_EVENTS = ("UserPromptSubmit", "Stop", "Notification")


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
    return [sys.executable, "-m", MARK, "hook", agent]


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
    cmd = " ".join(shlex.quote(a) for a in hook_command("claude"))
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
    if not added:
        return f"= Claude Code: already installed in {p}"
    p.parent.mkdir(parents=True, exist_ok=True)
    _backup(p)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return f"+ Claude Code: added {', '.join(added)} hooks to {p}"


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


def install_codex() -> str:
    p = codex_config_path()
    text = p.read_text("utf-8") if p.exists() else ""
    lines = text.splitlines()
    top = _top_level_end(lines)
    ours = hook_command("codex")
    for i in range(top):
        if re.match(r"^\s*notify\s*=", lines[i]):
            if MARK in lines[i]:
                return f"= Codex: already installed in {p}"
            m = _NOTIFY_LINE.match(lines[i])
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
