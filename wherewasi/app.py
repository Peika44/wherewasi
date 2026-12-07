"""`wwi watch`: the inbox as a live two-pane panel, built with Textual.

Only `wwi watch` imports this module, so hooks, `ls`, `show` and `idea` stay on the standard library.
`wwi watch --plain` is the curses panel in tui.py.

Left: sessions grouped by status, two lines each. Right: the selected session's card.
↑↓/jk select · ⏎ or double-click jump to the agent's terminal · 1-9 jump to that row
space the card full screen · i catch an idea · a show ended and old sessions · q quit
"""
from __future__ import annotations

import os
import subprocess
from typing import Optional

from rich.cells import cell_len
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.markup import escape
from textual.screen import ModalScreen, Screen
from textual.widget import Widget
from textual.widgets import Input, Rule, Static

from . import cli, focus, semantics
from .i18n import t
from .tui import save_idea

# Colour only says status; everything else is a grey. Fixed dark, whatever the terminal's theme.
RED, YELLOW, GREEN = "#e5484d", "#e9b949", "#46a758"
BG, RAISED, SELECTED, LINE = "#161618", "#1e1e21", "#2a2a2e", "#3a3a40"
TEXT, BRIGHT, GREY, DIM = "#d4d4d8", "#ffffff", "#8b8b94", "#5c5c66"
STATUS_COLOR = {"needs_you": RED, "idle": YELLOW, "working": GREEN, "ended": DIM}
GROUPS = semantics.GROUPS
KEYS = (("↑↓", "选择"), ("⏎", "返回会话"), ("d", "详情"), ("Pg↑↓", "翻卡片"), ("空格", "全屏"), ("i", "想法"), ("a", "全部"), ("q", "退出"))
NARROW = 100  # below this many columns the card goes under the list


def one_line(s) -> str:
    return " ".join(str(s or "").split())


def summary_text(rows, n_ideas: int) -> Text:
    waiting = sum(st == "needs_you" for st, _ in rows)
    readable = sum(st == "idle" for st, _ in rows)
    running = sum(st == "working" for st, _ in rows)
    return Text.assemble(("● ", RED), (f"{waiting} 需处理 · {readable} 可查看", TEXT), "   ", ("● ", GREEN), (f"{running} 进行中", TEXT),
                         "   ", (f"💡 {n_ideas}", YELLOW))


def keys_text() -> Text:
    parts = []
    for n, (key, what) in enumerate(KEYS):
        if n:
            parts.append(("  ·  ", DIM))
        parts += [(f" {key} ", "#1c1c1f on #a8a8b0"), (f" {what}", GREY)]
    return Text.assemble(" ", *parts)


class SessionRow(Widget):
    """Three lines: the task, its status and what's next, then project · agent · time. The selected row gets a grey background
    and a two-cell bar in its status colour on the left."""

    def __init__(self, st: str, sess: dict, index: int, tag: str = ""):
        super().__init__(classes="row")
        self.st, self.sess, self.index, self.tag = st, sess, index, tag

    @property
    def key(self) -> str:
        return self.sess["key"]

    def update(self, st: str, sess: dict, tag: str = "") -> None:
        self.st, self.sess, self.tag = st, sess, tag
        self.refresh()

    def render(self) -> Text:
        mine = self.has_class("-selected")
        color = STATUS_COLOR.get(self.st, GREY)
        bar = Text("  ", style=f"on {color}") if mine else Text("  ")
        # the tag tells a project's sessions apart (branch or goal), as in `wwi ls`
        project = cli.join_tag(self.sess.get("project") or "?", self.tag, cli.PROJECT_MAX)
        meta = f"{project} · {self.sess.get('agent', '?')} · {cli.time_label(self.st, self.sess)}"
        first = Text.assemble(bar, (f" {self.index + 1} ", GREY),
                              (semantics.task_title(self.sess), f"bold {BRIGHT if mine else TEXT}"))
        second = Text.assemble(bar, "   ", (cli.LABEL.get(self.st, self.st) + " · ", color),
                               (one_line(cli.next_line(self.st, self.sess)), TEXT))
        third = Text.assemble(bar, "   ", (meta, GREY))
        width = max(1, self.size.width)
        for line in (first, second, third):
            line.truncate(width, overflow="ellipsis")
        return Text("\n").join([first, second, third])

    def on_click(self, event) -> None:
        self.screen.select(self.key)
        if event.chain >= 2:
            self.screen.action_jump()


class IdeaScreen(ModalScreen[Optional[str]]):
    """A box to type an idea into. Enter saves, Esc cancels. The terminal's IME composes into the Input."""

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, project: str):
        super().__init__()
        self.project = project

    def compose(self) -> ComposeResult:
        with Vertical(id="idea-box"):
            yield Static(Text.assemble((t("idea_title"), f"bold {BRIGHT}"), (f"  {self.project}", GREY)))
            yield Input(placeholder=t("idea_placeholder"), id="idea-input")
            yield Static(Text(t("idea_keys"), style=DIM))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class InboxScreen(Screen):
    BINDINGS = [
        Binding("up,k", "move(-1)", show=False),
        Binding("down,j", "move(1)", show=False),
        Binding("enter", "jump", show=False),
        Binding("space", "full", show=False),
        Binding("d", "details", show=False),
        Binding("pagedown", "scroll_card(8)", show=False),
        Binding("pageup", "scroll_card(-8)", show=False),
        Binding("i", "idea", show=False),
        Binding("a", "all", show=False),
        Binding("escape", "back", show=False),
        Binding("q", "quit", show=False),
    ] + [Binding(str(n), f"pick({n})", show=False) for n in range(1, 10)]

    def __init__(self, interval: float, show_all: bool):
        super().__init__()
        self.interval, self.show_all = interval, show_all
        self.rows = []
        self.sel = None
        self._list_shape = None
        self._card_sig = None
        self.details = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Static(Text("wherewasi", style=f"bold {BRIGHT}"), id="brand")
            yield Static(id="summary")
        with Container(id="body"):
            yield VerticalScroll(id="list", can_focus=False)
            yield VerticalScroll(id="card", can_focus=False)
        yield Static(id="msg")
        yield Static(keys_text(), id="keys")

    def on_mount(self) -> None:
        self.set_class(self.app.size.width < NARROW, "narrow")
        self.query_one("#msg").display = False
        self.call_after_refresh(self.reload)
        self.set_interval(self.interval, self.reload)

    def on_resize(self, event) -> None:
        self.set_class(event.size.width < NARROW, "narrow")

    # ------------------------------------------------------------ data

    async def reload(self) -> None:
        """Read the inbox again. The selection follows the session, not the row."""
        self.rows = cli.inbox(self.show_all)
        keys = [s["key"] for _, s in self.rows]
        if self.sel not in keys:
            self.sel = keys[0] if keys else None
        self.query_one("#summary", Static).update(summary_text(cli.inbox(False), len(cli.open_ideas())))
        await self.draw_list()
        await self.draw_card()

    async def draw_list(self) -> None:
        box = self.query_one("#list", VerticalScroll)
        shape = (self.show_all, [(st, s["key"]) for st, s in self.rows])
        tags = cli.project_tags(self.rows)
        if shape == self._list_shape:  # same sessions in the same places: update in place, no flicker
            for row, (st, sess) in zip(box.query(SessionRow), self.rows):
                row.update(st, sess, tags[sess["key"]])
        else:
            self._list_shape = shape
            widgets = []
            for name, statuses in GROUPS:
                members = [(i, st, s) for i, (st, s) in enumerate(self.rows) if st in statuses]
                if members:
                    widgets.append(Static(name, classes="group"))
                    widgets += [SessionRow(st, s, i, tags[s["key"]]) for i, st, s in members]
            if not widgets:
                widgets = [Static(t("empty"), classes="empty")]
            await box.remove_children()
            await box.mount_all(widgets)
        self.mark_selected()

    def mark_selected(self) -> None:
        for row in self.query(SessionRow):
            mine = row.key == self.sel
            if mine != row.has_class("-selected"):
                row.set_class(mine, "-selected")
            if mine:
                row.scroll_visible(animate=False)

    def selected(self):
        for st, sess in self.rows:
            if sess["key"] == self.sel:
                return st, sess
        return None, None

    async def draw_card(self, force: bool = False) -> None:
        st, sess = self.selected()
        v = cli.card_view(st, sess) if sess else None
        sig = repr((v, self.details))
        if sig == self._card_sig and not force:
            return
        self._card_sig = sig
        box = self.query_one("#card", VerticalScroll)
        await box.remove_children()
        if not v:
            box.border_title = ""
            return
        box.border_title = f"[b {BRIGHT}]{escape(v['project'])}[/]  [{GREY}]{escape(v['agent'])}[/]"
        box.border_subtitle = f"[{STATUS_COLOR.get(st, GREY)}]●[/] [{GREY}]{escape(cli.LABEL.get(st, st))} · {v['ago']}[/]"
        L = v["labels"]
        widgets = [self.field(label, value) for _, label, value in v["rows"]]
        if v["decide"]:
            widgets.append(self.field(L["decide"], v["decide"], decide=v["has_action"]))
            for i, opt in enumerate(v["options"], 1):
                widgets.append(Static(Text.assemble((f"{i}", f"bold {BRIGHT}"), ("  ", ""), (one_line(opt), TEXT)),
                                      classes="option"))
        if v["note"]:
            widgets.append(self.field(L["note"], Text.assemble((v["note"], TEXT), ("  " + t("ago", ago=v["note_ago"]), DIM))))
        if v["ideas"]:
            widgets.append(Rule(classes="sep"))
            widgets.append(Static(Text("💡 " + L["ideas"], style=f"bold {TEXT}"), classes="ideas-title"))
            for idea in v["ideas"]:
                line = Text.assemble((f"#{idea['id']:<3}", DIM), (one_line(idea["text"]), TEXT),
                                     (f"  {cli.ago(idea.get('created'))}", DIM))
                if idea.get("context"):
                    line.append(f"\n     {one_line(idea['context'])}", style=DIM)
                widgets.append(Static(line, classes="idea"))
        widgets.append(Static(Text("⏎ 返回会话，查看上下文并继续 · d 展开/收起详情", style=GREY), classes="resume"))
        if self.details:
            widgets.append(self.field("完整路径", v["cwd"]))
            widgets.append(self.field("Session ID", v["key"]))
            widgets.append(self.field("摘要来源", v["source"]))
        await box.mount_all(widgets)

    def action_scroll_card(self, delta: int) -> None:
        self.query_one("#card", VerticalScroll).scroll_relative(y=delta, animate=False)

    def action_details(self) -> None:
        self.details = not self.details
        self.run_worker(self.draw_card(force=True), exclusive=True, group="card")

    @staticmethod
    def field(label: str, value, decide: bool = False) -> Horizontal:
        value = value if isinstance(value, Text) else Text(one_line(value), style=f"bold {BRIGHT}" if decide else TEXT)
        return Horizontal(Static(label, classes="label decide" if decide else "label"),
                          Static(value, classes="value"), classes="field")

    def say(self, message: str) -> None:
        msg = self.query_one("#msg", Static)
        msg.update(Text(" " + message, style=GREY))
        msg.display = bool(message)

    # ------------------------------------------------------------ actions

    def select(self, key) -> None:
        if key and key != self.sel:
            self.sel = key
            self.say("")
            self.mark_selected()
            self.run_worker(self.draw_card(), exclusive=True, group="card")

    def action_move(self, delta: int) -> None:
        keys = [s["key"] for _, s in self.rows]
        if keys:
            i = keys.index(self.sel) if self.sel in keys else 0
            self.select(keys[max(0, min(len(keys) - 1, i + delta))])

    def action_pick(self, n: int) -> None:
        if n <= len(self.rows):
            self.select(self.rows[n - 1][1]["key"])
            self.action_jump()

    def action_jump(self) -> None:
        sess = self.selected()[1]
        if not sess:
            return
        argv = focus.attach_argv(sess)  # outside tmux (over SSH, say): attach, and come back here on detach
        if argv:
            with self.app.suspend():
                subprocess.call(argv)
            self.run_worker(self.reload(), exclusive=True, group="reload")
            return
        self.say(f"→ {sess.get('project')} …")
        self.jump(sess)

    @work(thread=True, exclusive=True, group="jump")
    def jump(self, sess: dict) -> None:
        ok, where = focus.focus(sess)  # osascript / tmux can take a moment: not on the UI thread
        self.app.call_from_thread(self.say, f"{'→' if ok else '!'} {sess.get('project')} · {sess.get('agent')}: {where}")

    def action_full(self) -> None:
        self.toggle_class("full")

    def action_back(self) -> None:
        if self.has_class("full"):
            self.remove_class("full")
        else:
            self.app.exit()

    def action_all(self) -> None:
        self.show_all = not self.show_all
        self.run_worker(self.reload(), exclusive=True, group="reload")

    def action_idea(self) -> None:
        sess = self.selected()[1]

        def saved(text) -> None:
            idea = save_idea(text or "", sess)
            if idea:
                self.say(t("idea_saved", id=idea["id"], project=idea["project"]))
                self.run_worker(self.reload(), exclusive=True, group="reload")
                self.run_worker(self.draw_card(force=True), exclusive=True, group="card")

        self.app.push_screen(IdeaScreen((sess or {}).get("project") or "inbox"), saved)

    def action_quit(self) -> None:
        self.app.exit()


class WatchApp(App):
    TITLE = "wherewasi"
    CSS = f"""
    Screen {{ background: {BG}; color: {TEXT}; }}
    #top {{ height: 1; padding: 0 1; background: {RAISED}; }}
    #brand {{ width: 1fr; }}
    #summary {{ width: auto; }}
    #body {{ layout: horizontal; height: 1fr; }}
    #list {{ width: 45%; height: 100%; padding: 0 1 0 0; }}
    #card {{ width: 55%; height: 100%; border: round {LINE}; padding: 0 1; margin: 0 1 0 0;
             border-title-align: left; border-subtitle-align: right; }}
    InboxScreen.narrow #top {{ layout: vertical; height: 2; }}
    InboxScreen.narrow #brand {{ width: 100%; }}
    InboxScreen.narrow #summary {{ width: 100%; }}
    InboxScreen.narrow #body {{ layout: vertical; }}
    InboxScreen.narrow #list {{ width: 100%; height: auto; max-height: 40%; padding: 0; }}
    InboxScreen.narrow #card {{ width: 100%; height: 1fr; margin: 0 1; }}
    InboxScreen.full #list {{ display: none; }}
    InboxScreen.full #card {{ width: 100%; margin: 0 1; }}
    VerticalScroll {{ scrollbar-size-vertical: 1; scrollbar-color: {LINE}; scrollbar-color-hover: {DIM};
                      scrollbar-color-active: {GREY}; scrollbar-background: {BG};
                      scrollbar-background-hover: {BG}; scrollbar-background-active: {BG}; }}
    .group {{ color: {GREY}; padding: 1 0 0 3; height: auto; }}
    .empty {{ color: {GREY}; padding: 1 2; }}
    SessionRow {{ height: 3; margin: 0 0 1 0; }}
    SessionRow.-selected {{ background: {SELECTED}; }}
    SessionRow:hover {{ background: {RAISED}; }}
    SessionRow.-selected:hover {{ background: {SELECTED}; }}
    .field {{ height: auto; margin: 1 0 0 0; }}
    .label {{ width: 14; color: {GREY}; }}
    .label.decide {{ color: {RED}; text-style: bold; }}
    .value {{ width: 1fr; height: auto; }}
    .option {{ width: auto; max-width: 100%; height: auto; border: round {LINE}; padding: 0 1; margin: 0 0 0 14; }}
    .sep {{ color: {LINE}; margin: 1 0 0 0; }}
    .ideas-title {{ height: auto; }}
    .idea {{ height: auto; padding: 0 0 0 1; }}
    #msg {{ height: auto; max-height: 5; color: {GREY}; }}
    .resume {{ height: auto; margin: 1 0; }}
    InboxScreen.narrow .field {{ layout: vertical; margin: 0 0 1 0; }}
    InboxScreen.narrow .option {{ margin: 0; }}
    InboxScreen.narrow .label {{ width: 100%; height: auto; }}
    InboxScreen.narrow .value {{ width: 100%; }}
    #keys {{ dock: bottom; height: auto; max-height: 3; background: {RAISED}; }}
    IdeaScreen {{ align: center middle; background: {BG} 60%; }}
    #idea-box {{ width: 70; max-width: 90%; height: auto; border: round {LINE}; background: {RAISED};
                 padding: 1 2; }}
    Input {{ border: round {LINE}; background: {BG}; color: {BRIGHT}; margin: 1 0; }}
    Input:focus {{ border: round {GREY}; background-tint: {BG} 0%; }}
    Input > .input--cursor {{ background: {TEXT}; color: {BG}; }}
    Input > .input--placeholder {{ color: {DIM}; }}
    Input > .input--selection {{ background: {LINE}; }}
    """

    def __init__(self, interval: float = 2.0, show_all: bool = False):
        super().__init__()
        self.interval, self.show_all = interval, show_all

    def on_mount(self) -> None:
        self.theme = "textual-dark"  # never follow the terminal's light/dark setting
        self.push_screen(InboxScreen(self.interval, self.show_all))

    @property
    def inbox(self) -> InboxScreen:
        return next(s for s in self.screen_stack if isinstance(s, InboxScreen))


def run(interval: float = 2.0, show_all: bool = False) -> int:
    WatchApp(interval, show_all).run()
    return 0
