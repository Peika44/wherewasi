"""wwi: one inbox for every coding agent you have running."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

from . import __version__, focus, hooks, i18n, install, store, semantics
from .text import codex_turn_ended, display_width, fit, has_cjk, strip_wrappers, trunc, wrap

ORDER = {"needs_you": 0, "idle": 1, "working": 2, "ended": 4}
LABEL = semantics.LABEL


def status_label(st: str) -> str:
    return LABEL.get(st, st)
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


def claude_ttys():
    """The terminals live Claude Code processes run in, or None when that can't be told.

    The pids come from ~/.claude/sessions/<pid>.json; ps says which are alive and on which tty. The session
    ids in those files are not used: they are an undocumented format and are reported to lag after /clear.
    None means nothing is hidden on a guess: no pid files, ps failed, or any file that doesn't look as
    expected (a format change would otherwise leave out live processes and hide their sessions)."""
    base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude")) / "sessions"
    pids = set()
    for p in base.glob("*.json"):
        pid = _pid_file(p)
        if pid is None:
            return None
        pids.add(pid)
    if not pids:
        return None
    ttys = focus.process_ttys()
    if not ttys:
        return None
    return {ttys[pid] for pid in pids if pid in ttys}


def _pid_file(p: Path):
    """The pid in a <pid>.json Claude Code wrote, or None unless it is a small regular file (not a link or a
    FIFO), whose "pid" is a plausible number that matches its name."""
    try:
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 64 * 1024:
            return None
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):  # swapped for something else since lstat
                return None
            data = json.loads(f.read(64 * 1024).decode("utf-8"))
    except Exception:
        return None
    pid = data.get("pid") if isinstance(data, dict) else None
    if isinstance(pid, int) and not isinstance(pid, bool) and 0 < pid < 2 ** 31 and p.stem == str(pid):
        return pid
    return None


def gone_claude_sessions(sessions, live_ttys) -> set:
    """Keys of Claude sessions that can't be running any more, though no SessionEnd said so (a closed
    terminal, a crash, a /resume). A terminal runs one Claude at a time: a session is gone when no Claude
    runs in its terminal, or when a newer session has been seen in that terminal since."""
    if live_ttys is None:
        return set()
    newest = {}  # tty -> the session updated last there
    for s in sessions:
        tty = (s.get("term") or {}).get("tty")
        if s.get("agent") == "claude" and not s.get("app") and s.get("status") != "ended" and tty:
            if tty not in newest or s.get("updated", 0) > newest[tty].get("updated", 0):
                newest[tty] = s
    gone = set()
    for s in sessions:
        tty = (s.get("term") or {}).get("tty")
        if s.get("agent") == "claude" and not s.get("app") and s.get("status") != "ended" and tty:
            if tty not in live_ttys or newest[tty]["key"] != s["key"]:
                gone.add(s["key"])
    return gone


def live_status(sess: dict, gone=frozenset()) -> str:
    """Hooks can't see every resume (e.g. you approved a permission or typed into Codex).
    If the agent's log moved after it stopped, it is running again.
    gone: keys from gone_claude_sessions(), shown as ended."""
    status = semantics.status(sess)
    if status == "ended":
        return status
    if sess.get("key") in gone:
        return "ended"
    since = sess.get("status_since") or 0
    if status == "working" and (sess.get("hooked") or sess.get("prompted")) and codex_turn_ended(sess.get("rollout_path") or "", since):
        return "idle"
    watch = None
    if sess.get("agent") == "codex" and not sess.get("hooked"):  # hooks say when a turn starts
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
    sessions = list(store.load_sessions().values())
    gone = gone_claude_sessions(sessions, claude_ttys())
    for sess in sessions:
        if not show_all and semantics.auxiliary_reason(sess):
            continue
        st = live_status(sess, gone)
        if not show_all and st == "ended":
            continue
        if not show_all and st == "idle" and time.time() - sess.get("updated", 0) > 86400:
            continue
        rows.append((st, sess))
    rows.sort(key=lambda r: (ORDER.get(r[0], 3), -(r[1].get("status_since") or 0)))
    return rows


def user_text(sess: dict, field: str) -> str:
    """last_user or goal without the agents' wrapper tags (sessions saved before they were stripped have them)."""
    return strip_wrappers(sess.get(field) or "")


def time_label(st, sess):
    # updated includes notes and worker writes, so never use it as agent activity.
    if st == "needs_you":
        stamp = sess.get("status_since")
        return f"已等 {ago(stamp)}" if stamp else "等待时长未知"
    stamp = sess.get("activity_at") or sess.get("status_since")
    if st == "working" and sess.get("status") != "working":
        return "日志有活动"
    return f"更新于 {ago(stamp)} 前" if stamp else "更新时间未知"


def next_line(st: str, sess: dict) -> str:
    ask, _ = semantics.action(sess) if st == "needs_you" else ("", [])
    if ask:
        return semantics.brief(ask, 90)
    value, source = semantics.progress(sess, st)
    return ("回复节选：" if source == "reply" else "") + semantics.brief(value, 80)


PROJECT_MAX = 25  # display columns for "project tag" in `wwi ls`
TAG_MAX = 14


def project_tags(rows) -> dict:
    """key -> a tag that tells apart the sessions of a project listed more than once: the branch when they
    aren't all on one, else the start of the goal. "" for a project listed once."""
    by_project = {}
    for _, s in rows:
        by_project.setdefault(s.get("project") or "?", []).append(s)
    tags = {}
    for sessions in by_project.values():
        branches = {s.get("branch") or "" for s in sessions}
        by_branch = len(sessions) > 1 and len(branches) > 1
        named = [b for b in branches if b]
        for s in sessions:
            tag = ""
            if len(sessions) > 1:
                branch = s.get("branch") or ""
                shared = max((shared_prefix([branch, other]) for other in named if other != branch), key=len,
                             default="")
                tag = (by_branch and short_branch(branch, shared)) or user_text(s, "goal")
            tags[s["key"]] = (wrap(tag, TAG_MAX, max_lines=1) or [""])[0]
    return tags


def shared_prefix(branches) -> str:
    """The start branch names share, up to the last / - _ or . in it ("feature/payment-")."""
    if len(branches) < 2:
        return ""
    common = os.path.commonprefix(branches)
    cut = max(common.rfind(ch) for ch in "/-_.")
    return common[: cut + 1]


def short_branch(branch: str, shared: str) -> str:
    """A branch too long for its tag without the part its siblings share: "…alpha", not "feature/payme…"."""
    if display_width(branch) <= TAG_MAX or not shared or not branch.startswith(shared) or branch == shared:
        return branch
    return "…" + branch[len(shared):]


def join_tag(project: str, tag: str, width: int) -> str:
    """project and tag in at most width columns: the project name gives way, never the tag."""
    if not tag:
        return fit(project, width).rstrip()
    room = max(4, width - display_width(tag) - 1)
    return f"{fit(project, room).rstrip()} {tag}"


def project_labels(rows) -> dict:
    """key -> what the PROJECT column says."""
    tags = project_tags(rows)
    return {s["key"]: join_tag(s.get("project") or "?", tags[s["key"]], PROJECT_MAX) for _, s in rows}


def project_width(rows, labels=None) -> int:
    labels = labels or project_labels(rows)
    return max([display_width(labels.get(s["key"], "")) for _, s in rows] + [7]) + 1


def ls_header(proj_w: int) -> str:
    """The grey column header `wwi ls` and `wwi watch` both print."""
    return f" #  {'STATUS':<10}{'AGO':>4}  {'AGENT':<7}{fit('PROJECT', proj_w)} NEXT"


def cmd_ls(args) -> int:
    rows = inbox(args.all)
    n_ideas = len(open_ideas())
    idea_hint = i18n.t("ls_ideas", n=n_ideas, s="s" if n_ideas != 1 else "") if n_ideas else ""
    if not rows:
        print(i18n.t("ls_empty"))
        if idea_hint:
            print(idea_hint)
        return 0
    width = shutil.get_terminal_size((100, 20)).columns
    links = focus.links_enabled()
    tags = project_tags(rows)
    for group, states in semantics.GROUPS:
        members = [(i, st, sess) for i, (st, sess) in enumerate(rows, 1) if st in states]
        if not members:
            continue
        print(_dim(group))
        for i, st, sess in members:
            # fit() collapses whitespace, so the indent goes on after it
            title = fit(semantics.task_title(sess), width - 4).rstrip()
            if links and (sess.get("term") or sess.get("app")):
                title = focus.hyperlink(title, focus.url_for(sess["key"]))
            print(f"{i:>2}  " + _color(title, "1"))
            print("    " + _color(fit(LABEL[st], 12).rstrip(), COLOR.get(st, "0")) + " · "
                  + fit(next_line(st, sess), max(1, width - 7 - display_width(LABEL[st]))).rstrip())
            project = join_tag(sess.get("project") or "?", tags[sess["key"]], PROJECT_MAX)
            print("    " + _dim(fit(f"{project} · {sess.get('agent', '?')} · {time_label(st, sess)}", width - 4).rstrip()))
    print()
    if idea_hint:
        print(idea_hint)
    print(_dim(i18n.t("ls_hint")))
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
        if sess["key"].split(":", 1)[-1].startswith(target) or sess.get("project") == target:
            return st, sess
    return None, None


def card_view(st: str, sess: dict) -> dict:
    """What a card says, for `wwi show` and `wwi watch`: labels in the session's language, the rows that have values."""
    title = semantics.task_title(sess)
    progress, source = semantics.progress(sess, st)
    decide, options = semantics.action(sess) if st == "needs_you" else ("", [])
    zh = semantics.is_zh(sess)
    L = (dict(goal="最近任务", done="已有进展", reply="回复原文", blocked="卡在", decide="需要你做",
              none="未识别到明确待办", note="你的笔记", ideas="这个项目的想法")
         if zh else dict(goal="Latest task", done="Progress", reply="Agent said", blocked="Stuck on",
                         decide="You need to", none="No clear action found", note="Your note",
                         ideas="Ideas for this project"))
    card = semantics.current_card(sess)
    blocked = semantics.brief(card.get("blocked"), 180)
    if blocked in (semantics.brief(progress, 180), semantics.brief(decide, 180)):
        blocked = ""  # never repeat a line just to fill the card
    rows = [("goal", L["goal"], title), ("done", L["reply"] if source == "reply" else L["done"], progress)]
    if blocked:
        rows.append(("blocked", L["blocked"], blocked))
    return {
        "zh": zh, "labels": L, "rows": rows,
        "decide": decide or L["none"], "has_action": bool(decide), "options": options,
        "note": sess.get("note") or "", "note_ago": ago(sess.get("note_at")),
        "ideas": open_ideas(sess.get("project"), sess.get("cwd") or ""),
        "project": sess.get("project") or "?", "agent": sess.get("agent") or "?", "cwd": sess.get("cwd") or "",
        "status": st, "ago": time_label(st, sess), "source": sess.get("card_source", "-"), "key": sess["key"],
    }


def cmd_show(args) -> int:
    st, sess = _resolve(args.target)
    if not sess:
        print("No such session. `wwi ls` lists them.")
        return 1
    v = card_view(st, sess)
    L = v["labels"]
    width = max(40, min(shutil.get_terminal_size((100, 20)).columns, 110))
    title = fit(f"{v['project']} · {v['agent']} · {status_label(st)} ({v['ago']})", width).rstrip()
    title = _color(title, COLOR.get(st, "1"))
    if focus.links_enabled() and (sess.get("term") or sess.get("app")):
        title = focus.hyperlink(title, focus.url_for(sess["key"]))
    print(title)
    if getattr(args, "details", False):
        print(_dim(v["cwd"]))
    print()
    pad = max(display_width(lab) for lab in [r[1] for r in v["rows"]] + [L["decide"], L["note"]]) + 2

    def row(label, value, max_lines=0, after=""):
        """label, then the value wrapped under itself (never back to column 0)."""
        for n, line in enumerate(wrap(value, width - pad, max_lines)):
            print(f"{fit(label if n == 0 else '', pad)}{line}")
        if after:
            print(f"{' ' * pad}{after}")

    for key, label, value in v["rows"]:
        row(label, value, max_lines=2 if key == "asked" else 0)  # what you said last can be a whole paste
    if v["decide"]:
        row(L["decide"], v["decide"])
    for i, opt in enumerate(v["options"], 1):
        for n, line in enumerate(wrap(opt, width - pad - 5)):
            print(f"{' ' * pad}  {f'{i})' if n == 0 else '  '} {line}")
    if v["note"]:
        row(L["note"], v["note"], after=_dim(f"({v['note_ago']} ago)"))
    if v["ideas"]:
        print()
        print(f"💡 {L['ideas']}")
        print_ideas(v["ideas"], show_project=False, width=width)
    print()
    if getattr(args, "details", False):
        print(_dim(fit(f"card: {v['source']} · session {v['key']}", width).rstrip()))
    target = args.target if args.target and ":" not in str(args.target) else "<编号>"  # never echo a session ID
    hint = f"⏎ 或 wwi go {target} 返回会话" + ("" if getattr(args, "details", False) else " · d / --details 看路径和会话 ID")
    print(_dim(fit(hint, width).rstrip()))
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
    ok, msg = focus.new_agent_window(args.dir, args.agent)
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
    """Which project a folder belongs to: a known agent session's folder, else the git root, else the inbox."""
    cwd = os.path.abspath(cwd)
    sessions = sorted(store.load_sessions().values(), key=lambda s: -len(s.get("cwd") or ""))
    for s in sessions:
        sc = s.get("cwd") or ""
        if sc and (cwd == sc or cwd.startswith(sc.rstrip("/") + "/")):
            same = [x for x in sessions if x.get("cwd") == sc]
            latest = max(same, key=lambda x: x.get("updated", 0))
            return latest.get("project") or os.path.basename(sc), sc, latest
    d = cwd
    while d and d != os.path.dirname(d):
        if os.path.exists(os.path.join(d, ".git")):
            return os.path.basename(d), d, None
        d = os.path.dirname(d)
    return "inbox", cwd, None


def open_ideas(project=None, cwd=None):
    ideas = [i for i in store.load_ideas() if not i.get("done_at")]
    if cwd is not None:
        # Existing records already contain cwd; no destructive migration needed.
        # An absent path cannot safely identify one of several same-name projects.
        return [i for i in ideas if cwd and i.get("cwd")
                and os.path.realpath(i["cwd"]) == os.path.realpath(cwd)
                and (project is None or i.get("project") == project)]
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


def print_ideas(ideas, show_project=True, width=0) -> None:
    """width: cut each line to it (0: as long as it is)."""
    cut = (lambda s: fit(s, width).rstrip()) if width else (lambda s: s)
    for i in ideas:
        proj = fit(i.get("project", ""), 15) if show_project else ""
        mark = "✓ " if i.get("done_at") else ""
        print(cut(f"{i['id']:>3}  {proj}{ago(i.get('created')):>4}  {mark}{i['text']}"))
        if i.get("context"):
            print(_dim(cut(" " * (11 + (15 if show_project else 0)) + f"while: {i['context']}")))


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
    if argv[:1] == ['remote']:
        from .remote import main as remote_main
        return remote_main(argv[1:])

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
    s.add_argument("--details", action="store_true", help="show path, session ID and summary source")
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("go", help="jump to the terminal tab or pane the agent runs in")
    s.add_argument("target", nargs="?", help="number from `wwi ls`, session id prefix or project name")
    s.set_defaults(func=cmd_go)

    s = sub.add_parser("new", help="start an agent in a new window of the 'agents' tmux session")
    s.add_argument("dir", help="the project folder")
    s.add_argument("agent", nargs="?", default="claude", choices=["claude", "codex"])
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
