"""Two agents getting in each other's way: in the same folder, or editing the same files in two worktrees.

Only sessions that are running or waiting for your next prompt count. Overlap uses each checkout's
uncommitted changes (gitinfo.dirty_files, cached for 30 s); this never runs inside a hook.
"""
from __future__ import annotations

import os

from . import gitinfo
from .text import has_cjk

ACTIVE = ("working", "idle")


def _zh(sess) -> bool:
    card = sess.get("card") or {}
    return has_cjk(" ".join(str(v) for v in card.values()) + (sess.get("goal") or "") + (sess.get("last_user") or ""))


def find(rows, title=lambda s: s.get("project", "?"), now=None) -> dict:
    """key -> [{"kind": "same_dir" | "overlap", "other": title, "files": [...], "text": what to show}]"""
    active = [s for st, s in rows if st in ACTIVE and s.get("cwd")]
    out = {}

    def add(sess, item):
        zh = _zh(sess)
        if item["kind"] == "same_dir":
            item["text"] = "同一目录有两个 agent" if zh else "two agents in the same folder"
        else:
            item["text"] = f"和 {item['other']} 改了同一批文件" if zh else f"editing the same files as {item['other']}"
        out.setdefault(sess["key"], []).append(item)

    # / and the home folder (unless it is a repo) aren't projects: agents started there for a quick
    # question share them harmlessly
    not_projects = {"/", os.path.realpath(os.path.expanduser("~"))}
    by_dir = {}
    for s in active:
        d = os.path.realpath(s["cwd"])
        if d not in not_projects or s.get("git"):
            by_dir.setdefault(d, []).append(s)
    for group in by_dir.values():
        if len(group) > 1:
            for s in group:
                others = [title(o) for o in group if o is not s]
                add(s, {"kind": "same_dir", "other": ", ".join(others), "files": []})

    by_repo = {}
    for s in active:
        git = s.get("git") or {}
        if git.get("repo") and git.get("toplevel"):
            by_repo.setdefault(git["repo"], []).append(s)
    for group in by_repo.values():
        tops = {s["git"]["toplevel"] for s in group}
        if len(tops) < 2:
            continue  # all in one checkout: the same-folder check covers what matters
        dirty = {}
        for t in tops:
            try:
                dirty[t] = set(gitinfo.dirty_files(t, now))
            except Exception:
                dirty[t] = set()  # can't tell for this checkout: no overlap warning, the others still count
        for s in group:
            for o in group:
                a, b = s["git"]["toplevel"], o["git"]["toplevel"]
                if a == b:
                    continue
                files = sorted(dirty[a] & dirty[b])
                if files:
                    add(s, {"kind": "overlap", "other": title(o), "files": files})
    return out
