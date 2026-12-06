"""wwi: one inbox for every coding agent you have running."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time

from . import __version__, conflicts, focus, gitinfo, hooks, install, store
from .text import display_width, fit, has_cjk, strip_wrappers, trunc

ORDER = {"needs_you": 0, "idle": 1, "working": 2, "ended": 4}
LABEL = {"needs_you": "WAITING", "idle": "YOUR TURN", "working": "RUNNING", "ended": "ENDED"}
COLOR = {"needs_you": "31", "idle": "33", "working": "32", "ended": "2"}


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
    if status == "ended":
        return status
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


def with_identity(sess: dict) -> dict:
    """project = the main repository's name, so every worktree of a repo is one project. Sessions recorded
    before wherewasi knew about worktrees get it worked out from their folder."""
    if "git" in sess:  # recorded by a hook that knows about worktrees; {} outside git
        git = sess["git"]
    else:
        git = gitinfo.identify_cached(sess["cwd"]) if sess.get("cwd") else None
    return dict(sess, project=git["project"], git=git) if git else sess


def title(sess: dict) -> str:
    """oura · fix-login: the project, then the worktree's name or the branch."""
    label = gitinfo.label(sess.get("git"))
    project = sess.get("project") or "?"
    return f"{project} · {label}" if label else project


def inbox(show_all: bool = False):
    rows = []
    for sess in store.load_sessions().values():
        sess = with_identity(sess)
        st = live_status(sess)
        if not show_all and st == "ended":
            continue
        if not show_all and st == "idle" and time.time() - sess.get("updated", 0) > 86400:
            continue
        rows.append((st, sess))
    rows.sort(key=lambda r: (ORDER.get(r[0], 3), -(r[1].get("status_since") or 0)))
    try:
        found = conflicts.find(rows, title)
    except Exception:
        store.log_error("conflicts")
        found = {}
    for _, sess in rows:
        sess["warnings"] = found.get(sess["key"], [])
    return rows


def user_text(sess: dict, field: str) -> str:
    """last_user or goal without the agents' wrapper tags (sessions saved before they were stripped have them)."""
    return strip_wrappers(sess.get(field) or "")


def next_line(st: str, sess: dict) -> str:
    warn = sess.get("warnings") or []
    if warn:
        rest = _next_line(st, sess)
        return f"⚠ {warn[0]['text']}" + (f" · {rest}" if rest else "")
    return _next_line(st, sess)


def _next_line(st: str, sess: dict) -> str:
    card = sess.get("card") or {}
    if st == "working":
        return "… " + (user_text(sess, "last_user") or card.get("goal") or "")
    if card.get("decide"):
        return card["decide"]
    if sess.get("waiting_reason"):
        return sess["waiting_reason"]
    if sess.get("note"):
        return "✎ " + sess["note"]
    return card.get("done") or user_text(sess, "last_user")


def project_width(rows) -> int:
    return min(28, max([display_width(title(s)) for _, s in rows] + [7]) + 1)


def ls_header(proj_w: int) -> str:
    """The grey column header `wwi ls` and `wwi watch` both print."""
    return f" #  {'STATUS':<10}{'AGO':>4}  {'AGENT':<7}{fit('PROJECT', proj_w)} NEXT"


def cmd_ls(args) -> int:
    rows = inbox(args.all)
    n_ideas = len(open_ideas())
    idea_hint = f"💡 {n_ideas} open idea{'s' if n_ideas != 1 else ''} · `wwi ideas`" if n_ideas else ""
    if not rows:
        print("No agent sessions yet. Run `wwi install`, then use Claude Code or Codex as usual.")
        if idea_hint:
            print(idea_hint)
        return 0
    width = shutil.get_terminal_size((100, 20)).columns
    proj_w = project_width(rows)
    head = ls_header(proj_w)
    print(_dim(head))
    rest = max(20, width - display_width(head) + 4)
    links = focus.links_enabled()
    for i, (st, sess) in enumerate(rows, 1):
        label = _color(f"{LABEL.get(st, st):<10}", COLOR.get(st, "0"))
        project = fit(title(sess), proj_w)
        if links and sess.get("term"):
            project = focus.hyperlink(project, focus.url_for(sess["key"]))
        print(f"{i:>2}  {label}{ago(sess.get('status_since')):>4}  {sess.get('agent', '?'):<7}"
              f"{project} {fit(next_line(st, sess), rest).rstrip()}")
    print()
    if idea_hint:
        print(idea_hint)
    jump = "click a project or `wwi go N`" if links else "`wwi go N`"
    print(_dim(f"`wwi show N` for the full card · {jump} to jump to its terminal · "
               "`++ idea` in Claude Code or `wwi idea \"…\"` to catch a thought"))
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
        if sess["key"] == target:
            return st, sess
    for st, sess in rows:
        if sess["key"].split(":", 1)[-1].startswith(target) or target in (sess.get("project"), title(sess)):
            return st, sess
    return None, None


def card_view(st: str, sess: dict) -> dict:
    """What a card says, for `wwi show` and `wwi watch`: labels in the session's language, the rows that have values."""
    card = sess.get("card") or {}
    zh = has_cjk(" ".join(str(v) for v in card.values()) + (sess.get("goal") or ""))
    L = (dict(goal="目标", done="刚做完", blocked="卡在", decide="要你决定", note="你的笔记", asked="你上次说",
              ideas="这个项目的想法")
         if zh else dict(goal="Goal", done="Just did", blocked="Stuck on", decide="You decide", note="Your note",
                         asked="You last said", ideas="Ideas for this project"))
    goal = strip_wrappers(card.get("goal") or "") or user_text(sess, "goal")
    last = user_text(sess, "last_user")
    warn_rows = []
    for w in sess.get("warnings") or []:
        files = w.get("files") or []
        shown = ", ".join(files[:8]) + (f" (+{len(files) - 8})" if len(files) > 8 else "")
        warn_rows.append(("warning", "⚠", w["text"] + (f"：{shown}" if zh and files else f": {shown}" if files else "")))
    rows = warn_rows + [(k, L[k], v) for k, v in (
        ("goal", goal),
        ("asked", last if last not in (goal, user_text(sess, "goal")) else ""),
        ("done", card.get("done")),
        ("blocked", card.get("blocked") or sess.get("waiting_reason")),
    ) if v]
    return {
        "zh": zh, "labels": L, "rows": rows,
        "decide": card.get("decide") or "", "options": list(card.get("options") or []),
        "note": sess.get("note") or "", "note_ago": ago(sess.get("note_at")),
        "ideas": open_ideas(sess.get("project")),
        "project": sess.get("project") or "?", "title": title(sess), "agent": sess.get("agent") or "?", "cwd": sess.get("cwd") or "",
        "status": st, "ago": ago(sess.get("status_since")), "source": sess.get("card_source", "-"), "key": sess["key"],
    }


def cmd_show(args) -> int:
    st, sess = _resolve(args.target)
    if not sess:
        print("No such session. `wwi ls` lists them.")
        return 1
    v = card_view(st, sess)
    L = v["labels"]
    head = _color(f"{v['title']} · {v['agent']} · {LABEL.get(st, st)} ({v['ago']})", COLOR.get(st, "1"))
    if focus.links_enabled() and sess.get("term"):
        head = focus.hyperlink(head, focus.url_for(sess["key"]))
    print(head)
    print(_dim(v["cwd"]))
    print()
    pad = 10 if v["zh"] else 13

    def row(label, value):
        if value:
            print(f"{fit(label, pad)}{value}")

    for _, label, value in v["rows"]:
        row(label, value)
    row(L["decide"], v["decide"])
    for i, opt in enumerate(v["options"], 1):
        print(f"{' ' * pad}  {i}) {opt}")
    if v["note"]:
        row(L["note"], f"{v['note']}  {_dim('(' + v['note_ago'] + ' ago)')}")
    if v["ideas"]:
        print()
        print(f"💡 {L['ideas']}")
        print_ideas(v["ideas"], show_project=False)
    print()
    print(_dim(f"card: {v['source']} · session {v['key']}"))
    return 0


def cmd_go(args) -> int:
    st, sess = _resolve(args.target)
    if not sess:
        print("No such session. `wwi ls` lists them.")
        return 1
    if sys.stdin.isatty() and sys.stdout.isatty():
        argv = focus.attach_argv(sess)  # outside tmux, e.g. over SSH: become the tmux client
        if argv:
            sys.stdout.flush()
            os.execvp(argv[0], argv)
    ok, where = focus.focus(sess)
    print(f"{'→' if ok else '!'} {sess.get('project')} · {sess.get('agent')}: {where}")
    return 0 if ok else 1


def cmd_new(args) -> int:
    ok, msg = focus.new_agent_window(args.dir, args.agent, args.worktree or "")
    if not ok:
        print(f"! {msg}")
        return 1
    print(f"→ {msg}")
    if not os.environ.get("TMUX"):
        print(_dim(f"`tmux attach -t {focus.AGENTS_SESSION}` to watch it; `wwi go N` jumps there later."))
    return 0


def open_url(url: str) -> int:
    """Called by the wwi:// link handler. Only ever focuses an existing session."""
    key = focus.key_from_url(url)
    sess = store.get_session(key) if key else None
    if not sess:
        return 1
    ok, where = focus.focus(sess)
    if not ok:
        from . import notify

        notify.send(f"wherewasi: {sess.get('project')}", where)
    return 0 if ok else 1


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


def _project_for(cwd: str):
    """Which project a folder belongs to: its git repo (any worktree of it), else a known agent session's
    folder, else the inbox. The session, when there is one in that checkout, gives the idea its context."""
    cwd = os.path.abspath(cwd)
    sessions = sorted(store.load_sessions().values(), key=lambda s: -len(s.get("cwd") or ""))
    git = gitinfo.identify(cwd)
    if git:
        top = git["toplevel"]
        inside = [s for s in sessions if s.get("cwd") and _within(os.path.realpath(s["cwd"]), top)]
        latest = max(inside, key=lambda x: x.get("updated", 0)) if inside else None
        return git["project"], top, latest
    for s in sessions:
        sc = s.get("cwd") or ""
        if sc and (cwd == sc or cwd.startswith(sc.rstrip("/") + "/")):
            same = [x for x in sessions if x.get("cwd") == sc]
            latest = max(same, key=lambda x: x.get("updated", 0))
            return with_identity(latest).get("project") or os.path.basename(sc), sc, latest
    git = gitinfo.identify(cwd)
    if git:
        return git["project"], git["toplevel"], None
    return "inbox", cwd, None


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def open_ideas(project=None):
    ideas = [i for i in store.load_ideas() if not i.get("done_at")]
    return [i for i in ideas if project is None or i.get("project") == project]


def cmd_idea(args) -> int:
    text = " ".join(args.text).strip()
    if not text:
        try:
            text = input("💡 ").strip()
        except (EOFError, KeyboardInterrupt):
            return 1
    if not text:
        return 1
    project, cwd, sess = _project_for(os.getcwd())
    if args.project:
        project, sess = args.project, None
    context = ""
    if sess:
        context = trunc(sess.get("last_user") or sess.get("goal") or "", 120)
    idea = store.add_idea(text, project, cwd, context, sess["key"] if sess else "")
    print(f"💡 #{idea['id']} saved ({project})")
    return 0


def print_ideas(ideas, show_project=True) -> None:
    for i in ideas:
        proj = fit(i.get("project", ""), 15) if show_project else ""
        mark = "✓ " if i.get("done_at") else ""
        line = f"{i['id']:>3}  {proj}{ago(i.get('created')):>4}  {mark}{i['text']}"
        print(line)
        if i.get("context"):
            print(_dim(" " * (11 + (15 if show_project else 0)) + f"while: {i['context']}"))


def cmd_ideas(args) -> int:
    if args.action == "done":
        ids = [int(x) for x in args.ids if x.isdigit()]
        done = store.mark_ideas_done(ids)
        for i in done:
            print(f"✓ #{i['id']} {trunc(i['text'], 60)}")
        if not done:
            print("Nothing marked. `wwi ideas` shows the numbers.")
        return 0
    ideas = store.load_ideas() if args.all else open_ideas()
    if args.project:
        ideas = [i for i in ideas if i.get("project") == args.project]
    if not ideas:
        print("No ideas yet. In Claude Code type `++ your idea`; anywhere else, `wwi idea \"…\"`.")
        return 0
    ideas.sort(key=lambda i: (i.get("project", ""), i["id"]))
    print(_dim(f"{'#':>3}  {fit('PROJECT', 15)}{'AGO':>4}  IDEA"))
    print_ideas(ideas)
    print(_dim("\n`wwi ideas done 3 5` when you've dealt with them"))
    return 0


def cmd_watch(args) -> int:
    """The Textual panel; --plain (or no Textual) the curses one; not a terminal, a reprinting `wwi ls`."""
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    try:
        if interactive and not args.plain:
            try:
                from . import app
            except ImportError:
                app = None
            if app:
                return app.run(args.interval, args.all)
        if interactive:
            try:
                from . import tui

                return tui.run(args.interval, args.all)
            except ImportError:  # no curses (Windows): fall back to the plain loop
                pass
        while True:
            print("\033[2J\033[H", end="")
            cmd_ls(args)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


def new_topic() -> str:
    import secrets
    import string

    return "wwi-" + "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(24))


def cmd_phone(args) -> int:
    from . import notify

    if args.action == "test":
        cfg = store.load_config()
        if not cfg.get("ntfy_topic"):
            print("No phone set up yet. Run `wwi phone setup` first.")
            return 1
        err = notify.ntfy_post(cfg, "wherewasi", "Test push: your agents can reach this phone.", "default", ["tada"])
        if err:
            print(f"! The push didn't go through: {err}")
            return 1
        print(f"→ Sent to {cfg['ntfy_server'].rstrip('/')}/{cfg['ntfy_topic']}. It should be on your phone now.")
        return 0

    cfg = store.load_config()
    topic = args.topic or ("" if args.new_topic else cfg.get("ntfy_topic")) or new_topic()
    backends = list(cfg.get("notify_backends") or ["desktop"])
    if "ntfy" not in backends:
        backends.append("ntfy")
    updates = {"notify_backends": backends, "ntfy_topic": topic}
    if args.server:
        updates["ntfy_server"] = args.server.rstrip("/")
    if args.token is not None:
        updates["ntfy_token"] = args.token
    if args.detail:
        updates["ntfy_detail"] = args.detail
    store.save_config(updates)
    cfg = store.load_config()
    url = f"{cfg['ntfy_server'].rstrip('/')}/{topic}"
    print(f"Phone pushes go to ntfy topic {topic}")
    print(_dim("On a public server the topic name works like a password: anyone who knows it can read your pushes."))
    print()
    print(f"Subscribe: {url}")
    if sys.stdout.isatty() and not os.environ.get("NO_COLOR"):
        from . import qr

        modules = qr.encode(url)
        if modules:
            print()
            for line in qr.render(modules):
                print("  " + line)
    print()
    print("In the ntfy app: + → subscribe to topic → enter the topic"
          + ("" if cfg["ntfy_server"].rstrip("/") == "https://ntfy.sh" else f" and server {cfg['ntfy_server']}")
          + ", or scan the code.")
    if cfg.get("ntfy_detail") == "full":
        print("Pushes include the question and options (ntfy_detail: full).")
    else:
        print("Pushes say only which project needs you. `wwi phone setup --detail full` adds the question text.")
    print("`wwi phone test` sends a test push.")
    return 0


_INSTALLERS = {"claude": (install.install_claude, install.uninstall_claude),
               "codex": (install.install_codex, install.uninstall_codex),
               "links": (install.install_links, install.uninstall_links)}


def cmd_install(args) -> int:
    targets = list(_INSTALLERS) if args.agent == "all" else [args.agent]
    for t in targets:
        print(_INSTALLERS[t][0]())
    if args.agent != "links":
            print("Restart running agents so they load the new hooks. Then `wwi` shows your inbox.")
    return 0


def cmd_uninstall(args) -> int:
    targets = list(_INSTALLERS) if args.agent == "all" else [args.agent]
    for t in targets:
        print(_INSTALLERS[t][1]())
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
    if argv[:1] == ["_push"] and len(argv) >= 2:
        from . import notify

        notify.push_session(store.get_session(argv[1]))  # never raises
        return 0
    if argv[:1] == ["_open"] and len(argv) >= 2:
        try:
            return open_url(argv[1])
        except Exception:
            store.log_error("open")
            return 1

    p = argparse.ArgumentParser(prog="wwi", description="One inbox for all your coding agents.")
    p.add_argument("--version", action="version", version=f"wherewasi {__version__}")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("ls", help="list sessions, the ones waiting on you first")
    s.add_argument("-a", "--all", action="store_true", help="include old finished sessions")
    s.set_defaults(func=cmd_ls)

    s = sub.add_parser("show", help="the full where-was-I card for one session")
    s.add_argument("target", nargs="?", help="number from `wwi ls`, session id prefix or project name")
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("go", help="jump to the terminal tab or pane the agent runs in")
    s.add_argument("target", nargs="?", help="number from `wwi ls`, session id prefix or project name")
    s.set_defaults(func=cmd_go)

    s = sub.add_parser("new", help="start an agent in a new window of the 'agents' tmux session")
    s.add_argument("dir", help="the project folder")
    s.add_argument("agent", nargs="?", default="claude", choices=["claude", "codex"])
    s.add_argument("--worktree", "-w", metavar="NAME", help="give the agent its own git worktree (never removed)")
    s.set_defaults(func=cmd_new)

    s = sub.add_parser("note", help="leave yourself a note on the session in this folder")
    s.add_argument("--to", help="number from `wwi ls`, session id prefix or project name")
    s.add_argument("text", nargs="*")
    s.set_defaults(func=cmd_note)

    s = sub.add_parser("idea", help="catch a thought before it's gone (tagged with the project you're in)")
    s.add_argument("--project", "-p", help="file it under this project instead")
    s.add_argument("text", nargs="*")
    s.set_defaults(func=cmd_idea)

    s = sub.add_parser("ideas", help="list open ideas, or `wwi ideas done 3 5`")
    s.add_argument("action", nargs="?", choices=["done"])
    s.add_argument("ids", nargs="*")
    s.add_argument("-a", "--all", action="store_true", help="include ideas marked done")
    s.add_argument("--project", "-p")
    s.set_defaults(func=cmd_ideas)

    s = sub.add_parser("watch", help="the inbox as a live panel: arrows to pick, Enter to jump, i for an idea")
    s.add_argument("-a", "--all", action="store_true")
    s.add_argument("-n", "--interval", type=float, default=2.0)
    s.add_argument("--plain", action="store_true", help="the simpler curses panel (no Textual)")
    s.set_defaults(func=cmd_watch)

    s = sub.add_parser("phone", help="push notifications to your phone through ntfy: `wwi phone setup`, `wwi phone test`")
    s.add_argument("action", choices=["setup", "test"])
    s.add_argument("--server", help="ntfy server (default https://ntfy.sh)")
    s.add_argument("--topic", help="use this topic instead of a random one")
    s.add_argument("--new-topic", action="store_true", help="make a new random topic even if one is set")
    s.add_argument("--token", help="access token, for a server of your own")
    s.add_argument("--detail", choices=["minimal", "full"], help="minimal (default): just who needs you")
    s.set_defaults(func=cmd_phone)

    for name, fn in (("install", cmd_install), ("uninstall", cmd_uninstall)):
        s = sub.add_parser(name, help=f"{name} hooks for Claude Code and/or Codex, and the wwi:// link handler")
        s.add_argument("agent", nargs="?", default="all", choices=["all", "claude", "codex", "links"])
        s.set_defaults(func=fn)

    s = sub.add_parser("clear", help="forget old sessions")
    s.add_argument("--older-than", type=float, default=1.0, metavar="DAYS")
    s.set_defaults(func=cmd_clear)

    args = p.parse_args(argv)
    if not getattr(args, "func", None):
        args = p.parse_args(["ls"])
    return args.func(args)
