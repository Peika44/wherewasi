"""Acceptance cases for shared action/status meaning and the two terminal views."""
import asyncio
import io
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from wherewasi import cli, hooks, notify, semantics, store, text, tui


class Semantics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"WWI_HOME": tmp.name, "WWI_SYNC": "1", "WWI_SUMMARIZER": "heuristic",
                                     "WWI_NOTIFY": "off", "WWI_NO_TERM": "1"})
        env.start()
        self.addCleanup(env.stop)
        # Codex threads without a rollout are ignored as Codex Desktop/background calls; these are terminal turns.
        terminal = patch.object(hooks, "ignored_codex_thread", return_value=False)
        terminal.start()
        self.addCleanup(terminal.stop)

    def turn(self, reply, tid="test", prompt="改善通知设置"):
        hooks.handle_codex({"type": "agent-turn-complete", "thread-id": tid, "cwd": "/p/app",
                            "input-messages": [prompt], "last-assistant-message": reply})
        return store.get_session("codex:" + tid)

    def test_completion_is_progress_not_action(self):
        sess = self.turn("已改成只在需要你时提醒。普通回合结束不再通知。")
        self.assertEqual(cli.live_status(sess), "idle")
        card = cli.card_view("idle", sess)
        self.assertFalse(card["has_action"])
        self.assertEqual(card["decide"], "未识别到明确待办")
        self.assertEqual(card["rows"][1][1], "已有进展")
        self.assertEqual(cli.next_line("idle", sess), "已改成只在需要你时提醒。")

    def test_explicit_choice_preserves_choices_not_duplicate_progress(self):
        sess = self.turn("请选择下一步方案：\n1. 先修通知\n2. 先做界面")
        card = cli.card_view(cli.live_status(sess), sess)
        self.assertTrue(card["has_action"])
        self.assertEqual(card["options"], ["先修通知", "先做界面"])
        self.assertNotEqual(card["rows"][1][2], card["decide"])

    def test_question_mark_keyword_and_explanation_are_not_actions(self):
        for reply in ("为什么这么设计？", "配置里有 needs_you 状态。", "说明：是否启用由配置决定。",
                      "为什么失败？\n1. 缓存失效\n2. 网络错误", "如果需要，可以再告诉我。", "Done.",
                      "> Please approve deployment?", "已确认需要你提供的内容都在这里。"):
            with self.subTest(reply=reply):
                self.assertEqual(cli.live_status(self.turn(reply)), "idle")

    def test_explicit_authorization_and_missing_input(self):
        for reply in ("请提供部署区域。", "Please provide the target directory.", "Can you approve deployment?"):
            with self.subTest(reply=reply):
                self.assertEqual(cli.live_status(self.turn(reply)), "needs_you")

    def test_same_project_latest_tasks_have_different_titles(self):
        self.turn("已完成检查。", "one", "最初大目标")
        one = self.turn("已修复重复提醒。", "one", "修复通知去重")
        two = self.turn("已调整颜色。", "two", "改善 TUI 对比度")
        self.assertEqual(one["goal"], "最初大目标")
        self.assertEqual(semantics.task_title(one), "修复通知去重")
        self.assertNotEqual(semantics.task_title(one), semantics.task_title(two))

    def test_new_prompt_invalidates_old_action_and_worker(self):
        sess = self.turn("请确认部署区域。")
        key, turn = sess["key"], sess["turn"]
        store.update_session(key, {"status": "working", "last_user": "改测试"}, incr_turn=True)
        hooks.work(key, turn, True, delay=0)
        sess = store.get_session(key)
        self.assertEqual(cli.live_status(sess), "working")
        self.assertEqual(cli.card_view("working", sess)["decide"], "未识别到明确待办")

    def test_claude_prompt_clears_card_and_notification_requires_evidence(self):
        key = "claude:test"
        base = {"session_id": "test", "cwd": "/p/app"}
        hooks.handle_claude({**base, "hook_event_name": "Notification", "notification_type": "auth_success",
                             "message": "Signed in"})
        self.assertIsNone(store.get_session(key))  # nothing to do: no row, no alert
        hooks.handle_claude({**base, "hook_event_name": "Notification", "notification_type": "permission_prompt",
                             "message": "Bash: deploy.sh"})
        self.assertEqual(cli.live_status(store.get_session(key)), "needs_you")
        hooks.handle_claude({**base, "hook_event_name": "Notification", "notification_type": "auth_success",
                             "message": "Signed in"})
        sess = store.get_session(key)
        self.assertEqual(cli.live_status(sess), "needs_you")  # an unrelated notice doesn't clear a real wait
        self.assertEqual(semantics.action(sess)[0], "Bash: deploy.sh")
        hooks.handle_claude({**base, "hook_event_name": "UserPromptSubmit", "prompt": "继续检查"})
        sess = store.get_session(key)
        self.assertEqual(sess["card"], {})
        self.assertEqual(cli.live_status(sess), "working")

    def test_mcp_input_request_needs_you(self):
        hooks.handle_claude({"session_id": "mcp", "cwd": "/p/app", "hook_event_name": "Notification",
                             "notification_type": "elicitation_dialog", "message": ""})
        sess = store.get_session("claude:mcp")
        self.assertEqual(cli.live_status(sess), "needs_you")
        self.assertEqual(semantics.action(sess)[0], "Provide the input the agent asked for")

    def test_english_session_gets_english_card(self):
        sess = self.turn("Updated the retry logic. Tests pass.", prompt="Fix flaky retry test")
        v = cli.card_view(cli.live_status(sess), sess)
        self.assertEqual([r[1] for r in v["rows"]], ["Latest task", "Progress"])
        self.assertEqual(v["decide"], "No clear action found")
        with patch.dict(os.environ, {"WWI_LANG": "zh"}):  # the UI language never relabels the card
            self.assertEqual(cli.card_view("idle", sess)["decide"], "No clear action found")

    def test_blocked_shown_only_when_it_adds_something(self):
        sess = self.turn("已改好配置。")
        sess["card"] = dict(sess["card"], blocked="等 CI 跑完")
        self.assertEqual(cli.card_view("idle", sess)["rows"][-1][1:], ("卡在", "等 CI 跑完"))
        sess["card"]["blocked"] = sess["card"]["done"]
        self.assertNotIn("blocked", [r[0] for r in cli.card_view("idle", sess)["rows"]])

    def test_end_during_model_call_cannot_revive_session(self):
        def end(*args):
            store.update_session("codex:test", {"status": "ended"})
            return {"decide": "请确认部署。", "done": "已修改"}, "fake"
        with patch.object(hooks, "summarize", side_effect=end):
            sess = self.turn("请确认部署。")
        self.assertEqual(sess["status"], "ended")
        self.assertFalse(cli.card_view("ended", sess)["has_action"])

    def test_failed_model_keeps_usable_local_card(self):
        with patch.object(hooks, "summarize", side_effect=RuntimeError("unavailable")):
            sess = self.turn("请选择方案：\n1. A\n2. B")
        self.assertEqual(sess["card_source"], "heuristic")
        self.assertEqual(cli.live_status(sess), "needs_you")

    def test_summary_unavailable_is_labeled_reply(self):
        sess = self.turn("这里解释一下配置的读取顺序。")
        sess["card"] = {}
        v = cli.card_view("idle", sess)
        self.assertEqual(v["rows"][1][1], "回复原文")
        self.assertFalse(v["has_action"])

    def test_time_is_event_time_not_summary_or_note_write(self):
        sess = self.turn("已更新配置。")
        sess.update(activity_at=time.time() - 120, updated=time.time())
        self.assertEqual(cli.time_label("idle", sess), "更新于 2m 前")
        self.assertEqual(cli.time_label("idle", {}), "更新时间未知")
        self.assertEqual(cli.time_label("needs_you", {}), "等待时长未知")

    def test_needs_you_notifications_ignore_completion(self):
        with patch.dict(os.environ, {"WWI_NOTIFY": "needs_you"}), patch.object(notify, "send") as send:
            self.turn("已改成只在需要你时提醒")
            send.assert_not_called()
            self.turn("请提供部署区域。")
            send.assert_called_once()

    def test_details_hidden_by_default_shared_by_plain_panel(self):
        sess = self.turn("已更新配置。")
        ordinary = "\n".join(tui.card_lines(sess))
        self.assertNotIn("/p/app", ordinary)
        self.assertNotIn("codex:test", ordinary)
        self.assertNotIn("heuristic", ordinary)
        self.assertIn("返回会话", ordinary)
        expanded = "\n".join(tui.card_lines(sess, details=True))
        self.assertIn("/p/app", expanded)
        self.assertIn("codex:test", expanded)

    def test_long_mixed_width_cli_rows_are_bounded(self):
        self.turn("已更新配置。" + "说明很长。" * 100, prompt="修复 mixed 中文任务" * 10)
        with patch.object(cli.shutil, "get_terminal_size", return_value=os.terminal_size((40, 24))), redirect_stdout(io.StringIO()) as out:
            cli.main(["ls"])
        rows = out.getvalue().splitlines()[:4]
        self.assertTrue(all(text.display_width(row) <= 40 for row in rows))


@unittest.skipUnless(__import__("importlib.util", fromlist=["find_spec"]).find_spec("textual"), "textual is not installed")
class Render(unittest.TestCase):
    setUp = Semantics.setUp
    turn = Semantics.turn

    def test_textual_narrow_details_and_return_binding(self):
        from wherewasi.app import WatchApp
        self.turn("请选择方案：\n1. 先修通知\n2. 先做界面")
        async def check():
            app = WatchApp(interval=60)
            async with app.run_test(size=(44, 28)) as pilot:
                await pilot.pause()
                screen = app.inbox
                self.assertTrue(screen.has_class("narrow"))
                self.assertGreater(screen.query_one("#card").size.height, 5)
                self.assertFalse(screen.details)
                await pilot.press("d")
                await pilot.pause()
                self.assertTrue(screen.details)
                with patch.object(screen, "action_jump") as jump:
                    await pilot.press("enter")
                    jump.assert_called_once()
        asyncio.run(check())
