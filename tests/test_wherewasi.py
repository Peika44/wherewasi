import base64
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from wherewasi import cli, focus, hooks, install, limits, notify, store, summarize, text, tui  # noqa: E402


def write_transcript(path, entries):
    with open(path, "w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")


def user(t):
    return {"type": "user", "message": {"role": "user", "content": t}}


def assistant(*blocks):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}}


def run_claude_hook(payload):
    buf = io.StringIO()
    with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), redirect_stdout(buf):
        rc = cli.main(["hook", "claude"])
    return rc, buf.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {
            "WWI_HOME": os.path.join(self.tmp.name, "state"),
            "WWI_SYNC": "1",
            "WWI_SUMMARIZER": "heuristic",
            "WWI_NOTIFY": "off",
            "CLAUDE_CONFIG_DIR": os.path.join(self.tmp.name, "claude"),
            "CODEX_HOME": os.path.join(self.tmp.name, "codex"),
            "NO_COLOR": "1",
        })
        self.env.start()
        os.environ.pop("WWI_INTERNAL", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()


class ClaudeFlow(Base):
    def test_prompt_then_stop_with_question(self):
        tp = os.path.join(self.tmp.name, "t.jsonl")
        write_transcript(tp, [
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<command-name>/clear"}},
            user("把止盈改成按 R 倍数计算"),
            assistant({"type": "tool_use", "name": "Edit", "input": {"file_path": "Core/TrendCheck.swift"}}),
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}},
            assistant({"type": "text", "text": "已改完 **TrendCheck.swift**，止盈按 R 倍数计算。\n\n下一步要不要也改 Strategy.swift 的回测？\n1. 现在改\n2. 先跑测试"}),
        ])
        base = {"session_id": "abc123", "transcript_path": tp, "cwd": "/Users/p/stock_tracking"}
        rc, out = run_claude_hook({**base, "hook_event_name": "UserPromptSubmit", "prompt": "把止盈改成按 R 倍数计算"})
        self.assertEqual((rc, out), (0, ""))  # UserPromptSubmit stdout would be injected into the prompt
        sess = store.get_session("claude:abc123")
        self.assertEqual(sess["status"], "working")
        self.assertEqual(sess["turn"], 1)

        rc, out = run_claude_hook({**base, "hook_event_name": "Stop"})
        self.assertEqual((rc, out), (0, ""))
        sess = store.get_session("claude:abc123")
        self.assertEqual(sess["status"], "needs_you")
        self.assertEqual(sess["project"], "stock_tracking")
        self.assertIn("Strategy.swift", sess["card"]["decide"])
        self.assertEqual(sess["card"]["options"], ["现在改", "先跑测试"])
        self.assertIn("TrendCheck.swift", sess["card"]["done"])
        self.assertEqual(sess["goal"], "把止盈改成按 R 倍数计算")

    def test_notification_then_idle_nag_ignored(self):
        base = {"session_id": "s1", "cwd": "/x/oura"}
        run_claude_hook({**base, "hook_event_name": "Notification", "message": "Claude needs your permission to use Bash"})
        self.assertEqual(store.get_session("claude:s1")["status"], "needs_you")
        run_claude_hook({**base, "hook_event_name": "Stop"})
        self.assertEqual(store.get_session("claude:s1")["status"], "idle")
        run_claude_hook({**base, "hook_event_name": "Notification", "message": "Claude is waiting for your input",
                         "notification_type": "idle_prompt"})
        self.assertEqual(store.get_session("claude:s1")["status"], "idle")

    def test_garbage_input_never_fails(self):
        with mock.patch.object(sys, "stdin", io.StringIO("not json")), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["hook", "claude"]), 0)
        self.assertEqual(out.getvalue(), "")
        self.assertTrue((store.home() / "error.log").exists())

    def test_internal_runs_are_ignored(self):
        with mock.patch.dict(os.environ, {"WWI_INTERNAL": "1"}):
            run_claude_hook({"session_id": "s2", "cwd": "/x", "hook_event_name": "UserPromptSubmit", "prompt": "hi"})
        self.assertIsNone(store.get_session("claude:s2"))


class CodexFlow(Base):
    def payload(self, msg, user_msg="检查是否存在两个版本"):
        return json.dumps({
            "type": "agent-turn-complete", "thread-id": "019aa2d1", "turn-id": "0",
            "cwd": "/Users/p/oura",
            "input-messages": ["<environment_context>cwd stuff</environment_context>" + user_msg],
            "last-assistant-message": msg,
        }, ensure_ascii=False)

    def test_question_detected(self):
        msg = "现有代码已有睡眠日记。\n这半年有没有便血或黑便、明显体重下降？\n- 没有这些情况\n- 有其中一种或多种\n- 不确定"
        self.assertEqual(cli.main(["hook", "codex", self.payload(msg)]), 0)
        sess = store.get_session("codex:019aa2d1")
        self.assertEqual(sess["status"], "needs_you")
        self.assertEqual(sess["goal"], "检查是否存在两个版本")
        self.assertEqual(len(sess["card"]["options"]), 3)

    def test_done_turn_and_goal_kept(self):
        cli.main(["hook", "codex", self.payload("All 47 tests now pass.")])
        cli.main(["hook", "codex", self.payload("Added the weekly summary view.", "now add weekly summary")])
        sess = store.get_session("codex:019aa2d1")
        self.assertEqual(sess["status"], "idle")
        self.assertEqual(sess["turn"], 2)
        self.assertEqual(sess["goal"], "检查是否存在两个版本")
        self.assertEqual(sess["card"]["done"], "Added the weekly summary view.")
        self.assertEqual(len(sess["recent"]), 4)

    def test_stale_worker_is_discarded(self):
        cli.main(["hook", "codex", self.payload("first")])
        store.update_session("codex:019aa2d1", incr_turn=True)
        hooks.work("codex:019aa2d1", 1, False)  # turn 1 is stale now
        self.assertEqual(store.get_session("codex:019aa2d1")["card"]["done"], "first")


class Summarizer(Base):
    def test_parse_noisy_output(self):
        card = summarize.parse_card('Sure!\n```json\n{"goal":"g","done":"d","blocked":"","decide":"q?","options":["a","b"]}\n```')
        self.assertEqual(card["decide"], "q?")
        self.assertEqual(card["options"], ["a", "b"])
        self.assertIsNone(summarize.parse_card("no json here"))

    def test_model_card_replaces_heuristic(self):
        fake = {"goal": "G", "done": "D", "blocked": "", "decide": "", "options": []}
        with mock.patch.object(hooks, "summarize", return_value=(fake, "anthropic")):
            cli.main(["hook", "codex", json.dumps({"type": "agent-turn-complete", "thread-id": "t9", "cwd": "/a/b",
                                                   "input-messages": ["x"], "last-assistant-message": "Should I continue?"})])
        sess = store.get_session("codex:t9")
        self.assertEqual(sess["card_source"], "anthropic")
        self.assertEqual(sess["status"], "idle")


class Install(Base):
    def test_claude_install_is_idempotent_and_reversible(self):
        p = install.claude_settings_path()
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps({"model": "opus", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "afplay x"}]}]}}))
        self.assertTrue(install.install_claude().startswith("+"))
        self.assertTrue(install.install_claude().startswith("="))
        data = json.loads(p.read_text())
        self.assertEqual(len(data["hooks"]["Stop"]), 2)
        self.assertIn("Notification", data["hooks"])
        self.assertIn("SessionStart", data["hooks"])
        self.assertIn("SessionEnd", data["hooks"])
        install.uninstall_claude()
        self.assertEqual(json.loads(p.read_text()),
                         {"model": "opus", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "afplay x"}]}]}})

    def test_codex_fresh_install_goes_above_tables(self):
        p = install.codex_config_path()
        p.parent.mkdir(parents=True)
        p.write_text('model = "gpt-6"\n\n[tui]\nnotifications = true\n')
        install.install_codex()
        lines = p.read_text().splitlines()
        self.assertTrue(any(l.startswith("notify = [") for l in lines[: lines.index("[tui]")]))
        install.uninstall_codex()
        self.assertEqual(p.read_text(), 'model = "gpt-6"\n\n[tui]\nnotifications = true\n')

    def test_codex_existing_notify_is_chained(self):
        p = install.codex_config_path()
        p.parent.mkdir(parents=True)
        p.write_text('notify = ["bash", "/home/me/notify.sh"]\n')
        self.assertIn("wrapped", install.install_codex())
        self.assertIn('"--chain", "bash", "/home/me/notify.sh"]', p.read_text())
        install.uninstall_codex()
        self.assertEqual(p.read_text(), 'notify = ["bash", "/home/me/notify.sh"]\n')


class Ideas(Base):
    def test_plus_plus_in_claude_is_captured_and_blocked(self):
        base = {"session_id": "s5", "cwd": "/Users/p/stock_tracking"}
        run_claude_hook({**base, "hook_event_name": "UserPromptSubmit", "prompt": "改 Strategy.swift 的回测"})
        rc, out = run_claude_hook({**base, "hook_event_name": "UserPromptSubmit", "prompt": "＋＋ 回测结果也存一份 csv"})
        self.assertEqual(rc, 0)
        decision = json.loads(out)
        self.assertEqual(decision["decision"], "block")
        idea = store.load_ideas()[0]
        self.assertEqual(idea["text"], "回测结果也存一份 csv")
        self.assertEqual(idea["project"], "stock_tracking")
        self.assertEqual(idea["context"], "改 Strategy.swift 的回测")
        sess = store.get_session("claude:s5")
        self.assertEqual(sess["turn"], 1)  # the idea did not count as a prompt
        self.assertEqual(sess["last_user"], "改 Strategy.swift 的回测")

    def test_normal_prompt_prints_nothing(self):
        rc, out = run_claude_hook({"session_id": "s6", "cwd": "/x", "hook_event_name": "UserPromptSubmit",
                                   "prompt": "a+b ++ c"})
        self.assertEqual(out, "")
        self.assertEqual(store.load_ideas(), [])

    def test_cli_idea_files_under_session_project_and_done(self):
        cwd = os.getcwd()
        cli.main(["hook", "codex", json.dumps({"type": "agent-turn-complete", "thread-id": "i1", "cwd": cwd,
                                               "input-messages": ["加每周总结"], "last-assistant-message": "ok"})])
        with redirect_stdout(io.StringIO()):
            cli.main(["idea", "周总结里加咖啡因时间线"])
            cli.main(["idea", "-p", "inbox", "wwi", "go", "跳到", "tmux"])
        ideas = store.load_ideas()
        self.assertEqual(ideas[0]["project"], os.path.basename(cwd))
        self.assertEqual(ideas[0]["context"], "加每周总结")
        self.assertEqual(ideas[1]["text"], "wwi go 跳到 tmux")
        with redirect_stdout(io.StringIO()) as out:
            cli.main(["show", "1"])
        self.assertIn("咖啡因", out.getvalue())
        self.assertNotIn("tmux", out.getvalue())
        with redirect_stdout(io.StringIO()):
            cli.main(["ideas", "done", "1"])
        self.assertEqual([i["id"] for i in cli.open_ideas()], [2])
        with redirect_stdout(io.StringIO()) as out:
            cli.main(["ls"])
        self.assertIn("1 open idea ", out.getvalue())

    def test_idea_outside_any_project_goes_to_inbox(self):
        with mock.patch("os.getcwd", return_value=self.tmp.name), redirect_stdout(io.StringIO()):
            cli.main(["idea", "随便一个想法"])
        self.assertEqual(store.load_ideas()[0]["project"], "inbox")


class Cli(Base):
    def test_ls_and_show(self):
        cli.main(["hook", "codex", json.dumps({"type": "agent-turn-complete", "thread-id": "aa", "cwd": "/p/oura",
                                               "input-messages": ["加睡眠目标"], "last-assistant-message": "要不要先做数据时效修正？"})])
        run_claude_hook({"session_id": "bb", "cwd": "/p/stock_tracking", "hook_event_name": "UserPromptSubmit",
                         "prompt": "改 Strategy.swift"})
        with redirect_stdout(io.StringIO()) as out:
            cli.main(["ls"])
        lines = out.getvalue().splitlines()
        self.assertIn("WAITING", lines[1])
        self.assertIn("oura", lines[1])
        self.assertIn("RUNNING", lines[2])
        with redirect_stdout(io.StringIO()) as out:
            cli.main(["show", "1"])
        self.assertIn("要你决定", out.getvalue())

    def test_note_uses_cwd(self):
        cwd = os.getcwd()
        cli.main(["hook", "codex", json.dumps({"type": "agent-turn-complete", "thread-id": "n1", "cwd": cwd,
                                               "input-messages": ["x"], "last-assistant-message": "done"})])
        with redirect_stdout(io.StringIO()):
            cli.main(["note", "回来先跑测试"])
        self.assertEqual(store.get_session("codex:n1")["note"], "回来先跑测试")

    def test_fit_handles_wide_chars(self):
        self.assertEqual(text.display_width(text.fit("睡眠目标睡眠目标", 9)), 9)
        self.assertEqual(text.fit("abc", 5), "abc  ")


class Go(Base):
    def test_capture_reads_terminal_env(self):
        env = {"TERM_PROGRAM": "tmux", "TMUX": "/tmp/tmux-501/default,123,0", "TMUX_PANE": "%7",
               "ITERM_SESSION_ID": "w0t2p0:ABC-123"}
        with mock.patch.object(focus, "_controlling_tty", return_value="/dev/ttys004"):
            term = focus.capture(env, pid=1)
        self.assertEqual(term, {"program": "tmux", "tmux_pane": "%7", "tmux_socket": "/tmp/tmux-501/default",
                                "iterm": "ABC-123", "tty": "/dev/ttys004"})

    def test_hook_records_terminal(self):
        with mock.patch.object(focus, "capture", return_value={"program": "iTerm.app", "tty": "/dev/ttys009"}):
            run_claude_hook({"session_id": "t1", "cwd": "/p/x", "hook_event_name": "UserPromptSubmit", "prompt": "hi"})
        self.assertEqual(store.get_session("claude:t1")["term"]["tty"], "/dev/ttys009")
        # an idea is blocked before anything about the session (terminal included) is touched
        with mock.patch.object(focus, "capture") as cap:
            rc, out = run_claude_hook({"session_id": "t1", "cwd": "/p/x", "hook_event_name": "UserPromptSubmit",
                                       "prompt": "++ later"})
        cap.assert_not_called()
        self.assertEqual(json.loads(out)["decision"], "block")
        self.assertEqual(store.get_session("claude:t1")["turn"], 1)

    def test_url_roundtrip_and_strict_parsing(self):
        url = focus.url_for("claude:5f1c-aa")
        self.assertEqual(focus.key_from_url(url), "claude:5f1c-aa")
        for bad in ("wwi://go/", "http://go/claude:x", "wwi://go/a b", "wwi://go/x;rm -rf ~"):
            self.assertIsNone(focus.key_from_url(bad))

    def test_go_and_link_focus_the_session(self):
        with mock.patch.object(focus, "capture", return_value={"program": "iTerm.app", "tty": "/dev/ttys009"}):
            run_claude_hook({"session_id": "g1", "cwd": "/p/oura", "hook_event_name": "UserPromptSubmit", "prompt": "x"})
        with mock.patch.object(focus, "focus", return_value=(True, "iTerm2 tab")) as f:
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(["go", "oura"]), 0)
            self.assertIn("iTerm2 tab", out.getvalue())
            self.assertEqual(cli.main(["_open", focus.url_for("claude:g1")]), 0)
            self.assertEqual(cli.main(["_open", focus.url_for("claude:nope")]), 1)
        self.assertEqual(f.call_count, 2)


class Notify(Base):
    def _sent(self, links_installed):
        if links_installed:
            (store.home() / "links-installed").write_text("x")
        with mock.patch.object(notify.sys, "platform", "darwin"), \
                mock.patch.object(notify, "_terminal_notifier", return_value="/opt/homebrew/bin/terminal-notifier"), \
                mock.patch.object(notify.subprocess, "Popen") as popen:
            notify.send("oura · codex needs you", "-x 有没有便血？", "codex:aa")
        return popen.call_args[0][0]

    def test_click_opens_the_link(self):
        cmd = self._sent(links_installed=True)
        self.assertEqual(cmd[0], "/opt/homebrew/bin/terminal-notifier")
        self.assertEqual(cmd[cmd.index("-open") + 1], focus.url_for("codex:aa"))
        self.assertEqual(cmd[cmd.index("-group") + 1], "codex:aa")
        self.assertFalse(cmd[cmd.index("-message") + 1].startswith("-"))

    def test_click_runs_wwi_go_without_links(self):
        cmd = self._sent(links_installed=False)
        self.assertNotIn("-open", cmd)
        self.assertTrue(cmd[cmd.index("-execute") + 1].endswith("go codex:aa"))


class Panel(Base):
    def test_move_follows_the_session_and_clamps(self):
        rows = [("idle", {"key": "a"}), ("idle", {"key": "b"}), ("idle", {"key": "c"})]
        self.assertEqual(tui.move(rows, "a", 1), "b")
        self.assertEqual(tui.move(rows, "c", 1), "c")
        self.assertEqual(tui.move(rows, "gone", -1), "a")
        self.assertIsNone(tui.move([], None, 1))

    def test_card_and_idea_for_selected_session(self):
        cli.main(["hook", "codex", json.dumps({"type": "agent-turn-complete", "thread-id": "aa", "cwd": "/p/oura",
                                               "input-messages": ["加睡眠目标"], "last-assistant-message": "要不要先做？"})])
        sess = store.get_session("codex:aa")
        self.assertTrue(any("要你决定" in line for line in tui.card_lines(sess)))
        idea = tui.save_idea("  周总结加咖啡因  ", sess)
        self.assertEqual((idea["project"], idea["text"], idea["session"]), ("oura", "周总结加咖啡因", "codex:aa"))
        self.assertIsNone(tui.save_idea("   ", sess))


def ls_output(*args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        cli.main(["ls", *args])
    return buf.getvalue()


class SessionEnd(Base):
    def prompt(self, sid, cwd, term, text="做点事"):
        with mock.patch.object(hooks, "_term", return_value=term):
            run_claude_hook({"session_id": sid, "cwd": cwd, "hook_event_name": "UserPromptSubmit", "prompt": text})
            run_claude_hook({"session_id": sid, "cwd": cwd, "hook_event_name": "Stop"})

    def test_session_end_hides_it_until_all(self):
        self.prompt("s1", "/p/oura", {"tty": "/dev/ttys001"})
        self.assertIn("oura", ls_output())
        rc, out = run_claude_hook({"session_id": "s1", "cwd": "/p/oura", "hook_event_name": "SessionEnd",
                                   "reason": "prompt_input_exit"})
        self.assertEqual((rc, out), (0, ""))
        self.assertEqual(store.get_session("claude:s1")["status"], "ended")
        self.assertNotIn("oura", ls_output())
        self.assertIn("ENDED", ls_output("-a"))
        self.assertEqual([s["key"] for _, s in cli.inbox(True)], ["claude:s1"])
        self.assertEqual(cli.inbox(False), [])
        hooks.work("claude:s1", 1, False, delay=0)  # a card worker that finishes late does not revive it
        self.assertEqual(store.get_session("claude:s1")["status"], "ended")
        self.prompt("s1", "/p/oura", {"tty": "/dev/ttys001"}, "接着做")  # resumed: back in the inbox
        self.assertNotEqual(store.get_session("claude:s1")["status"], "ended")

    def test_session_end_for_an_unknown_session_adds_nothing(self):
        run_claude_hook({"session_id": "zz", "cwd": "/p", "hook_event_name": "SessionEnd"})
        self.assertIsNone(store.get_session("claude:zz"))

    def test_clear_ends_the_earlier_session_in_the_same_terminal(self):
        here = {"tty": "/dev/ttys001", "tmux_socket": "/tmp/tmux", "tmux_pane": "%1"}
        self.prompt("old", "/p/oura", here)
        self.prompt("other_pane", "/p/oura", {**here, "tmux_pane": "%2", "tty": "/dev/ttys002"})
        self.prompt("other_dir", "/p/web", here)
        self.prompt("codex_like", "/p/oura", {"tty": "/dev/ttys009"})
        with mock.patch.object(hooks, "_term", return_value=here):
            rc, out = run_claude_hook({"session_id": "new", "cwd": "/p/oura", "hook_event_name": "SessionStart",
                                       "source": "clear"})
        self.assertEqual((rc, out), (0, ""))  # SessionStart stdout would go into the context
        status = {k: s["status"] for k, s in store.load_sessions().items()}
        self.assertEqual(status["claude:old"], "ended")
        self.assertNotEqual(status["claude:other_pane"], "ended")
        self.assertNotEqual(status["claude:other_dir"], "ended")
        self.assertNotEqual(status["claude:codex_like"], "ended")
        self.assertNotIn("claude:new", status)  # it appears with its first prompt

    def test_startup_does_not_end_anything(self):
        self.prompt("old", "/p/oura", {"tty": "/dev/ttys001"})
        with mock.patch.object(hooks, "_term", return_value={"tty": "/dev/ttys001"}):
            run_claude_hook({"session_id": "new", "cwd": "/p/oura", "hook_event_name": "SessionStart",
                             "source": "startup"})
        self.assertNotEqual(store.get_session("claude:old")["status"], "ended")

    def test_same_terminal(self):
        self.assertTrue(hooks.same_terminal({"tty": "/dev/a"}, {"tty": "/dev/a", "program": "x"}))
        self.assertFalse(hooks.same_terminal({"tty": "/dev/a"}, {"tty": "/dev/b"}))
        self.assertFalse(hooks.same_terminal({"iterm": "u1", "tty": "/dev/a"}, {"iterm": "u2", "tty": "/dev/a"}))
        self.assertFalse(hooks.same_terminal({}, {"tty": "/dev/a"}))


PASTE = "<pasted_content id=\"b87c\">\n" + "改 wwi watch 的界面。" * 30 + "\n</pasted_content id=\"b87c\">"


class Wrappers(Base):
    def test_strip_wrappers(self):
        sw = text.strip_wrappers
        self.assertEqual(sw("看看这个 <pasted_content id=\"x\">短的</pasted_content>"), "看看这个 短的")
        self.assertEqual(sw("<environment_context>cwd</environment_context>\n修 bug"), "修 bug")
        self.assertEqual(sw("修 <system-reminder>noise</system-reminder>bug"), "修 bug")
        self.assertEqual(sw("a <b>bold</b> word"), "a <b>bold</b> word")  # ordinary markup stays
        long = sw(PASTE)
        self.assertTrue(long.startswith("[pasted] 改 wwi watch 的界面。"))
        self.assertNotIn("pasted_content", long)
        cut = text.trunc("<pasted_content id=\"x\">" + "很长" * 200, 300)  # truncation ate the closing tag
        self.assertNotIn("pasted_content", sw(cut))
        self.assertIs(text.strip_codex_context, sw)

    def test_claude_prompt_and_transcript(self):
        tp = os.path.join(self.tmp.name, "t.jsonl")
        write_transcript(tp, [user(PASTE), assistant({"type": "text", "text": "好的，开始改。"})])
        base = {"session_id": "p1", "cwd": "/p/wwi", "transcript_path": tp}
        run_claude_hook({**base, "hook_event_name": "UserPromptSubmit", "prompt": PASTE})
        sess = store.get_session("claude:p1")
        for field in ("goal", "last_user"):
            self.assertTrue(sess[field].startswith("[pasted] 改 wwi watch"), sess[field])
        first, recent = text.read_claude_transcript(tp)
        self.assertTrue(first.startswith("[pasted] ") and "<" not in first)
        self.assertTrue(recent[0]["text"].startswith("[pasted] "))
        self.assertIn("[pasted] 改 wwi watch", ls_output())
        self.assertNotIn("pasted_content", ls_output())

    def test_codex_input(self):
        cli.main(["hook", "codex", json.dumps({"type": "agent-turn-complete", "thread-id": "cx", "cwd": "/p/wwi",
                                               "input-messages": [PASTE], "last-assistant-message": "ok"})])
        sess = store.get_session("codex:cx")
        self.assertTrue(sess["last_user"].startswith("[pasted] "))
        self.assertEqual(sess["recent"][0]["text"][:9], "[pasted] ")

    def test_old_sessions_are_cleaned_for_display(self):
        store.update_session("claude:old", {"agent": "claude", "project": "wwi", "status": "working",
                                            "status_since": time.time(), "last_user": text.trunc(PASTE, 300)})
        out = ls_output()
        self.assertIn("[pasted]", out)
        self.assertNotIn("pasted_content", out)


class FakeCurses:
    """Just enough of the curses module to draw the panel into a grid of cells."""
    A_NORMAL, A_BOLD, A_DIM, A_REVERSE = 0, 1 << 8, 1 << 9, 1 << 10
    COLOR_BLACK, COLOR_RED, COLOR_GREEN, COLOR_YELLOW = 0, 1, 2, 3
    COLORS = 256
    KEY_UP, KEY_DOWN, KEY_ENTER, KEY_BACKSPACE, KEY_RESIZE = 259, 258, 343, 263, 410
    error = Exception

    def __init__(self):
        self.pairs = {}

    def curs_set(self, n): pass
    def has_colors(self): return True
    def start_color(self): pass
    def use_default_colors(self): pass
    def init_pair(self, n, fg, bg): self.pairs[n] = (fg, bg)
    def color_pair(self, n): return n << 16
    def resizeterm(self, h, w): pass
    def update_lines_cols(self): pass


class FakeScreen:
    def __init__(self, h, w):
        self.h, self.w = h, w
        self.erase()

    def erase(self):
        self.cells = [[(" ", 0)] * self.w for _ in range(self.h)]

    clear = erase

    def getmaxyx(self): return self.h, self.w
    def keypad(self, on): pass
    def timeout(self, ms): pass
    def refresh(self): pass

    def addstr(self, y, x, s, attr=0):
        for ch in s:
            cw = text.char_width(ch)
            assert x + cw <= self.w, (y, x, s)
            self.cells[y][x] = (ch, attr)
            if cw == 2:
                self.cells[y][x + 1] = ("", attr)
            x += cw

    def line(self, y):
        return "".join(ch for ch, _ in self.cells[y]).rstrip()

    def attrs(self, y, start, end):
        return {a for _, a in self.cells[y][start:end]}


class CursesPanel(Base):
    def setUp(self):
        super().setUp()
        for tid, proj, ask in (("aa", "睡眠追踪", "要不要先做周报？"), ("bb", "web", "")):
            cli.main(["hook", "codex", json.dumps({"type": "agent-turn-complete", "thread-id": tid, "cwd": f"/p/{proj}",
                                                   "input-messages": ["加睡眠目标"], "last-assistant-message": ask or "done."})])
        self.c = FakeCurses()

    def draw(self, h, w):
        scr = FakeScreen(h, w)
        panel = tui.Panel(scr, self.c, 2.0, False)
        with mock.patch.object(tui.os, "get_terminal_size", side_effect=OSError):
            panel.draw()
        return panel, scr

    def test_header_list_preview_and_hints(self):
        panel, scr = self.draw(24, 90)
        lines = [scr.line(y) for y in range(24)]
        self.assertTrue(lines[1].lstrip().startswith("#  STATUS"))
        self.assertIn("睡眠追踪", lines[2])
        self.assertIn("web", lines[3])
        self.assertTrue(lines[4].startswith("─"))
        self.assertTrue(any("要你决定" in l for l in lines[5:]))
        self.assertEqual(lines[23].strip(), tui.HELP)
        # columns line up whatever the project name's width
        col = [text.display_width(l[: l.index("codex")]) for l in lines[2:4]]
        self.assertEqual(col[0], col[1])
        self.assertEqual(text.display_width(lines[1][: lines[1].index("AGENT")]), col[0])

    def test_status_colour_only_in_status_column(self):
        panel, scr = self.draw(24, 90)
        (st0, _), (st1, _) = panel.rows
        start = 2 + 4  # marker, then "NN  "
        w0, w1 = start + len(cli.LABEL[st0]), start + len(cli.LABEL[st1])
        self.assertEqual(scr.attrs(2, start, w0), {panel.sel_status[st0]})
        self.assertEqual(scr.attrs(3, start, w1), {panel.status[st1]})
        self.assertEqual(scr.attrs(2, 0, start) | scr.attrs(2, w0, 80), {panel.sel_attr})  # the rest: grey bar, no red
        self.assertEqual(scr.attrs(3, w1, 80), {0})
        self.assertNotEqual(panel.sel_status[st0], panel.status[st0])

    def test_short_terminal_cuts_the_preview_not_the_list(self):
        panel, scr = self.draw(7, 60)
        self.assertIn("睡眠追踪", scr.line(2))
        self.assertIn("web", scr.line(3))
        self.assertEqual(scr.line(6).strip(), text.clip(" " + tui.HELP, 59).strip())
        self.assertEqual(tui.layout(5, 2, 0), (2, 0, 0))
        self.assertEqual(tui.layout(4, 5, 4), (1, 4, 0))
        self.assertEqual(tui.layout(30, 2, 1, extra=1), (2, 0, 24))

    def test_clip_counts_wide_characters(self):
        self.assertEqual(text.display_width(text.clip("睡眠追踪 abc", 6)), 6)
        self.assertTrue(text.clip("睡眠追踪 abc", 6).startswith("睡眠…"))
        self.assertEqual(text.clip("a  b", 6), "a  b  ")


class FakeTmux:
    """Answers the tmux commands focus.py runs. panes: pane id -> session name; `current` is wwi's own session."""

    def __init__(self, panes, current=""):
        self.panes, self.current, self.calls = panes, current, []

    def __call__(self, cmd, timeout=5):
        import subprocess

        self.calls.append(cmd)
        args = cmd[3:] if cmd[1:2] == ["-S"] else cmd[1:]
        out, rc = "", 0
        if args[0] == "display":
            if "-t" in args:
                pane = args[args.index("-t") + 1]
                if pane not in self.panes:
                    return subprocess.CompletedProcess(cmd, 1, "", f"can't find pane: {pane}")
                if args[-1] == "#{pane_id}":
                    out = pane
                elif "pane_current_command" in args[-1]:
                    out = f"{getattr(self, 'command', 'claude')}\t{getattr(self, 'tty', '')}"
                else:
                    out = self.panes[pane]
            else:
                out = self.current
        elif args[0] == "has-session":
            rc = 0 if self.current else 1
        elif args[0] == "list-clients":
            out = ""
        elif args[0] == "capture-pane":
            out = getattr(self, "screen", "")
        elif args[0] == "send-keys":
            rc = getattr(self, "send_rc", 0)
        return subprocess.CompletedProcess(cmd, rc, out + "\n", "")

    def ran(self, verb):
        return [c for c in self.calls if verb in c]


TMUX_SESS = {"key": "claude:t1", "project": "oura", "agent": "claude",
             "term": {"tmux_socket": "/tmp/tmux-501/default", "tmux_pane": "%7", "tty": "/dev/ttys004"}}


class Tmux(Base):
    def setUp(self):
        super().setUp()
        mock.patch.object(focus, "_which", side_effect=lambda n: "/opt/homebrew/bin/" + n).start()
        mock.patch.object(focus.sys, "platform", "darwin").start()
        self.iterm = mock.patch.object(focus, "_focus_iterm", return_value=False).start()
        self.terminal = mock.patch.object(focus, "_focus_terminal_app", return_value=True).start()
        self.addCleanup(mock.patch.stopall)

    def use(self, tmux, env):
        mock.patch.object(focus, "_run", tmux).start()
        mock.patch.dict(os.environ, env).start()
        if "TMUX" not in env:
            os.environ.pop("TMUX", None)

    def test_live_pane_wwi_in_the_same_tmux(self):
        tmux = FakeTmux({"%7": "agents"}, current="main")
        self.use(tmux, {"TMUX": "/tmp/tmux-501/default,123,0"})
        ok, where = focus.focus(TMUX_SESS)
        self.assertEqual((ok, where), (True, "tmux pane %7"))
        self.assertEqual(tmux.calls[0], ["/opt/homebrew/bin/tmux", "-S", "/tmp/tmux-501/default",
                                         "display", "-p", "-t", "%7", "#{pane_id}"])
        self.assertEqual([c[3:] for c in tmux.calls if c[3] != "display"],
                         [["switch-client", "-t", "%7"], ["select-window", "-t", "%7"], ["select-pane", "-t", "%7"]])
        self.assertFalse(self.terminal.called)
        self.assertIsNone(focus.attach_argv(TMUX_SESS))  # already in tmux: never attach inside it

    def test_same_tmux_session_needs_no_switch(self):
        tmux = FakeTmux({"%7": "agents"}, current="agents")
        self.use(tmux, {"TMUX": "/tmp/tmux-501/default,123,0"})
        self.assertTrue(focus.focus(TMUX_SESS)[0])
        self.assertEqual(tmux.ran("switch-client"), [])
        self.assertEqual(len(tmux.ran("select-pane")), 1)

    def test_closed_pane_falls_back_to_the_terminal_app(self):
        tmux = FakeTmux({}, current="main")
        self.use(tmux, {"TMUX": "/tmp/tmux-501/default,123,0"})
        ok, where = focus.focus(TMUX_SESS)
        self.assertEqual((ok, where), (True, "Terminal tab"))
        self.terminal.assert_called_once_with("/dev/ttys004")
        self.assertEqual(tmux.ran("select-pane"), [])
        os.environ.pop("TMUX")
        self.assertIsNone(focus.attach_argv(TMUX_SESS))

    def test_outside_tmux_go_attaches(self):
        tmux = FakeTmux({"%7": "agents"})
        self.use(tmux, {})
        store.update_session("claude:t1", {**TMUX_SESS, "status": "idle", "status_since": time.time()})
        out = io.StringIO()
        out.isatty = lambda: True
        with mock.patch.object(sys.stdin, "isatty", return_value=True), mock.patch.object(cli.os, "execvp") as execvp, \
                redirect_stdout(out):
            cli.main(["go", "1"])
        execvp.assert_called_once()
        self.assertEqual(execvp.call_args.args[1],
                         ["/opt/homebrew/bin/tmux", "-S", "/tmp/tmux-501/default", "attach", "-t", "agents",
                          ";", "select-window", "-t", "%7", ";", "select-pane", "-t", "%7"])

    def test_outside_tmux_without_a_terminal_selects_and_raises(self):
        """A notification click runs `wwi go` with no tty: attaching is impossible, so select and raise."""
        tmux = FakeTmux({"%7": "agents"})
        self.use(tmux, {})
        store.update_session("claude:t1", {**TMUX_SESS, "status": "idle", "status_since": time.time()})
        with mock.patch.object(cli.os, "execvp") as execvp, redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["go", "1"]), 0)
        self.assertFalse(execvp.called)
        self.assertEqual(len(tmux.ran("select-pane")), 1)
        self.assertTrue(self.terminal.called)

    def test_new_creates_the_agents_session_then_adds_windows(self):
        proj = Path(self.tmp.name) / "oura"
        proj.mkdir()
        tmux = FakeTmux({})
        self.use(tmux, {"SHELL": "/bin/zsh"})
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["new", str(proj)]), 0)
        (new,) = tmux.ran("new-session")
        self.assertEqual(new[1:8], ["new-session", "-d", "-s", "agents", "-n", "oura", "-c"])
        self.assertEqual(new[8], str(proj))
        self.assertEqual(new[9], "/bin/zsh -lc 'claude; exec /bin/zsh -l'")
        self.assertIn("agents", out.getvalue())
        tmux.current = "agents"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["new", str(proj), "codex"]), 0)
        (win,) = tmux.ran("new-window")
        self.assertEqual(win[1:5], ["new-window", "-t", "agents:", "-n"])
        self.assertIn("codex;", win[-1])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["new", str(proj / "missing")]), 1)


FIXTURES = ROOT / "tests" / "fixtures"


def at(spec, zone):
    """Epoch seconds of a wall-clock time somewhere: at("2026-08-05 20:38", "America/Los_Angeles")."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.strptime(spec, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(zone)).timestamp()


class LimitTimes(unittest.TestCase):
    def test_time_only_is_today_or_tomorrow(self):
        msg = "You've hit your session limit · resets 10:10pm (America/Los_Angeles)"  # the real 2.1.221 text
        now = at("2026-08-05 20:38", "America/Los_Angeles")
        self.assertEqual(limits.parse_reset(msg, now), at("2026-08-05 22:10", "America/Los_Angeles"))
        late = at("2026-08-05 23:00", "America/Los_Angeles")
        self.assertEqual(limits.parse_reset(msg, late), at("2026-08-06 22:10", "America/Los_Angeles"))
        self.assertEqual(limits.parse_reset("resets 3pm (Asia/Shanghai)", at("2026-12-05 09:00", "Asia/Shanghai")),
                         at("2026-12-05 15:00", "Asia/Shanghai"))
        self.assertEqual(limits.parse_reset("resets 12am (UTC)", at("2026-12-05 09:00", "UTC")),
                         at("2026-12-06 00:00", "UTC"))
        # the zone is the message's, not the machine's: 3:45pm in LA is 23:45 UTC
        self.assertEqual(limits.parse_reset("resets 3:45pm (America/Los_Angeles)", at("2026-12-05 20:00", "UTC")),
                         at("2026-12-05 23:45", "UTC"))
        # already past in LA though it's still "today" in UTC: tomorrow, LA time
        self.assertEqual(limits.parse_reset("resets 3:45pm (America/Los_Angeles)", at("2026-12-06 01:00", "UTC")),
                         at("2026-12-06 15:45", "America/Los_Angeles"))

    def test_weekday_and_date(self):
        sat = at("2026-12-05 10:00", "UTC")  # a Saturday
        self.assertEqual(limits.parse_reset("resets Mon 12:00am (UTC)", sat), at("2026-12-07 00:00", "UTC"))
        mon = at("2026-12-07 10:00", "UTC")
        self.assertEqual(limits.parse_reset("resets Mon 12:00am (UTC)", mon), at("2026-12-14 00:00", "UTC"))
        self.assertEqual(limits.parse_reset("resets Mon 11pm (UTC)", mon), at("2026-12-07 23:00", "UTC"))
        dec = at("2026-12-05 10:00", "Europe/London")
        for text in ("resets Apr 26 7:30pm (Europe/London)", "resets Apr 26, 7:30pm (Europe/London)",
                     "resets Apr 26, 2027, 7:30pm (Europe/London)"):
            self.assertEqual(limits.parse_reset(text, dec), at("2027-04-26 19:30", "Europe/London"), text)
        self.assertEqual(limits.parse_reset("resets Dec 6, 7pm (UTC)", at("2026-12-05 10:00", "UTC")),
                         at("2026-12-06 19:00", "UTC"))
        self.assertEqual(limits.parse_reset("try again at Nov 27th, 2026 2:33 AM (UTC)", sat), at("2026-11-27 02:33", "UTC"))

    def test_no_zone_follows_this_machines_daylight_saving(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        with mock.patch.dict(os.environ, {"TZ": "America/Los_Angeles"}):
            time.tzset()
            try:
                now = at("2026-12-05 10:00", "America/Los_Angeles")  # winter (PST); April is PDT
                got = limits.parse_reset("resets Apr 26 7:30pm", now)
            finally:
                pass
        time.tzset()
        self.assertEqual(got, datetime(2027, 4, 26, 19, 30, tzinfo=ZoneInfo("America/Los_Angeles")).timestamp())

    def test_no_zone_means_this_machine(self):
        from datetime import datetime

        now = time.time()
        got = limits.parse_reset("· resets 11:59pm", now)
        dt = datetime.fromtimestamp(got)
        self.assertEqual((dt.hour, dt.minute), (23, 59))
        self.assertTrue(0 < got - now <= 86400)

    def test_not_a_reset(self):
        for text in ("", "Login reached its time limit · Please run /login", "resets soon", "resets 25:00pm",
                     "resets Foo 3pm"):
            self.assertIsNone(limits.parse_reset(text), text)

    def test_limit_type(self):
        self.assertEqual(limits.limit_type("You've hit your session limit · resets 10:10pm"), "session")
        self.assertEqual(limits.limit_type("You've hit your 5-hour limit · resets 3pm"), "session")
        self.assertEqual(limits.limit_type("You've hit your weekly limit · resets Mon 12am"), "weekly")
        self.assertEqual(limits.limit_type("You've hit your Opus limit · resets Apr 26, 7:30pm"), "opus")
        self.assertEqual(limits.limit_type("Rate limited"), "")

    def test_countdown(self):
        self.assertEqual(limits.countdown(1000 + 2 * 3600 + 13 * 60, 1000), "2h13m")
        self.assertEqual(limits.countdown(1000 + 30, 1000), "1m")
        self.assertEqual(limits.countdown(1000 + 3 * 86400 + 4 * 3600, 1000), "3d4h")
        self.assertEqual(limits.countdown(900, 1000), "now")


def stop_failure(sid, cwd, transcript="", text="", error="rate_limit", term=None):
    payload = {"session_id": sid, "cwd": cwd, "hook_event_name": "StopFailure", "error": error,
               "transcript_path": transcript, "last_assistant_message": text}
    with mock.patch.object(hooks, "_term", return_value=term):
        return run_claude_hook(payload)


class LimitBase(Base):
    def setUp(self):
        super().setUp()
        self.pushed = []
        mock.patch.object(notify, "broadcast", side_effect=lambda line, *a: self.pushed.append(line)).start()
        self.addCleanup(mock.patch.stopall)

    def prompt(self, sid, cwd, text="把止盈改成按 R 倍数计算", term=None):
        with mock.patch.object(hooks, "_term", return_value=term):
            run_claude_hook({"session_id": sid, "cwd": cwd, "hook_event_name": "UserPromptSubmit", "prompt": text})

    def copy_fixture(self, name):
        dst = Path(self.tmp.name) / name
        dst.write_text((FIXTURES / name).read_text())
        return str(dst)


    def limit_two(self, zh=True, reset_in=3 * 3600, term=None):
        t0 = time.time()
        msg = time.strftime("You've hit your session limit · resets %I:%M%p", time.localtime(t0 + reset_in))
        for sid, proj in (("a", "oura"), ("b", "stock_tracking")):
            self.prompt(sid, f"/p/{proj}", "加睡眠目标" if zh else "add sleep goals", term=term)
            stop_failure(sid, f"/p/{proj}", "", msg.replace(" 0", " "), term=term)
        return store.read_state("pending_wakes")["claude:session"]["resets_at"]

    def fake_clock(self, start):
        clock = [start]
        sleeps = []

        def sleep(sec):
            sleeps.append(sec)
            clock[0] += sec

        return clock, sleeps, (lambda: clock[0]), sleep


class Limits(LimitBase):
    def test_real_transcripts(self):
        info = limits.from_transcript(str(FIXTURES / "rate_limit_2.1.221.jsonl"))
        self.assertEqual(info["type"], "session")
        self.assertTrue(info["text"].startswith("You've hit your session limit"))
        self.assertGreater(info["resets_at"], time.time())
        self.assertIsNone(limits.from_transcript(str(FIXTURES / "auth_failed_2.1.336.jsonl")))

    def test_quota_limits_win_over_the_text(self):
        # quotaLimits as Claude Code 2.1.337 writes it (its shape is in the binary; no live sample yet)
        entry = json.loads((FIXTURES / "rate_limit_2.1.221.jsonl").read_text().splitlines()[1])
        entry["quotaLimits"] = {"status": "rejected", "rateLimitType": "seven_day_opus", "resetsAt": 1798000000}
        tp = Path(self.tmp.name) / "q.jsonl"
        tp.write_text(json.dumps(entry) + "\n")
        self.assertEqual(limits.from_transcript(str(tp))["type"], "opus")
        self.assertEqual(limits.from_transcript(str(tp))["resets_at"], 1798000000)

    def test_stop_failure_marks_the_session_limited(self):
        self.prompt("s1", "/p/stock_tracking")
        self.prompt("s2", "/p/web", "fix the build")
        run_claude_hook({"session_id": "s2", "cwd": "/p/web", "hook_event_name": "Stop"})
        self.prompt("s3", "/p/blog", "rss")
        rc, out = stop_failure("s1", "/p/stock_tracking", self.copy_fixture("rate_limit_2.1.221.jsonl"))
        self.assertEqual((rc, out), (0, ""))
        sess = store.get_session("claude:s1")
        self.assertEqual(sess["status"], "limited")
        self.assertEqual(sess["limit"]["type"], "session")
        self.assertEqual([st for st, _ in cli.inbox()], ["idle", "limited", "working"])
        line = [l for l in ls_output().splitlines() if "stock_tracking" in l][0]
        self.assertIn("LIMITED", line)
        # 10:10pm in Los Angeles, shown in this machine's time zone (UTC on CI: 6:10am)
        local = limits.clock(sess["limit"]["resets_at"])
        self.assertIn(time.strftime("%H:%M", time.gmtime(sess["limit"]["resets_at"])), ("05:10", "06:10"))
        self.assertRegex(line, rf"resets {re.escape(local)} · (\d+h\d\dm|\d+m)$")
        v = cli.card_view("limited", sess)
        self.assertEqual(v["rows"][0][:2], ("limit", "额度"))
        self.assertTrue(v["rows"][0][2].startswith(f"5 小时额度 · resets {local}"))
        ep = store.read_state("pending_wakes")["claude:session"]
        self.assertEqual(ep["sessions"], ["claude:s1"])

    def test_falls_back_to_the_message_and_ignores_other_failures(self):
        self.prompt("s1", "/p/oura", "weekly report")
        stop_failure("s1", "/p/oura", "", "You've hit your weekly limit · resets Mon 12:00am (UTC)")
        sess = store.get_session("claude:s1")
        self.assertEqual((sess["status"], sess["limit"]["type"]), ("limited", "weekly"))
        self.assertEqual(cli.card_view("limited", sess)["rows"][0][2].split(" · ")[0], "weekly limit")
        self.prompt("s2", "/p/web")
        stop_failure("s2", "/p/web", self.copy_fixture("auth_failed_2.1.336.jsonl"), "Please run /login",
                     error="authentication_failed")
        stop_failure("s2", "/p/web", "", "Rate limited, retrying")  # a plain 429: no reset to wait for
        self.assertEqual(store.get_session("claude:s2")["status"], "working")

    def test_hook_starts_one_waiter_per_limit(self):
        os.environ.pop("WWI_SYNC")
        msg = "You've hit your session limit · resets 11:59pm"
        with mock.patch.object(limits.subprocess, "Popen") as popen, mock.patch.object(hooks, "spawn_worker"), \
                mock.patch.object(limits, "_alive", side_effect=lambda pid, ep="": pid == 4242):
            popen.return_value.pid = 4242
            for sid in ("a", "b"):
                self.prompt(sid, f"/p/{sid}")
                rc, out = stop_failure(sid, f"/p/{sid}", "", msg)
                self.assertEqual((rc, out), (0, ""))
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(popen.call_args.args[0][-2:], ["_wake", "claude:session"])
        self.assertEqual(store.read_state("pending_wakes")["claude:session"]["sessions"], ["claude:a", "claude:b"])

    def test_install_registers_stop_failure(self):
        p = install.claude_settings_path()
        install.install_claude()
        group = json.loads(p.read_text())["hooks"]["StopFailure"][0]
        self.assertEqual(group["matcher"], "rate_limit")
        install.uninstall_claude()
        self.assertNotIn("StopFailure", json.loads(p.read_text()).get("hooks", {}))

    def test_one_push_for_all_then_one_when_back(self):
        resets = self.limit_two()
        clock, sleeps, now, sleep = self.fake_clock(time.time())
        probe = mock.Mock(return_value=False)
        limits.wait("claude:session", now=now, sleep=sleep, probe=probe)
        self.assertEqual(len(self.pushed), 2)
        self.assertRegex(self.pushed[0], r"^Claude 5 小时额度用完了：oura、stock_tracking · .+ 恢复$")
        self.assertEqual(self.pushed[1], "Claude 额度恢复了：oura、stock_tracking 可以继续")
        self.assertEqual(sleeps[0], limits.GATHER)
        self.assertTrue(all(s <= limits.PROBE_EVERY for s in sleeps))
        self.assertGreaterEqual(clock[0], resets)
        self.assertEqual(probe.call_args.args, ("haiku",))
        self.assertEqual({store.get_session(k)["status"] for k in ("claude:a", "claude:b")}, {"idle"})
        self.assertTrue(store.read_state("pending_wakes")["claude:session"]["done"])
        limits.wait("claude:session", now=now, sleep=sleep, probe=probe)  # a second waiter does nothing
        self.assertEqual(len(self.pushed), 2)

    def test_english_cards_get_english(self):
        self.limit_two(zh=False)
        clock, sleeps, now, sleep = self.fake_clock(time.time())
        limits.wait("claude:session", now=now, sleep=sleep, probe=lambda m: False)
        self.assertTrue(self.pushed[0].startswith("Claude session limit reached: oura, stock_tracking · resets "))
        self.assertEqual(self.pushed[1], "Claude limit reset: oura, stock_tracking can continue")

    def test_probe_ends_the_wait_early(self):
        resets = self.limit_two(reset_in=5 * 3600)
        clock, sleeps, now, sleep = self.fake_clock(time.time())
        probe = mock.Mock(side_effect=[False, True])
        limits.wait("claude:session", now=now, sleep=sleep, probe=probe)
        self.assertEqual(probe.call_count, 2)
        self.assertLess(clock[0], resets - 3 * 3600)
        self.assertEqual(self.pushed[-1], "Claude 额度恢复了：oura、stock_tracking 可以继续")
        self.assertTrue(store.get_session("claude:a")["limit"]["early"])

    def test_no_probe_when_turned_off_or_for_another_model(self):
        self.limit_two()
        store.save_config({"limit_probe": False})
        clock, sleeps, now, sleep = self.fake_clock(time.time())
        probe = mock.Mock(return_value=True)
        limits.wait("claude:session", now=now, sleep=sleep, probe=probe)
        self.assertFalse(probe.called)
        self.assertEqual(len(self.pushed), 2)
        self.assertEqual(limits.PROBE_MODEL.get("opus"), "opus")
        self.assertIsNone(limits.PROBE_MODEL.get("fable"))

    def test_probe_command(self):
        with mock.patch.object(limits.shutil, "which", return_value="/usr/local/bin/claude"), \
                mock.patch.object(limits.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="ok", stderr="")
            self.assertTrue(limits.run_probe("haiku"))
            cmd, kw = run.call_args.args[0], run.call_args.kwargs
            self.assertEqual(cmd[:5], ["/usr/local/bin/claude", "-p", "ok", "--model", "haiku"])
            self.assertEqual(kw["env"]["WWI_INTERNAL"], "1")
            self.assertEqual(kw["cwd"], str(store.home()))
            run.return_value = mock.Mock(returncode=1, stdout="You've hit your session limit · resets 3pm", stderr="")
            self.assertFalse(limits.run_probe("haiku"))
            run.return_value = mock.Mock(returncode=0, stdout="You've hit your session limit · resets 3pm", stderr="")
            self.assertFalse(limits.run_probe("haiku"))
            run.side_effect = subprocess.TimeoutExpired("claude", 120)
            self.assertFalse(limits.run_probe("haiku"))

    def test_a_dead_waiter_is_made_up_for_by_the_next_command(self):
        self.limit_two(reset_in=3600)

        def dead(state):
            state["claude:session"].update(pid=2 ** 22 + 12345, hit_pushed=True, resets_at=time.time() - 60)
        store.edit_state("pending_wakes", dead)
        ls_output()
        self.assertEqual(self.pushed, ["Claude 额度恢复了：oura、stock_tracking 可以继续"])
        ls_output()
        self.assertEqual(len(self.pushed), 1)  # only once

    def test_a_dead_waiter_not_yet_due_is_restarted(self):
        self.limit_two(reset_in=3600)
        store.edit_state("pending_wakes", lambda st: st["claude:session"].update(pid=2 ** 22 + 12345))
        os.environ.pop("WWI_SYNC")
        with mock.patch.object(limits.subprocess, "Popen") as popen, \
                mock.patch.object(limits, "_alive", side_effect=lambda pid, ep="": pid == 4242):
            popen.return_value.pid = 4242
            ls_output()
            ls_output()
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(self.pushed, [])

    def test_a_reused_pid_is_not_our_waiter(self):
        self.assertFalse(limits._alive(os.getpid(), "claude:session"))  # this test process: not a waiter
        self.assertFalse(limits._alive(2 ** 22 + 12345, "claude:session"))
        ps = mock.Mock(stdout="/usr/bin/python3 -m wherewasi _wake claude:session\n")
        with mock.patch.object(limits.subprocess, "run", return_value=ps):
            self.assertTrue(limits._alive(os.getpid(), "claude:session"))
            self.assertFalse(limits._alive(os.getpid(), "claude:weekly"))
        self.limit_two(reset_in=3600)
        store.edit_state("pending_wakes", lambda st: st["claude:session"].update(
            pid=os.getpid(), hit_pushed=True, resets_at=time.time() - 60))
        ls_output()
        self.assertEqual(self.pushed, ["Claude 额度恢复了：oura、stock_tracking 可以继续"])

    def test_hooks_catch_up_too(self):
        self.limit_two(reset_in=3600)
        store.edit_state("pending_wakes", lambda st: st["claude:session"].update(
            pid=None, hit_pushed=True, resets_at=time.time() - 60))
        run_claude_hook({"session_id": "zz", "cwd": "/p/x", "hook_event_name": "SessionEnd"})
        self.assertEqual(self.pushed, ["Claude 额度恢复了：oura、stock_tracking 可以继续"])

    def test_a_crash_while_recovering_is_retried(self):
        self.limit_two(reset_in=3600)
        real = store.update_session
        calls = []

        def flaky(key, *a, **kw):
            calls.append(key)
            if len(calls) == 3:  # after the first session moved, before the second
                raise OSError("disk full")
            return real(key, *a, **kw)
        with mock.patch.object(limits.store, "update_session", side_effect=flaky):
            with self.assertRaises(OSError):
                limits.recover("claude:session")
        ep = store.read_state("pending_wakes")["claude:session"]
        self.assertFalse(ep.get("done"))
        self.assertEqual(self.pushed, [])
        self.assertEqual(limits.recover("claude:session"), [])  # another process holds the lease for now
        store.edit_state("pending_wakes", lambda st: st["claude:session"].update(recovering_at=time.time() - 3600))
        self.assertEqual(sorted(limits.recover("claude:session")), ["claude:a", "claude:b"])
        self.assertEqual(self.pushed, ["Claude 额度恢复了：oura、stock_tracking 可以继续"])
        self.assertTrue(store.read_state("pending_wakes")["claude:session"]["done"])

    def test_another_limit_is_not_lifted(self):
        self.limit_two()
        stop_failure("b", "/p/stock_tracking", "", "You've hit your weekly limit · resets Mon 12:00am")
        limits.recover("claude:session")
        self.assertEqual(self.pushed, ["Claude 额度恢复了：oura 可以继续"])
        self.assertEqual(store.get_session("claude:b")["status"], "limited")
        self.assertEqual(store.get_session("claude:b")["limit"]["type"], "weekly")

    def test_idle_nag_keeps_it_limited(self):
        self.limit_two()
        run_claude_hook({"session_id": "a", "cwd": "/p/oura", "hook_event_name": "Notification",
                         "message": "Claude is waiting for your input", "notification_type": "idle_prompt"})
        self.assertEqual(store.get_session("claude:a")["status"], "limited")
        limits.recover("claude:session")
        self.assertIn("oura", self.pushed[-1])

    def test_resumed_by_hand_is_left_alone(self):
        self.limit_two()
        self.prompt("a", "/p/oura", "继续")
        limits.recover("claude:session")
        self.assertEqual(self.pushed, ["Claude 额度恢复了：stock_tracking 可以继续"])
        self.assertEqual(store.get_session("claude:a")["status"], "working")


RULE = "─" * 30
SCREENS = {
    "limit and empty prompt": ("  ⎿  You've hit your session limit · resets 10:10pm\n\n"
                               f"{RULE}\n> \n{RULE}\n  ? for shortcuts", True),
    "boxed empty prompt": ("You've hit your 5-hour limit\n╭──────────╮\n│ >        │\n╰──────────╯", True),
    "empty box, limit scrolled away": (f"● Done.\n\n{RULE}\n❯ \n{RULE}\n  ⏵⏵ auto mode on", True),
    "something typed": (f"  ⎿  You've hit your session limit\n{RULE}\n> half a thought\n{RULE}", False),
    "a second line typed": (f"{RULE}\n> \n  already typed second line\n{RULE}", False),
    "a shell after it": ("> \nme@mini ~/code % rm ", False),
    "a bare > ": ("> ", False),
    "no rules around it": ("● Done.\n\n> \n", False),
    "a menu": (" Do you want to proceed?\n ❯ 1. Yes\n   2. No\n> \n", False),
    "a numbered picker": ("❯ 1. Resume\n  2. New\n", False),
    "a confirm": ("Overwrite? (y/n)\n> \n", False),
    "nothing": ("", False),
    "a shell": ("me@mini ~/code/oura % \n", False),
}


class AutoContinue(LimitBase):
    def test_screens(self):
        for name, (screen, ok) in SCREENS.items():
            self.assertIs(limits.screen_ready(screen), ok, name)

    def run_reset(self, screen, panes=("%7",), enabled=True, **tmux_attrs):
        mock.patch.object(focus, "_which", side_effect=lambda n: "/opt/homebrew/bin/" + n).start()
        tmux = FakeTmux({p: "agents" for p in panes})
        tmux.screen = screen
        tmux.__dict__.update(tmux_attrs)
        mock.patch.object(focus, "_run", tmux).start()
        if enabled:
            store.save_config({"limit_auto_continue": True})
        self.limit_two(term={"tmux_socket": "/tmp/tmux-501/default", "tmux_pane": "%7", "tty": "/dev/ttys004"})
        limits.recover("claude:session")
        return tmux

    def events(self):
        return [json.loads(l) for l in (store.home() / "events.jsonl").read_text().splitlines()]

    def test_types_continue_when_it_is_safe(self):
        tmux = self.run_reset(SCREENS["limit and empty prompt"][0])
        self.assertEqual([c[3:] for c in tmux.ran("send-keys")],
                         [["send-keys", "-t", "%7", "-l", "continue"], ["send-keys", "-t", "%7", "Enter"]] * 2)
        self.assertEqual(self.pushed[1:], ["已自动继续 oura", "已自动继续 stock_tracking"])
        self.assertEqual([e["key"] for e in self.events() if e.get("event") == "auto_continue"],
                         ["claude:a", "claude:b"])

    def test_menu_on_screen_only_tells_you(self):
        tmux = self.run_reset(SCREENS["a menu"][0])
        self.assertEqual(tmux.ran("send-keys"), [])
        self.assertEqual(self.pushed, ["Claude 额度恢复了：oura、stock_tracking 可以继续"])
        self.assertEqual(len([e for e in self.events() if e.get("event") == "auto_continue_skipped"]), 2)

    def test_pane_gone_or_turned_off(self):
        tmux = self.run_reset(SCREENS["limit and empty prompt"][0], panes=())
        self.assertEqual(tmux.ran("send-keys") + tmux.ran("capture-pane"), [])
        self.assertEqual(len(self.pushed), 1)

    def test_pane_now_running_a_shell(self):
        tmux = self.run_reset(SCREENS["limit and empty prompt"][0], command="zsh")
        self.assertEqual(tmux.ran("send-keys") + tmux.ran("capture-pane"), [])
        self.assertEqual(len(self.pushed), 1)

    def test_pane_id_reused_on_another_tty(self):
        tmux = self.run_reset(SCREENS["limit and empty prompt"][0], command="2.1.337", tty="/dev/ttys099")
        self.assertEqual(tmux.ran("send-keys") + tmux.ran("capture-pane"), [])

    def test_claude_by_its_version_name_on_the_same_tty(self):
        tmux = self.run_reset(SCREENS["limit and empty prompt"][0], command="2.1.337", tty="/dev/ttys004")
        self.assertEqual(len(tmux.ran("send-keys")), 4)

    def test_send_keys_failing_is_not_reported_as_done(self):
        tmux = self.run_reset(SCREENS["limit and empty prompt"][0], send_rc=1)
        self.assertEqual(len(tmux.ran("send-keys")), 2)  # tried once per session, stopped after the text
        self.assertEqual(self.pushed, ["Claude 额度恢复了：oura、stock_tracking 可以继续"])
        self.assertEqual([e["why"] for e in self.events() if e.get("event") == "auto_continue_failed"],
                         ["typing", "typing"])

    def test_off_by_default(self):
        tmux = self.run_reset(SCREENS["limit and empty prompt"][0], enabled=False)
        self.assertEqual(tmux.ran("capture-pane"), [])
        self.assertEqual(len(self.pushed), 1)


class Phone(Base):
    ASK = "这周有没有便血？\n1. 有\n2. 没有"

    def setUp(self):
        super().setUp()
        os.environ["WWI_NOTIFY"] = "all"
        store.save_config({"notify_backends": ["ntfy"], "ntfy_topic": "wwi-test"})
        self.urlopen = mock.patch.object(notify.urllib.request, "urlopen").start()
        self.clock = [1_000_000.0]
        mock.patch.object(notify.time, "time", side_effect=lambda: self.clock[0]).start()
        self.addCleanup(mock.patch.stopall)

    def sent(self):
        return [c.args[0] for c in self.urlopen.call_args_list]

    def turn(self, ask=ASK):
        codex_turn("aa", "/p/oura", ask)

    def test_minimal_says_only_who(self):
        self.turn()
        (req,) = self.sent()
        self.assertEqual(req.full_url, "https://ntfy.sh/wwi-test")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.data.decode(), "oura · codex 在等你")
        self.assertEqual(req.get_header("Title"), "wherewasi")
        self.assertEqual(req.get_header("Priority"), "high")
        self.assertEqual(req.get_header("Tags"), "warning,codex")
        self.assertIsNone(req.get_header("Authorization"))
        self.assertEqual(self.urlopen.call_args.kwargs["timeout"], 5)

    def test_full_sends_the_question(self):
        store.save_config({"ntfy_detail": "full", "ntfy_token": "tk_1", "ntfy_server": "https://push.example/"})
        self.turn()
        (req,) = self.sent()
        self.assertEqual(req.full_url, "https://push.example/wwi-test")
        body = req.data.decode()
        self.assertIn("便血", body)
        self.assertIn("1) 有", body)
        title = req.get_header("Title")
        self.assertTrue(title.startswith("=?UTF-8?B?"))
        self.assertEqual(base64.b64decode(title[10:-2]).decode(), "oura · codex 在等你")
        self.assertEqual(req.get_header("Authorization"), "Bearer tk_1")

    def test_only_changes_and_at_most_once_a_minute(self):
        self.turn()
        self.clock[0] += 10
        self.turn("那先改哪个文件？")  # changed, but 10 s after the last push
        self.assertEqual(len(self.sent()), 1)
        self.clock[0] += 120
        self.turn()  # back to the question that was pushed: nothing new
        self.assertEqual(len(self.sent()), 1)
        self.clock[0] += 120
        self.turn("那先改哪个文件？")
        self.assertEqual(len(self.sent()), 2)
        self.assertEqual(self.sent()[1].get_header("Priority"), "high")
        self.clock[0] += 120
        self.turn("done.")  # idle now: a status change
        self.assertEqual(self.sent()[2].get_header("Priority"), "default")
        codex_turn("bb", "/p/web", "要不要部署？")  # another session isn't held back by this one
        self.assertEqual(len(self.sent()), 4)

    def test_network_failure_is_logged_not_raised(self):
        import urllib.error

        self.urlopen.side_effect = urllib.error.URLError("offline")
        rc, out = run_claude_hook({"session_id": "s1", "cwd": "/p/oura", "hook_event_name": "Notification",
                                   "message": "Claude needs your permission to use Bash"})
        self.assertEqual((rc, out), (0, ""))
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("ntfy", (store.home() / "error.log").read_text())
        self.assertIsNotNone(notify.ntfy_post(store.load_config(), "t", "b"))

    def test_hook_sends_from_another_process(self):
        os.environ.pop("WWI_SYNC")
        with mock.patch.object(notify.subprocess, "Popen") as popen:
            rc, out = run_claude_hook({"session_id": "s1", "cwd": "/p/oura", "hook_event_name": "Notification",
                                       "message": "Claude needs your permission to use Bash"})
        self.assertEqual((rc, out), (0, ""))
        self.assertEqual(self.sent(), [])  # nothing waited on the network inside the hook
        self.assertEqual(popen.call_args.args[0][-2:], ["_push", "claude:s1"])
        self.assertEqual(cli.main(["_push", "claude:s1"]), 0)  # what that process does
        self.assertEqual(self.sent()[0].data.decode(), "oura · claude needs you")

    def test_desktop_still_works_alongside(self):
        store.save_config({"notify_backends": ["desktop", "ntfy"]})
        with mock.patch.object(notify, "send") as desktop:
            self.turn()
        self.assertTrue(desktop.called)
        self.assertEqual(len(self.sent()), 1)

    def test_setup_and_test(self):
        store.save_config({"ntfy_topic": "", "notify_backends": ["desktop"]})
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(cli.main(["phone", "setup"]), 0)
        cfg = store.load_config()
        self.assertRegex(cfg["ntfy_topic"], r"^wwi-[a-z0-9]{24}$")
        self.assertEqual(cfg["notify_backends"], ["desktop", "ntfy"])
        self.assertIn(f"https://ntfy.sh/{cfg['ntfy_topic']}", buf.getvalue())
        with redirect_stdout(io.StringIO()):
            cli.main(["phone", "setup"])
        self.assertEqual(store.load_config()["ntfy_topic"], cfg["ntfy_topic"])  # kept unless --new-topic
        self.assertEqual(store.load_config()["notify_backends"], ["desktop", "ntfy"])
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["phone", "test"]), 0)
        self.assertIn("Sent", out.getvalue())
        self.assertEqual(self.sent()[0].get_header("Title"), "wherewasi")

    def test_qr(self):
        from wherewasi import qr

        url = "https://ntfy.sh/wwi-" + "a" * 24
        modules = qr.encode(url)
        self.assertEqual(len(modules), 33)  # version 4
        self.assertTrue(all(modules[r][c] for r, c in ((0, 0), (0, 6), (6, 0), (6, 6), (0, 32))))  # finders
        self.assertEqual(len(qr.render(modules)), (33 + 4 + 1) // 2)
        self.assertIsNone(qr.encode("x" * 300))


try:
    import textual  # noqa: F401
    HAVE_TEXTUAL = True
except ImportError:
    HAVE_TEXTUAL = False


class StdlibOnly(unittest.TestCase):
    def test_hooks_and_cli_do_not_load_textual(self):
        import subprocess

        code = ("import sys; import wherewasi.hooks, wherewasi.cli, wherewasi.tui; "
                "print(sorted(m for m in sys.modules if m.split('.')[0] in ('textual', 'rich')))")
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), "[]")


def codex_turn(tid, cwd, ask, prompt="加睡眠目标"):
    cli.main(["hook", "codex", json.dumps({"type": "agent-turn-complete", "thread-id": tid, "cwd": cwd,
                                           "input-messages": [prompt], "last-assistant-message": ask})])


@unittest.skipUnless(HAVE_TEXTUAL, "textual is not installed")
class TextualPanel(Base):
    def setUp(self):
        super().setUp()
        codex_turn("aa", "/p/睡眠追踪", "要不要先做周报？\n1. 现在做\n2. 下周再说")
        codex_turn("bb", "/p/web", "done.")
        from wherewasi import app

        self.app_mod = app

    def run_app(self, body, size=(120, 30)):
        import asyncio

        async def go():
            a = self.app_mod.WatchApp(interval=60)
            async with a.run_test(size=size) as pilot:
                await pilot.pause(0.2)
                await body(a, a.inbox, pilot)

        asyncio.run(go())

    def test_select_with_keys_and_mouse(self):
        RowW = self.app_mod.SessionRow

        async def body(a, scr, pilot):
            self.assertEqual(scr.sel, "codex:aa")
            await pilot.press("down")
            await pilot.pause(0.1)
            self.assertEqual(scr.sel, "codex:bb")
            self.assertEqual([r.key for r in scr.query(RowW) if r.has_class("-selected")], ["codex:bb"])
            await pilot.press("up", "up")
            await pilot.pause(0.1)
            self.assertEqual(scr.sel, "codex:aa")
            card = str(scr.query_one("#card").border_title)
            self.assertIn("睡眠追踪", card)
            with mock.patch.object(focus, "focus", return_value=(True, "tmux %1")) as f, \
                    mock.patch.object(focus, "attach_argv", return_value=None):
                await pilot.click(RowW, offset=(5, 1))  # the first row is 睡眠追踪; click the second
                rows = list(scr.query(RowW))
                await pilot.click(rows[1])
                await pilot.pause(0.1)
                self.assertEqual(scr.sel, "codex:bb")
                self.assertFalse(f.called)
                await pilot.double_click(rows[1])
                await pilot.pause(0.3)
                self.assertTrue(f.called)
                self.assertEqual(f.call_args[0][0]["key"], "codex:bb")

        self.run_app(body)

    def test_refresh_keeps_the_selection(self):
        async def body(a, scr, pilot):
            await pilot.press("down")
            await pilot.pause(0.1)
            self.assertEqual(scr.sel, "codex:bb")
            codex_turn("cc", "/p/new", "先改哪个？")  # a new session goes in above it
            await scr.reload()
            await pilot.pause(0.1)
            self.assertEqual([s["key"] for _, s in scr.rows][0], "codex:cc")
            self.assertEqual(scr.sel, "codex:bb")
            store.update_session("codex:bb", {"status": "ended"})  # gone from the list: the first row
            await scr.reload()
            self.assertEqual(scr.sel, "codex:cc")

        self.run_app(body)

    def test_narrow_terminal_stacks_list_over_card(self):
        async def body(a, scr, pilot):
            lst, card = scr.query_one("#list"), scr.query_one("#card")
            self.assertTrue(scr.has_class("narrow"))
            self.assertGreater(card.region.y, lst.region.y)
            self.assertEqual(card.region.x, lst.region.x + 1)
            await pilot.resize_terminal(130, 30)
            await pilot.pause(0.2)
            self.assertFalse(scr.has_class("narrow"))
            self.assertGreater(card.region.x, lst.region.x + lst.region.width - 2)
            self.assertEqual(card.region.y, lst.region.y)

        self.run_app(body, size=(80, 30))

    def test_idea_box(self):
        from textual.widgets import Input

        async def body(a, scr, pilot):
            await pilot.press("i")
            await pilot.pause(0.1)
            box = a.screen.query_one(Input)
            await pilot.press(*"caffeine")
            box.insert_text_at_cursor(" 周总结")  # what an IME hands over once composed
            await pilot.press("enter")
            await pilot.pause(0.2)
            self.assertIs(a.screen, scr)
            ideas = store.load_ideas()
            self.assertEqual([(i["text"], i["project"], i["session"]) for i in ideas],
                             [("caffeine 周总结", "睡眠追踪", "codex:aa")])
            await pilot.press("i")
            await pilot.press(*"nope", "escape")
            await pilot.pause(0.1)
            self.assertIs(a.screen, scr)
            self.assertEqual(len(store.load_ideas()), 1)

        self.run_app(body)

    def test_full_card_and_all(self):
        async def body(a, scr, pilot):
            await pilot.press("space")
            self.assertTrue(scr.has_class("full"))
            await pilot.press("escape")
            self.assertFalse(scr.has_class("full"))
            store.update_session("codex:bb", {"status": "ended"})
            await scr.reload()
            self.assertEqual(len(scr.rows), 1)
            await pilot.press("a")
            await pilot.pause(0.2)
            self.assertEqual(len(scr.rows), 2)

        self.run_app(body)


if __name__ == "__main__":
    unittest.main()
