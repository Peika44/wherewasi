"""`wwi watch`: the inbox as a live panel you can drive from the keyboard (curses, stdlib only).

↑↓/jk select · ⏎ jump to the agent's terminal · 1-9 jump to that row · space the card
i catch an idea · a show old sessions · q quit
"""
from __future__ import annotations

import io
import os
import time
from contextlib import redirect_stdout

from . import cli, focus, store
from .text import display_width, fit, trunc

HELP = "↑↓ select  ⏎ jump  space card  i idea  a all  q quit"


# ---------------------------------------------------------------- pure parts (tested)

def move(rows, sel_key, delta):
    """The key of the row `delta` away from sel_key, clamped. Selection follows the session, not the row."""
    if not rows:
        return None
    keys = [s["key"] for _, s in rows]
    i = keys.index(sel_key) if sel_key in keys else 0
    return keys[max(0, min(len(keys) - 1, i + delta))]


def row_text(i, st, sess, width) -> str:
    label = f"{cli.LABEL.get(st, st):<10}"
    head = f"{i:>2}  {label}{cli.ago(sess.get('status_since')):>4}  {sess.get('agent', '?'):<7}" \
           f"{fit(sess.get('project', '?'), 16)} "
    return head + fit(cli.next_line(st, sess), max(0, width - display_width(head)))


def card_lines(sess) -> list:
    buf = io.StringIO()
    with redirect_stdout(buf):  # not a tty: no colours, no escape codes
        cli.cmd_show(type("A", (), {"target": sess["key"]})())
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
        self.card = None  # lines of the card being shown
        self.typing = None  # the idea being typed
        self.rows = []
        curses.curs_set(0)
        scr.keypad(True)
        scr.timeout(int(interval * 1000))
        self.attr = {"needs_you": curses.A_BOLD, "idle": curses.A_BOLD, "working": curses.A_NORMAL}
        if curses.has_colors():
            curses.start_color()
            try:
                curses.use_default_colors()
                bg = -1
            except curses.error:
                bg = curses.COLOR_BLACK
            for n, color in ((1, curses.COLOR_RED), (2, curses.COLOR_YELLOW), (3, curses.COLOR_GREEN)):
                curses.init_pair(n, color, bg)
            self.attr = {"needs_you": curses.color_pair(1) | curses.A_BOLD,
                         "idle": curses.color_pair(2) | curses.A_BOLD,
                         "working": curses.color_pair(3)}

    def put(self, y, x, text, attr=0):
        h, w = self.scr.getmaxyx()
        if 0 <= y < h and x < w - 1:
            try:
                self.scr.addstr(y, x, fit(text, w - 1 - x).rstrip() if attr == 0 else fit(text, w - 1 - x), attr)
            except self.c.error:
                pass

    def selected(self):
        for st, sess in self.rows:
            if sess["key"] == self.sel:
                return st, sess
        return None, None

    def draw(self):
        c = self.c
        self.rows = cli.inbox(self.show_all)
        if self.sel not in [s["key"] for _, s in self.rows]:
            self.sel = self.rows[0][1]["key"] if self.rows else None
        self.scr.erase()
        h, w = self.scr.getmaxyx()
        n_ideas = len(cli.open_ideas())
        right = f"💡 {n_ideas} idea{'s' if n_ideas != 1 else ''}" if n_ideas else ""
        title = " wherewasi" + (" · all" if self.show_all else "")
        self.put(0, 0, title, c.A_BOLD)
        if right:
            self.put(0, max(len(title) + 2, w - 2 - display_width(right)), right)

        if self.card is not None:
            for y, line in enumerate(self.card[: h - 3], 2):
                self.put(y, 1, line)
            self.put(h - 1, 0, " ⏎ jump  i idea  any other key: back", c.A_DIM)
        elif not self.rows:
            self.put(2, 1, "No agent sessions yet. Use Claude Code or Codex and they show up here.")
        else:
            for i, (st, sess) in enumerate(self.rows[: h - 4], 1):
                y = i + 1
                mine = sess["key"] == self.sel
                self.put(y, 0, "▶" if mine else " ", c.A_BOLD)
                text = row_text(i, st, sess, w - 3)
                self.put(y, 2, text, (c.A_REVERSE if mine else 0) | self.attr.get(st, 0))

        if self.typing is not None:
            proj = (self.selected()[1] or {}).get("project") or "inbox"
            self.put(h - 2, 0, f" 💡 ({proj}) {self.typing}▏", c.A_BOLD)
            self.put(h - 1, 0, " ⏎ save  esc cancel", c.A_DIM)
        elif self.card is None:
            if self.message:
                self.put(h - 2, 0, " " + self.message)
            self.put(h - 1, 0, " " + HELP, c.A_DIM)
        self.scr.refresh()

    def jump(self, sess):
        if not sess:
            return
        ok, where = focus.focus(sess)
        self.message = f"{'→' if ok else '!'} {sess.get('project')} · {sess.get('agent')}: {where}"

    def key_typing(self, k):
        c = self.c
        if k in ("\n", "\r", c.KEY_ENTER):
            idea = save_idea(self.typing, self.selected()[1])
            self.message = f"💡 #{idea['id']} saved ({idea['project']})" if idea else ""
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
        elif k in (c.KEY_DOWN, "j"):
            self.sel = move(self.rows, self.sel, 1)
        elif k in ("\n", "\r", c.KEY_ENTER):
            self.jump(self.selected()[1])
        elif isinstance(k, str) and k in "123456789" and int(k) <= len(self.rows):
            self.sel = self.rows[int(k) - 1][1]["key"]
            self.jump(self.selected()[1])
        elif k == " " and self.selected()[1]:
            self.card = card_lines(self.selected()[1])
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
