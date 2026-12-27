"""The words wherewasi shows: one name per status everywhere (ls, show, watch, notifications), and the panel's text.

The language is the config key `lang` (or WWI_LANG): en, zh, or auto (the default), which follows the locale:
the first of LC_ALL, LC_MESSAGES and LANG that is set. Only wherewasi's own words follow it: a card is written, and labelled, in the language
you use with the agent.
"""
from __future__ import annotations

import os

from . import store

STATUS = {
    "en": {"needs_you": "NEEDS YOU", "idle": "YOUR TURN", "working": "RUNNING", "ended": "ENDED"},
    "zh": {"needs_you": "在等你", "idle": "轮到你", "working": "在跑", "ended": "已结束"},
}


UI = {
    "en": {
        "waiting": "waiting on you", "running": "running", "ended": "ended",
        "k_select": "select", "k_jump": "jump", "k_space": "space", "k_full": "full card", "k_idea": "idea",
        "k_all": "all", "k_quit": "quit",
        "idea_title": "💡 Idea", "idea_placeholder": "whatever it is", "idea_keys": "⏎ save · esc cancel",
        "idea_saved": "💡 #{id} saved ({project})",
        "empty": "No agent sessions yet. Use Claude Code or Codex and they show up here.",
        "ago": "{ago} ago",
        "ls_empty": "No agent sessions yet. Run `wwi install`, then use Claude Code or Codex as usual.",
        "ls_ideas": "💡 {n} open idea{s} · `wwi ideas`",
        "ls_hint": "`wwi show N` card · `wwi go N` jump there · `wwi idea \"…\"` save a thought",
    },
    "zh": {
        "waiting": "等你", "running": "在跑", "ended": "已结束",
        "k_select": "选择", "k_jump": "跳过去", "k_space": "空格", "k_full": "卡片全屏", "k_idea": "记想法",
        "k_all": "全部", "k_quit": "退出",
        "idea_title": "💡 记想法", "idea_placeholder": "想到什么写什么", "idea_keys": "⏎ 保存 · esc 取消",
        "idea_saved": "💡 #{id} 已记下（{project}）",
        "empty": "还没有 agent 会话。用 Claude Code 或 Codex，它们会出现在这里。",
        "ago": "{ago}前",
        "ls_empty": "还没有 agent 会话。先运行 `wwi install`，然后照常用 Claude Code 或 Codex。",
        "ls_ideas": "💡 {n} 条想法 · `wwi ideas`",
        "ls_hint": "`wwi show N` 看卡片 · `wwi go N` 跳过去 · `wwi idea \"…\"` 记想法",
    },
}


def lang() -> str:
    want = store.load_config().get("lang")
    want = want.strip().lower() if isinstance(want, str) else "auto"  # anything else: as if unset
    if want in UI:
        return want
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var)
        if value:
            return "zh" if value.lower().startswith("zh") else "en"
    return "en"


def status(st: str) -> str:
    return STATUS[lang()].get(st, st)


def phrase(st: str) -> str:
    """The status inside a sentence ("garden-log · codex needs you"): the same words as status(), in lower case."""
    word = STATUS[lang()].get(st) or STATUS[lang()]["idle"]
    return word.lower()


def t(key: str, **kw) -> str:
    s = UI[lang()][key]
    return s.format(**kw) if kw else s
