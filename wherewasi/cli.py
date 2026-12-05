"""wwi: one inbox for every coding agent you have running."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time

from . import __version__, hooks, install, store
from .text import display_width, fit, has_cjk, trunc

ORDER = {"needs_you": 0, "idle": 1, "working": 2}
LABEL = {"needs_you": "WAITING", "idle": "YOUR TURN", "working": "RUNNING"}
COLOR = {"needs_you": "31", "idle": "33", "working": "32"}


def _color(s: str, code: str) -> str:
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return s
    return f"\033[{code}m{s}\033[0m"


def _dim(s: str) -> str:
    return _color(s, "2")


def ago(ts) -> str:
    if not ts:
        return "-"
    s = int(time.time() - ts)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h"
    return f"{s // 86400}d"


def live_status(sess: dict) -> str:
    """Hooks can't see every resume (e.g. you approved a permission or typed into Codex).
    If the agent's log moved after it stopped, it is running again."""
    status = sess.get("status", "idle")
    since = sess.get("status_since") or 0
    watch = None
    if sess.get("agent") == "codex":
        watch = sess.get("rollout_path")
    elif status == "needs_you" and sess.get("waiting_reason"):
        watch = sess.get("transcript_path")
    if status != "working" and watch:
        try:
            if os.path.getmtime(watch) > since + 5:
                return "working"
        except OSError:
            pass
    return status


def inbox(show_all: bool = False):
    rows = []
    for sess in store.load_sessions().values():
        st = live_status(sess)
        if not show_all and st == "idle" and time.time() - sess.get("updated", 0) > 86400:
            continue
        rows.append((st, sess))
    rows.sort(key=lambda r: (ORDER.get(r[0], 3), -(r[1].get("status_since") or 0)))
    return rows


def next_line(st: str, sess: dict) -> str:
    card = sess.get("card") or {}
    if st == "working":
        return "… " + (sess.get("last_user") or card.get("goal") or "")
    if card.get("decide"):
        return card["decide"]
    if sess.get("waiting_reason"):
        return sess["waiting_reason"]
    if sess.get("note"):
        return "✎ " + sess["note"]
    return card.get("done") or sess.get("last_user") or ""


def cmd_ls(args) -> int:
    rows = inbox(args.all)
    if not rows:
        print("No agent sessions yet. Run `wwi install`, then use Claude Code or Codex as usual.")
        return 0
    width = shutil.get_terminal_size((100, 20)).columns
    proj_w = min(18, max(display_width(s.get("project", "")) for _, s in rows) + 1)
    head = f" #  {'STATUS':<10}{'AGO':>4}  {'AGENT':<7}{fit('PROJECT', proj_w)} NEXT"
    print(_dim(head))
    rest = max(20, width - display_width(head) + 4)
    for i, (st, sess) in enumerate(rows, 1):
        label = _color(f"{LABEL.get(st, st):<10}", COLOR.get(st, "0"))
        print(f"{i:>2}  {label}{ago(sess.get('status_since')):>4}  {sess.get('agent', '?'):<7}"
              f"{fit(sess.get('project', '?'), proj_w)} {fit(next_line(st, sess), rest).rstrip()}")
    print(_dim("\n`wwi show N` for the full card · `wwi note \"…\"` to leave yourself a note"))
    return 0


def _resolve(target):
    rows = inbox(show_all=True)
    if not rows:
        return None, None
    visible = inbox(show_all=False)  # the numbering `wwi ls` printed
    if target is None:
        return (visible or rows)[0]
    if target.isdigit() and 1 <= int(target) <= len(visible):
        return visible[int(target) - 1]
    for st, sess in rows:
        if sess["key"].split(":", 1)[-1].startswith(target) or sess.get("project") == target:
            return st, sess
    return None, None


def cmd_show(args) -> int:
    st, sess = _resolve(args.target)
    if not sess:
        print("No such session. `wwi ls` lists them.")
        return 1
    card = sess.get("card") or {}
    zh = has_cjk(" ".join(str(v) for v in card.values()) + (sess.get("goal") or ""))
    L = (dict(goal="目标", done="刚做完", blocked="卡在", decide="要你决定", note="你的笔记", asked="你上次说")
         if zh else dict(goal="Goal", done="Just did", blocked="Stuck on", decide="You decide", note="Your note",
                         asked="You last said"))
    print(_color(f"{sess.get('project')} · {sess.get('agent')} · {LABEL.get(st, st)} ({ago(sess.get('status_since'))})",
                 COLOR.get(st, "1")))
    print(_dim(sess.get("cwd", "")))
    print()
    pad = 10 if zh else 13

    def row(label, value):
        if value:
            print(f"{fit(label, pad)}{value}")

    row(L["goal"], card.get("goal") or sess.get("goal"))
    last = sess.get("last_user") or ""
    row(L["asked"], last if last not in (card.get("goal"), sess.get("goal")) else "")
    row(L["done"], card.get("done"))
    row(L["blocked"], card.get("blocked") or sess.get("waiting_reason"))
    row(L["decide"], card.get("decide"))
    for i, opt in enumerate(card.get("options") or [], 1):
        print(f"{' ' * pad}  {i}) {opt}")
    if sess.get("note"):
        row(L["note"], f"{sess['note']}  {_dim('(' + ago(sess.get('note_at')) + ' ago)')}")
    print()
    print(_dim(f"card: {sess.get('card_source', '-')} · session {sess['key']}"))
    return 0


def cmd_note(args) -> int:
    text = " ".join(args.text).strip()
    if args.to:
        _, sess = _resolve(args.to)
    else:
        cwd = os.getcwd()
        here = [s for _, s in inbox(True) if s.get("cwd") == cwd]
        here.sort(key=lambda s: -s.get("updated", 0))
        sess = here[0] if here else None
        if not sess:
            print("No session for this folder. Use `wwi note --to N \"…\"`.")
            return 1
    if not sess:
        print("No such session.")
        return 1
    store.update_session(sess["key"], {"note": text, "note_at": time.time()})
    print(f"Noted on {sess.get('project')} · {sess.get('agent')}: {trunc(text, 80) or '(cleared)'}")
    return 0


def cmd_watch(args) -> int:
    try:
        while True:
            print("\033[2J\033[H", end="")
            cmd_ls(args)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


def cmd_install(args) -> int:
    targets = ["claude", "codex"] if args.agent == "all" else [args.agent]
    for t in targets:
        print(install.install_claude() if t == "claude" else install.install_codex())
    print("Restart running agents so they load the new hooks. Then `wwi` shows your inbox.")
    return 0


def cmd_uninstall(args) -> int:
    targets = ["claude", "codex"] if args.agent == "all" else [args.agent]
    for t in targets:
        print(install.uninstall_claude() if t == "claude" else install.uninstall_codex())
    return 0


def cmd_clear(args) -> int:
    n = store.delete_older_than(args.older_than)
    print(f"Removed {n} session(s).")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    # Hooks and the worker take raw argv (Codex appends a JSON payload; --chain carries a command).
    if argv[:1] == ["hook"] and len(argv) >= 2:
        return hooks.run_hook(argv[1], argv[2:])
    if argv[:1] == ["_work"] and len(argv) >= 3:
        try:
            hooks.work(argv[1], int(argv[2]), "--notify" in argv)
        except Exception:
            store.log_error("worker")
        return 0

    p = argparse.ArgumentParser(prog="wwi", description="One inbox for all your coding agents.")
    p.add_argument("--version", action="version", version=f"wherewasi {__version__}")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("ls", help="list sessions, the ones waiting on you first")
    s.add_argument("-a", "--all", action="store_true", help="include old finished sessions")
    s.set_defaults(func=cmd_ls)

    s = sub.add_parser("show", help="the full where-was-I card for one session")
    s.add_argument("target", nargs="?", help="number from `wwi ls`, session id prefix or project name")
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("note", help="leave yourself a note on the session in this folder")
    s.add_argument("--to", help="number from `wwi ls`, session id prefix or project name")
    s.add_argument("text", nargs="*")
    s.set_defaults(func=cmd_note)

    s = sub.add_parser("watch", help="keep the inbox open and refreshing")
    s.add_argument("-a", "--all", action="store_true")
    s.add_argument("-n", "--interval", type=float, default=2.0)
    s.set_defaults(func=cmd_watch)

    for name, fn in (("install", cmd_install), ("uninstall", cmd_uninstall)):
        s = sub.add_parser(name, help=f"{name} hooks for Claude Code and/or Codex")
        s.add_argument("agent", nargs="?", default="all", choices=["all", "claude", "codex"])
        s.set_defaults(func=fn)

    s = sub.add_parser("clear", help="forget old sessions")
    s.add_argument("--older-than", type=float, default=1.0, metavar="DAYS")
    s.set_defaults(func=cmd_clear)

    args = p.parse_args(argv)
    if not getattr(args, "func", None):
        args = p.parse_args(["ls"])
    return args.func(args)
