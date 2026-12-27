"""Conversations in the Claude and ChatGPT desktop apps: recognized, listed, and opened in their app."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from wherewasi import cli, desktop, focus, hooks, notify, store, text

TID = "01a29ab3-0c1c-7230-8a97-207608188d8f"
SID = "b8ce7006-f7c9-46ee-bc0e-00078ac295a9"


def message(role, value, **extra):
    kind = "output_text" if role == "assistant" else "input_text"
    return {"timestamp": datetime.now(timezone.utc).isoformat(), "type": "response_item", "payload": {"type": "message", "role": role,
                                                 "content": [{"type": kind, "text": value}], **extra}}


class AppSessions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        env = patch.dict(os.environ, {"WWI_HOME": str(self.tmp / "wwi"), "CODEX_HOME": str(self.tmp / "codex"), "WWI_SYNC": "1",
                                      "WWI_NO_TERM": "1", "WWI_SUMMARIZER": "heuristic", "WWI_NOTIFY": "all",
                                      "CLAUDE_CODE_ENTRYPOINT": "cli"})
        env.start()
        self.addCleanup(env.stop)
        for target, name in ((notify, "for_session"), (hooks.time, "sleep"), (hooks, "summarize")):
            p = patch.object(target, name, return_value=(None, "heuristic"))
            setattr(self, name, p.start())
            self.addCleanup(p.stop)

    def rollout(self, *lines, originator="Codex Desktop", source="vscode", tid=TID):
        folder = self.tmp / "codex" / "sessions" / "2026" / "12" / "21"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"rollout-2026-12-21T14-22-35-{tid}.jsonl"
        meta = {"type": "session_meta", "payload": {"id": tid, "originator": originator, "source": source}}
        path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in (meta, *lines)) + "\n", "utf-8")
        return str(path)

    def hook(self, event, sid=TID, path=None, **extra):
        return hooks.handle_claude({"hook_event_name": event, "session_id": sid, "cwd": "/p/paper",
                                    "transcript_path": path, **extra})

    def chat(self):
        path = self.rollout()
        self.hook("UserPromptSubmit", path=path, prompt="改完剩下的")
        path = self.rollout(message("user", "<environment_context>x</environment_context>"), message("user", "改完剩下的"),
                            message("assistant", "先看看", phase="commentary"), message("assistant", "已经改好了。", phase="final_answer"))
        self.hook("Stop", path=path)
        return path

    def test_chatgpt_thread_through_claude_hooks(self):
        path = self.chat()
        self.assertEqual(list(store.load_sessions()), ["codex:" + TID])
        os.utime(path, (4e9, 4e9))  # the app touches the log after a turn: that is not a new turn
        card = desktop.snapshot()["cards"][0]
        self.assertEqual((card["agentLabel"], card["title"], card["reply"], card["status"]),
                         ("ChatGPT app", "改完剩下的", "已经改好了。", "idle"))
        self.assertEqual(card["messages"], [{"role": "user", "text": "改完剩下的"}, {"role": "assistant", "text": "已经改好了。"}])
        self.assertTrue(card["canReturn"])
        self.for_session.assert_not_called()
        self.summarize.assert_not_called()

    def test_running_turn_shows_the_new_question(self):
        path = self.chat()
        self.hook("UserPromptSubmit", path=path, prompt="再复核一遍")
        card = desktop.snapshot()["cards"][0]
        self.assertEqual(card["status"], "working")
        self.assertEqual(card["messages"][-1], {"role": "user", "text": "再复核一遍"})

    def test_background_calls_and_subagents_are_not_sessions(self):
        for event in ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"):
            self.hook(event, prompt="This is an app-generated request")
        path = self.rollout(source={"subagent": {"other": "guardian"}})
        self.hook("UserPromptSubmit", path=path, prompt="review")
        self.hook("Stop", path=path)
        self.assertEqual(store.load_sessions(), {})

    def test_terminal_codex_shows_from_its_prompt_and_notify_completes_the_turn(self):
        path = self.rollout(originator="codex-tui")
        self.hook("UserPromptSubmit", path=path, prompt="hi", turn_id="01a2a703-5322-78b2-916c-19ff22335b1e")
        card = desktop.snapshot()["cards"][0]
        self.assertEqual((card["agentLabel"], card["title"], card["status"], card["turn"]), ("Codex", "hi", "working", 1))
        self.hook("Stop", path=path)  # left to notify
        self.assertEqual(desktop.snapshot()["cards"][0]["status"], "working")
        self.for_session.assert_not_called()
        self.notify_turn("old", "late", "01a2a6eb-131c-70b0-8c1b-9577904aeacd")
        self.assertEqual(desktop.snapshot()["cards"][0]["status"], "working")
        self.notify_turn("hi", "done", "01a2a703-5322-78b2-916c-19ff22335b1e")
        card = desktop.snapshot()["cards"][0]
        self.assertEqual((card["reply"], card["status"], card["turn"]), ("done", "idle", 1))
        self.for_session.assert_called_once()
        self.notify_turn("next", "without a prompt event")
        self.assertEqual(desktop.snapshot()["cards"][0]["turn"], 2)

    def test_failed_terminal_codex_turn_stays_listed_without_a_reply(self):
        path = self.rollout(originator="codex-tui")
        self.hook("UserPromptSubmit", path=path, prompt="看看还有什么要改的")
        with open(path, "a") as f:  # e.g. the usage limit: Codex sends no notify
            f.write(json.dumps({"timestamp": "2099-01-01T00:00:00.000Z", "type": "event_msg",
                                "payload": {"type": "task_complete", "last_agent_message": None}}) + "\n")
        card = desktop.snapshot()["cards"][0]
        self.assertEqual((card["status"], card["reply"], card["progress"]), ("idle", "", "这一轮没有回复，可能中途停了"))

    def test_codex_exec_and_terminal_subagents_do_not_show_from_a_prompt(self):
        for meta in ({"originator": "codex_exec"}, {"originator": "codex-tui", "source": {"subagent": "review"}}):
            self.hook("UserPromptSubmit", path=self.rollout(**meta), prompt="hi")
        self.assertEqual(store.load_sessions(), {})

    def test_misfiled_session_is_merged_with_its_note(self):
        store.update_session("claude:" + TID, {"agent": "claude", "note": "问 Leo", "note_at": 5, "status": "idle"})
        self.chat()
        self.assertEqual(list(store.load_sessions()), ["codex:" + TID])
        self.assertEqual(store.get_session("codex:" + TID)["note"], "问 Leo")

    def test_misfiled_row_moves_on_any_event_even_past_retention(self):
        path = self.rollout()
        for event in ("SessionStart", "SessionEnd"):
            with store.locked():
                store._save_sessions({})
                (store.home() / "sessions.json").write_text(json.dumps({"claude:" + TID: {
                    "key": "claude:" + TID, "agent": "claude", "note": "问 Leo", "status": "idle", "updated": 1}}))
            self.hook(event, path=path, reason="other")
            s = store.load_sessions()
            self.assertEqual(list(s), ["codex:" + TID])
            self.assertEqual((s["codex:" + TID]["note"], s["codex:" + TID]["app"]), ("问 Leo", "chatgpt"))

    def notify_turn(self, prompt, reply, turn_id=None):
        hooks.handle_codex({"type": "agent-turn-complete", "thread-id": TID, "cwd": "/p", "turn-id": turn_id,
                            "input-messages": [prompt], "last-assistant-message": reply})

    def test_notify_never_touches_a_hooked_thread(self):
        self.chat()
        for status in ("idle", "working", "ended"):
            store.update_session("codex:" + TID, {"status": status})
            before = store.get_session("codex:" + TID)
            for prompt in ("改完剩下的", "别的问题"):
                self.notify_turn(prompt, "迟到的回复")
            self.assertEqual(store.get_session("codex:" + TID), before)
        self.for_session.assert_not_called()

    def test_notify_only_thread_keeps_its_own_reply_and_stays_cleared(self):
        path = self.rollout(message("user", "继续"), message("assistant", "A"))
        self.notify_turn("继续", "A")
        self.notify_turn("继续", "B")  # the rollout still ends with A
        self.assertEqual(desktop.snapshot()["cards"][0]["reply"], "B")
        self.hook("SessionEnd", path=path, reason="clear")
        self.notify_turn("继续", "B")
        self.assertEqual(store.get_session("codex:" + TID)["status"], "ended")

    def test_notify_moves_an_old_note_even_for_a_hooked_thread(self):
        self.chat()
        store.update_session("claude:" + TID, {"agent": "claude", "note": "旧"})
        self.notify_turn("改完剩下的", "已经改好了。")
        self.assertEqual(list(store.load_sessions()), ["codex:" + TID])
        self.assertEqual(store.get_session("codex:" + TID)["note"], "旧")

    def test_notify_out_of_order_keeps_the_newer_turn(self):
        self.rollout()
        self.notify_turn("继续", "B", "01a2a703-5322-78b2-916c-19ff22335b1e")
        self.notify_turn("继续", "A", "01a2a6eb-131c-70b0-8c1b-9577904aeacd")
        self.assertEqual(desktop.snapshot()["cards"][0]["reply"], "B")

    def test_clear_during_notify_wins(self):
        path = self.rollout()
        self.notify_turn("继续", "A")
        with patch.object(hooks, "git_branch", side_effect=lambda cwd: self.hook("SessionEnd", path=path, reason="clear")):
            self.notify_turn("继续", "B")
        self.assertEqual(store.get_session("codex:" + TID)["status"], "ended")

    def test_app_unload_does_not_hand_a_notify_thread_to_the_rollout(self):
        path = self.rollout(message("user", "继续"), message("assistant", "A"))
        with patch.object(hooks, "spawn_worker"):
            self.notify_turn("继续", "B")
        self.hook("SessionEnd", path=path, reason="other")
        hooks.work("codex:" + TID, 1, False)
        self.assertEqual(desktop.snapshot()["cards"][0]["reply"], "B")

    def test_second_stop_does_not_accept_an_old_reply(self):
        path = self.chat()
        self.hook("UserPromptSubmit", path=path, prompt="改完剩下的")
        self.hook("Stop", path=path)
        self.hook("Stop", path=path)
        self.assertEqual(desktop.snapshot()["cards"][0]["reply"], "")

    def test_notes_survive_a_missing_rollout_and_a_late_subagent(self):
        path = self.chat()
        store.update_session("claude:" + TID, {"agent": "claude", "note": "旧"})
        os.remove(path)
        self.notify_turn("x", "y")
        self.assertEqual({k: v.get("note") for k, v in store.load_sessions().items()}, {"codex:" + TID: "旧"})
        self.rollout(source={"subagent": "review"})
        store.update_session("codex:" + TID, {"hooked": False})
        hooks.work("codex:" + TID, store.get_session("codex:" + TID)["turn"], False)
        self.assertEqual((store.get_session("codex:" + TID)["note"], desktop.snapshot()["cards"]), ("旧", []))

    def test_note_on_a_misfiled_row_alone_survives_a_missing_rollout(self):
        store.update_session("claude:" + TID, {"agent": "claude", "note": "旧"})
        self.notify_turn("x", "y")
        self.assertEqual({k: v.get("note") for k, v in store.load_sessions().items()}, {"codex:" + TID: "旧"})

    def test_stop_without_its_prompt_event_shows_the_new_turn(self):
        path = self.chat()
        with open(path, "a") as f:
            for m in (message("user", "下一轮"), message("assistant", "第二个回复")):
                f.write(json.dumps(m, ensure_ascii=False) + "\n")
        self.hook("Stop", path=path)
        card = desktop.snapshot()["cards"][0]
        self.assertEqual((card["title"], card["reply"], card["messages"][-1]["text"]), ("下一轮", "第二个回复", "第二个回复"))

    def test_subagent_recognized_late_is_removed(self):
        path = self.rollout(source={"subagent": "review"})
        good = Path(path).read_text()
        Path(path).write_text("{broken")
        with patch.object(hooks, "spawn_worker"):
            self.notify_turn("hi", "ok")
        Path(path).write_text(good)
        hooks.work("codex:" + TID, 1, True)
        self.assertEqual(store.load_sessions(), {})
        self.for_session.assert_not_called()

    def test_quitting_the_app_mid_turn_does_not_bring_back_the_old_reply(self):
        path = self.chat()
        self.hook("UserPromptSubmit", path=path, prompt="再来")
        self.hook("SessionEnd", path=path, reason="other")
        card = desktop.snapshot()["cards"][0]
        self.assertEqual((card["reply"], card["progress"], card["messages"][-1]["text"]), ("", "这一轮没有回复，可能中途停了", "再来"))

    def test_origin_is_decided_by_one_reading(self):
        self.rollout()
        with patch.object(hooks, "spawn_worker"), patch.object(hooks, "codex_meta", return_value={}):
            self.notify_turn("hi", "ok")
        with patch.object(hooks, "codex_meta", side_effect=[{}, {"originator": "Codex Desktop"}]):
            hooks.work("codex:" + TID, 1, False)
        self.summarize.assert_not_called()

    def test_origin_found_late_still_counts(self):
        path = self.rollout()
        good = Path(path).read_text()
        Path(path).write_text("{broken")
        with patch.object(hooks, "spawn_worker"):
            self.notify_turn("hi", "ok")
        Path(path).write_text(good)
        hooks.work("codex:" + TID, 1, True)
        self.assertEqual(store.get_session("codex:" + TID)["app"], "chatgpt")
        self.for_session.assert_not_called()
        self.summarize.assert_not_called()

    def test_same_question_before_its_answer_is_written(self):
        path = self.chat()
        self.hook("UserPromptSubmit", path=path, prompt="改完剩下的")
        self.hook("Stop", path=path)  # only the first answer is in the rollout
        self.assertEqual(desktop.snapshot()["cards"][0]["messages"][-1], {"role": "user", "text": "改完剩下的"})

    def test_conflicting_notes_are_both_kept(self):
        store.update_session("claude:" + TID, {"agent": "claude", "note": "旧", "note_at": 5})
        store.update_session("codex:" + TID, {"agent": "codex", "note": "新", "note_at": 9})
        self.chat()
        s = store.get_session("codex:" + TID)
        self.assertEqual((s["note"], s["note_at"]), ("新\n旧", 9))

    def test_unreadable_rollout_never_reaches_the_model_or_notifies(self):
        path = self.chat()
        Path(path).write_text("{broken")
        store.update_session("codex:" + TID, {"status": "working"})  # so notify handles the turn
        hooks.handle_codex({"type": "agent-turn-complete", "thread-id": TID, "cwd": "/p",
                            "input-messages": ["又一轮"], "last-assistant-message": "好"})
        self.assertEqual(store.get_session("codex:" + TID)["app"], "chatgpt")
        self.for_session.assert_not_called()
        self.summarize.assert_not_called()

    def test_unknown_origin_is_not_sent_to_the_model(self):
        path = self.rollout()
        Path(path).write_text("{broken")
        hooks.handle_codex({"type": "agent-turn-complete", "thread-id": TID, "cwd": "/p",
                            "input-messages": ["hi"], "last-assistant-message": "ok"})
        self.for_session.assert_called()  # better one notification too many
        self.summarize.assert_not_called()

    def test_clear_ends_a_chatgpt_thread(self):
        path = self.chat()
        self.hook("SessionEnd", path=path, reason="clear")
        self.assertEqual(store.get_session("codex:" + TID)["status"], "ended")

    def test_cancelled_turn_is_not_running_forever(self):
        path = self.chat()
        self.hook("UserPromptSubmit", path=path, prompt="再来")
        def event(kind, at):
            with open(path, "a") as f:
                f.write(json.dumps({"timestamp": at, "type": "event_msg", "payload": {"type": kind}}) + "\n")
        event("task_complete", "2020-01-01T00:00:00.000Z")  # an earlier turn's end says nothing about this one
        self.assertEqual(desktop.snapshot()["cards"][0]["status"], "working")
        event("turn_aborted", "2099-01-01T00:00:00.000Z")
        with open(path, "a") as f:
            f.write(json.dumps({"type": "world_state", "payload": "x" * 600_000}) + "\n")  # a large entry after it
        card = desktop.snapshot()["cards"][0]
        self.assertEqual((card["status"], card["messages"][-1]), ("idle", {"role": "user", "text": "再来"}))
        self.assertEqual((card["reply"], card["progress"]), ("", "这一轮没有回复，可能中途停了"))
        event("task_started", "2099-01-01T00:01:00.000Z")
        self.assertEqual(desktop.snapshot()["cards"][0]["status"], "working")

    def test_terminal_subagent_does_not_notify(self):
        self.rollout(originator="codex-tui", source={"subagent": "review"})
        hooks.handle_codex({"type": "agent-turn-complete", "thread-id": TID, "cwd": "/p", "input-messages": ["x"]})
        self.assertEqual(store.load_sessions(), {})
        self.for_session.assert_not_called()

    def test_same_question_twice_shows_the_new_turn(self):
        path = self.chat()
        self.hook("UserPromptSubmit", path=path, prompt="改完剩下的")
        self.assertEqual([m["role"] for m in desktop.snapshot()["cards"][0]["messages"]], ["user", "assistant", "user"])

    def test_missing_reply_is_not_replaced_by_an_earlier_one(self):
        path = self.chat()
        self.hook("UserPromptSubmit", path=path, prompt="<div> 为什么不居中？")
        self.hook("Stop", path=path)  # the rollout never got this turn
        self.assertEqual(desktop.snapshot()["cards"][0]["messages"][-1], {"role": "user", "text": "<div> 为什么不居中？"})
        with open(path, "a") as f:
            for m in (message("user", "<div> 为什么不居中？"), message("assistant", "加 margin")):
                f.write(json.dumps(m, ensure_ascii=False) + "\n")
        self.hook("Stop", path=path)
        self.assertEqual([m["text"] for m in desktop.snapshot()["cards"][0]["messages"][-2:]], ["<div> 为什么不居中？", "加 margin"])

    def test_ideas_work_in_the_chatgpt_app(self):
        out = self.hook("UserPromptSubmit", path=self.rollout(), prompt="++ 想法")
        self.assertEqual(json.loads(out)["decision"], "block")
        self.assertEqual(store.load_sessions(), {})

    def test_app_unloading_a_session_does_not_end_it(self):
        path = self.chat()
        self.hook("SessionEnd", path=path, reason="other")
        self.assertEqual(store.get_session("codex:" + TID)["status"], "idle")
        with patch.dict(os.environ, {"CLAUDE_CODE_ENTRYPOINT": "claude-desktop"}):
            self.hook("UserPromptSubmit", sid=SID, path="/t.jsonl", prompt="怎么设置 tp sl")
            self.hook("SessionEnd", sid=SID, path="/t.jsonl", reason="other")
            self.assertEqual(store.get_session("claude:" + SID)["status"], "idle")
            self.assertEqual(desktop.agent_label(store.get_session("claude:" + SID)), "Claude app")
            self.hook("SessionEnd", sid=SID, path="/t.jsonl", reason="clear")
        self.assertEqual(store.get_session("claude:" + SID)["status"], "ended")

    def test_terminal_claude_still_ends(self):
        self.hook("UserPromptSubmit", sid=SID, path="/t.jsonl", prompt="hi")
        self.hook("SessionEnd", sid=SID, path="/t.jsonl", reason="other")
        self.assertEqual(store.get_session("claude:" + SID)["status"], "ended")

    def test_app_session_is_not_gone_with_a_terminal(self):
        s = {"key": "k", "agent": "claude", "app": "claude", "status": "idle", "term": {"tty": "/dev/ttys9"}}
        self.assertEqual(cli.gone_claude_sessions([s], set()), set())

    def test_links(self):
        folder = self.tmp / "Library/Application Support/Claude/claude-code-sessions/a/b"
        folder.mkdir(parents=True)
        local = "local_b881c16c-aa1f-4a13-b790-7e5923adcce9"
        (folder / f"{local}.json").write_text(json.dumps({"sessionId": local, "cliSessionId": SID}))
        (folder / "local_bad.json").write_text("{")
        with patch.object(focus.Path, "home", return_value=self.tmp):
            self.assertEqual(focus.app_link({"app": "claude", "session_id": SID}), (f"claude://code/continue?session={local}", True))
            self.assertFalse(focus.app_link({"app": "claude", "session_id": TID})[1])
        self.assertEqual(focus.app_link({"app": "chatgpt", "session_id": TID}), (f"codex://threads/{TID}", True))
        self.assertEqual(focus.app_link({"app": "chatgpt", "session_id": "../new?prompt=x"}), ("codex://launch", False))

    def test_focus_reports_an_app_that_did_not_open(self):
        with patch.object(focus.sys, "platform", "darwin"), patch.object(focus, "_run") as run:
            run.return_value.returncode = 1
            self.assertFalse(focus.focus({"app": "chatgpt", "session_id": TID})[0])
            run.return_value.returncode = 0
            self.assertTrue(focus.focus({"app": "chatgpt", "session_id": TID})[0])
            self.assertEqual(run.call_args[0][0], ["open", "-b", "com.openai.codex", f"codex://threads/{TID}"])

    def test_attachment_list_is_not_the_title(self):
        head = '\n# Files mentioned by the user:\n\n## a.png: /tmp/a.png\nImage attachment: true\n\n## My request:\n'
        self.assertEqual(text.strip_wrappers(head + "这是哪个作业？\n"), "这是哪个作业？")
        self.assertIn("a.png", text.strip_wrappers(head))  # nothing typed: keep the file list


if __name__ == "__main__":
    unittest.main()
