"""Draw docs/watch.svg: `wwi watch` on made-up sessions. Needs textual. Run: python tools/screenshot.py"""
import asyncio
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.update(WWI_HOME=tempfile.mkdtemp(), WWI_SYNC="1", WWI_SUMMARIZER="heuristic", WWI_NOTIFY="off",
                  WWI_NO_TERM="1")

from wherewasi import app, store  # noqa: E402

now = time.time()
SESSIONS = [
    ("codex:oura", "codex", "~/code/oura", "needs_you", 190, {
        "goal": "睡眠和静息心率的周报", "done": "把这周的 HRV 和睡眠评分对齐到同一时间轴",
        "decide": "周报要不要把咖啡因记录也画进去？", "options": ["画进去，按摄入时间标在睡眠曲线上", "先不画，只在文字里提"]}),
    ("claude:stock", "claude", "~/code/stock_tracking", "idle", 70, {
        "goal": "止盈改成按 R 倍数计算", "done": "改完 TrendCheck.swift 的止盈计算，测试全过"}),
    ("claude:blog", "claude", "~/code/blog", "working", 12, {"goal": "把 RSS 改成全文输出"}),
    ("codex:infra", "codex", "~/code/infra", "working", 300, {"goal": "Upgrade the CI runners to macOS 15"}),
]
for key, agent, cwd, st, ago, card in SESSIONS:
    store.update_session(key, {"agent": agent, "cwd": cwd.replace("~", os.path.expanduser("~")),
                               "project": cwd.rsplit("/", 1)[-1], "status": st, "status_since": now - ago,
                               "goal": card["goal"], "last_user": card["goal"], "card": card,
                               "card_source": "heuristic"})
store.add_idea("周报里加一个“咖啡因截止时间”提醒", "oura", context="睡眠和静息心率的周报")
store.add_idea("夜间模式下的图表配色", "oura")
store.add_idea("Use the RSS summary as the meta description", "blog")


async def main():
    a = app.WatchApp(interval=60)
    async with a.run_test(size=(118, 30)) as pilot:
        await pilot.pause(0.3)
        out = ROOT / "docs"
        name = a.save_screenshot("watch.svg", str(out))
    svg = Path(name).read_text("utf-8")
    # Wide (CJK) glyphs: squeeze each run into its cells so viewers without the font don't overlap them.
    svg = re.sub(r"textLength=", 'lengthAdjust="spacingAndGlyphs" textLength=', svg)
    Path(name).write_text(svg, "utf-8")
    print(name)


asyncio.run(main())
