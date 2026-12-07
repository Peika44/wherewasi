"""Render representative synthetic sessions with Textual, never personal state.

Run: python tools/screenshot.py. Outputs wide, narrow and expanded SVGs.
"""
import asyncio
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def seed():
    from wherewasi import hooks, store
    samples = [
        ("notify", "改进通知设置", "已改成只在需要你时提醒。普通回合结束不再通知。"),
        ("choice", "选择通知去重方案", "已比较两个方案。\n请选择下一步方案：\n1. 按会话和问题去重\n2. 只限制提醒频率"),
        ("fallback", "Inspect configuration precedence", "Configuration is read from the file, then environment overrides apply."),
    ]
    for tid, prompt, reply in samples:
        hooks.handle_codex({"type": "agent-turn-complete", "thread-id": tid, "cwd": "/demo/wherewasi",
                            "input-messages": [prompt], "last-assistant-message": reply})
        age = 180 if tid == "choice" else 70
        store.update_session("codex:" + tid, {"activity_at": time.time() - age, "status_since": time.time() - age})
    store.update_session("codex:fallback", {"card": {}, "card_source": "unavailable"})
    hooks.handle_claude({"hook_event_name": "UserPromptSubmit", "session_id": "ui", "cwd": "/demo/wherewasi",
                         "prompt": "调整中英文窄屏布局"})


async def render():
    from wherewasi.app import WatchApp
    out = ROOT / "docs"
    for filename, size, details in (("watch.svg", (118, 34), False),
                                    ("watch-reply.svg", (118, 34), False),
                                    ("watch-narrow.svg", (48, 32), False),
                                    ("watch-details.svg", (118, 34), True)):
        app = WatchApp(interval=60)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            if filename == "watch-reply.svg":
                app.inbox.select("codex:notify")
                await pilot.pause()
            if details:
                await pilot.press("d")
                await pilot.pause()
            name = app.save_screenshot(filename, str(out))
        svg = Path(name).read_text("utf-8")
        svg = re.sub(r"textLength=", 'lengthAdjust="spacingAndGlyphs" textLength=', svg)
        Path(name).write_text(svg, "utf-8")
        print(name)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as state:
        os.environ.update(WWI_HOME=state, WWI_SYNC="1", WWI_SUMMARIZER="heuristic", WWI_NOTIFY="off", WWI_NO_TERM="1")
        os.environ.pop("NO_COLOR", None)
        os.environ["FORCE_COLOR"] = "1"
        seed()
        asyncio.run(render())
