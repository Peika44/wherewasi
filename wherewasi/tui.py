"""`wwi watch`: the inbox as a live panel you can drive from the keyboard (curses, stdlib only).

The list (same columns as `wwi ls`), a preview of the selected session's card under it, key hints at the bottom.
↑↓/jk select · ⏎ jump to the agent's terminal · 1-9 jump to that row · space the full card
i catch an idea · a show old sessions · q quit
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
from contextlib import redirect_stdout

from . import cli, focus, store, semantics
from .i18n import t
from .text import clip, display_width, fit, trunc

HELP = "↑↓ 选择 · ⏎ 返回会话 · d 详情 · 空格 卡片 · i 记想法 · a 全部 · q 退出"


def help_line() -> str:
    return HELP


# ---------------------------------------------------------------- pure parts (tested)

def move(rows, sel_key, delta):
    """The key of the row `delta` away from sel_key, clamped. Selection follows the session, not the row."""
    if not rows:
        return None
    keys = [s["key"] for _, s in rows]
    i = keys.index(sel_key) if sel_key in keys else 0
    return keys[max(0, min(len(keys) - 1, i + delta))]


def row_parts(i, st, sess, width, proj_w=16, project=None):
    """(number, status word, the rest) of one list row, the same columns as `wwi ls`, width display cells."""
    word = cli.status_label(st)
    pre = f"{i:>2}  "
    head = " · " + semantics.task_title(sess)
    return pre, word, fit(head, max(0, width - display_width(pre + word)))


def row_text(i, st, sess, width, proj_w=16) -> str:
    return "".join(row_parts(i, st, sess, width, proj_w))


def layout(h, n_rows, sel_index, extra=0):
    """How many list rows fit, which one comes first, and how many lines are left for the preview.

    Screen: title, header, the list, [preview], [message], key hints. The preview gives way first."""
    room = max(0, h - 3 - extra)
    shown = min(n_rows, room)
    top = 0
    if shown and sel_index >= shown:
        top = sel_index - shown + 1
    return shown, top, max(0, room - shown)


def card_lines(sess, details=False) -> list:
    buf = io.StringIO()
    with redirect_stdout(buf):  # not a tty: no colours, no escape codes
        cli.cmd_show(type("A", (), {"target": sess["key"], "details": details})())
    return buf.getvalue().splitlines()


def save_idea(text, sess):
    text = text.strip()
    if not text:
        return None
    if sess:
        context = trunc(sess.get("last_user") or sess.get("goal") or "", 120)
        return store.add_idea(text, sess.get("project", "inbox"), sess.get("cwd", ""), context, sess["key"])
    project, cwd, _ = cli._project_for(os.getcwd())
    return store.add_idea(text, project, cwd)


# ---------------------------------------------------------------- curses

class Panel:
    def __init__(self, scr, curses, interval: float, show_all: bool):
        self.scr, self.c = scr, curses
        self.interval, self.show_all = interval, show_all
        self.sel = None
        self.message = ""
        self.card = None  # lines of the full card, when space opened it
        self.typing = None  # the idea being typed
        self.rows = []
        self.details = False
        curses.curs_set(0)
        scr.keypad(True)
        scr.timeout(int(interval * 1000))
        self.setup_colors()

    def setup_colors(self):
        c = self.c
        self.status = {"needs_you": c.A_BOLD, "idle": c.A_BOLD, "working": c.A_NORMAL}
        self.sel_status = dict(self.status)
        self.grey = c.A_DIM
        self.sel_attr = c.A_REVERSE
        if not c.has_colors():
            return
        c.start_color()
        try:
            c.use_default_colors()
            bg = -1
        except c.error:
            bg = c.COLOR_BLACK
        colors = getattr(c, "COLORS", 8)
        hues = {"needs_you": c.COLOR_RED, "idle": c.COLOR_YELLOW, "working": c.COLOR_GREEN}
        for n, (st, hue) in enumerate(hues.items(), 1):
            c.init_pair(n, hue, bg)
            self.status[st] = c.color_pair(n) | c.A_BOLD
        if colors < 16:  # no grey: reverse video for the selection, status still coloured on the others
            self.sel_status = {st: c.A_REVERSE | c.A_BOLD for st in hues}
            return
        dark, white, grey = (236, 15, 245) if colors >= 256 else (8, 15, 8)
        c.init_pair(4, white, dark)
        c.init_pair(5, grey, bg)
        self.sel_attr = c.color_pair(4) | c.A_BOLD
        self.grey = c.color_pair(5)
        for n, (st, hue) in enumerate(hues.items(), 6):
            c.init_pair(n, hue, dark)
            self.sel_status[st] = c.color_pair(n) | c.A_BOLD

    def put(self, y, x, text, attr=0, width=None):
        """Write text at (y, x), cut or padded to `width` display cells (default: to the right edge)."""
        h, w = self.scr.getmaxyx()
        room = w - 1 - x
        if width is not None:
            room = min(room, width)
        if 0 <= y < h and room > 0:
            try:
                self.scr.addstr(y, x, clip(text, room), attr)
            except self.c.error:
                pass

    def selected(self):
        for st, sess in self.rows:
            if sess["key"] == self.sel:
                return st, sess
        return None, None

    def resized(self):
        """After SIGWINCH: make curses take the new size and repaint from scratch."""
        c = self.c
        try:
            size = os.get_terminal_size(sys.__stdout__.fileno())
            if (size.lines, size.columns) != self.scr.getmaxyx():
                c.resizeterm(size.lines, size.columns)
        except (OSError, ValueError, AttributeError, c.error):
            pass
        if hasattr(c, "update_lines_cols"):
            c.update_lines_cols()
        self.scr.clear()

    def draw(self):
        c = self.c
        self.rows = cli.inbox(self.show_all)
        keys = [s["key"] for _, s in self.rows]
        if self.sel not in keys:
            self.sel = keys[0] if keys else None
        try:  # a resize that arrived while we were not reading keys
            size = os.get_terminal_size(sys.__stdout__.fileno())
            if (size.lines, size.columns) != self.scr.getmaxyx():
                self.resized()
        except (OSError, ValueError, AttributeError):
            pass
        self.scr.erase()
        h, w = self.scr.getmaxyx()
        n_ideas = len(cli.open_ideas())
        right = f"💡 {n_ideas} idea{'s' if n_ideas != 1 else ''}" if n_ideas else ""
        title = " wherewasi" + (" · all" if self.show_all else "")
        self.put(0, 0, title, c.A_BOLD)
        if right:
            self.put(0, max(display_width(title) + 2, w - 2 - display_width(right)), right)

        bottom = []  # the lines above the key hints
        if self.typing is not None:
            proj = (self.selected()[1] or {}).get("project") or "inbox"
            bottom = [(f" 💡 ({proj}) {self.typing}▏   {t('idea_keys')}", c.A_BOLD)]
        elif self.message:
            bottom = [(" " + self.message, 0)]

        if self.card is not None and self.selected()[1]:
            self.card = card_lines(self.selected()[1], self.details)
            for y, line in enumerate(self.card[: max(0, h - 3 - len(bottom))], 2):
                self.put(y, 1, line, c.A_BOLD if y == 2 else 0)
        elif not self.rows:
            self.put(2, 1, t("empty"))
        else:
            self.draw_list(h, w, len(bottom))

        for n, (text, attr) in enumerate(bottom):
            self.put(h - 1 - len(bottom) + n, 0, text, attr)
        self.put(h - 1, 0, " " + help_line(), self.grey)
        self.scr.refresh()

    def draw_list(self, h, w, extra):
        sel_i = [s["key"] for _, s in self.rows].index(self.sel)
        # Build grouped display lines while keeping selection tied to session keys.
        entries = []
        selected_line = 0
        for group, states in semantics.GROUPS:
            members = [(i, st, sess) for i, (st, sess) in enumerate(self.rows) if st in states]
            if not members:
                continue
            entries.append((group, self.grey))
            for i, st, sess in members:
                mine = i == sel_i
                if mine:
                    selected_line = len(entries)
                attr = self.sel_attr if mine else 0
                entries.append((("▶ " if mine else "  ") + f"{i + 1} " + semantics.task_title(sess), attr))
                entries.append(("    " + cli.LABEL[st] + " · " + cli.next_line(st, sess), self.status.get(st, attr)))
                entries.append(("    " + f"{sess.get('project', '?')} · {sess.get('agent', '?')} · "
                                + cli.time_label(st, sess), self.grey))
        room = max(1, h - 3 - extra)
        list_room = min(len(entries), max(4, room // 2)) if room >= 12 else room
        top = max(0, min(selected_line - 1, len(entries) - list_room))
        for n, (line, attr) in enumerate(entries[top:top + list_room], 1):
            self.put(n, 0, line, attr)
        y = 1 + list_room
        if room - list_room >= 2:
            self.put(y, 0, "─" * (w - 1), self.grey)
            for n, line in enumerate(card_lines(self.rows[sel_i][1], self.details)[:room - list_room - 1]):
                self.put(y + 1 + n, 1, line)

    def jump(self, sess):
        if not sess:
            return
        argv = focus.attach_argv(sess)  # outside tmux: attach to the agent's pane, back here on detach
        if argv:
            self.c.def_prog_mode()
            self.c.endwin()
            subprocess.call(argv)
            self.c.reset_prog_mode()
            self.scr.clear()
            return
        ok, where = focus.focus(sess)
        self.message = f"{'→' if ok else '!'} {sess.get('project')} · {sess.get('agent')}: {where}"

    def key_typing(self, k):
        c = self.c
        if k in ("\n", "\r", c.KEY_ENTER):
            idea = save_idea(self.typing, self.selected()[1])
            self.message = t("idea_saved", id=idea["id"], project=idea["project"]) if idea else ""
            self.typing = None
        elif k in ("\x1b",):
            self.typing = None
        elif k in (c.KEY_BACKSPACE, "\x7f", "\b"):
            self.typing = self.typing[:-1]
        elif isinstance(k, str) and k.isprintable():
            self.typing += k

    def key(self, k) -> bool:
        """Handle one key. False means quit."""
        c = self.c
        if self.typing is not None:
            self.key_typing(k)
            return True
        if k == "d":
            self.details = not self.details
            if self.card is not None:
                self.card = card_lines(self.selected()[1], self.details)
            return True
        if k == "i":
            self.typing = ""
            return True
        if self.card is not None:
            if k in ("\n", "\r", c.KEY_ENTER):
                self.jump(self.selected()[1])
            self.card = None
            return True
        if k in ("q", "\x1b"):
            return False
        if k in (c.KEY_UP, "k"):
            self.sel = move(self.rows, self.sel, -1)
            self.message = ""
        elif k in (c.KEY_DOWN, "j"):
            self.sel = move(self.rows, self.sel, 1)
            self.message = ""
        elif k in ("\n", "\r", c.KEY_ENTER):
            self.jump(self.selected()[1])
        elif isinstance(k, str) and k in "123456789" and int(k) <= len(self.rows):
            self.sel = self.rows[int(k) - 1][1]["key"]
            self.jump(self.selected()[1])
        elif k == " " and self.selected()[1]:
            self.card = card_lines(self.selected()[1], self.details)
        elif k == "a":
            self.show_all = not self.show_all
        return True

    def run(self):
        while True:
            self.draw()
            try:
                k = self.scr.get_wch()
            except self.c.error:  # timeout: just refresh
                continue
            except KeyboardInterrupt:
                return
            if k == self.c.KEY_RESIZE:
                self.resized()
                continue
            if not self.key(k):
                return


def run(interval: float = 2.0, show_all: bool = False) -> int:
    import curses
    import locale

    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    curses.wrapper(lambda scr: Panel(scr, curses, interval, show_all).run())
    return 0
