import base64
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from wherewasi import cli, focus, gitinfo, hooks, install, notify, store, summarize, text, tui  # noqa: E402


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
        expected = (gitinfo.identify(cwd) or {}).get("project") or os.path.basename(cwd)  # a worktree: its repo
        self.assertEqual(ideas[0]["project"], expected)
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
                out = pane if args[-1] == "#{pane_id}" else self.panes[pane]
            else:
                out = self.current
        elif args[0] == "has-session":
            rc = 0 if self.current else 1
        elif args[0] == "list-clients":
            out = ""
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

    def test_new_with_a_worktree(self):
        repo = make_repo(Path(self.tmp.name) / "oura")
        tmux = FakeTmux({})
        self.use(tmux, {"SHELL": "/bin/zsh"})
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["new", str(repo), "--worktree", "fix-login"]), 0)
        (new,) = tmux.ran("new-session")
        self.assertEqual(new[8], str(repo))  # Claude Code makes the worktree itself
        self.assertEqual(new[9], "/bin/zsh -lc 'claude -w fix-login; exec /bin/zsh -l'")
        tmux.current = "agents"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["new", str(repo), "codex", "--worktree", "sleep-goal"]), 0)
        (win,) = tmux.ran("new-window")
        path = os.path.realpath(repo / ".worktrees" / "sleep-goal")
        self.assertEqual(os.path.realpath(win[win.index("-c") + 1]), path)
        self.assertIn("codex;", win[-1])
        git = gitinfo.identify(path)
        self.assertEqual((git["project"], git["branch"], git["worktree"]), ("oura", "sleep-goal", "sleep-goal"))
        self.assertEqual(git_out(repo, "status", "--porcelain"), "")  # .worktrees/ is kept out of git status
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["new", str(repo), "codex", "--worktree", "sleep-goal"]), 1)  # exists
        self.assertIn("git worktree add failed", out.getvalue())
        plain = Path(self.tmp.name) / "notes"
        plain.mkdir()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["new", str(plain), "codex", "--worktree", "x"]), 1)
            self.assertEqual(cli.main(["new", str(repo), "--worktree=-rf"]), 1)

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


GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git_out(cwd, *args):
    import subprocess
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True,
                          env=dict(os.environ, **GIT_ENV)).stdout.strip()


def make_repo(path, files=("app.py", "README.md")):
    path.mkdir(parents=True)
    git_out(path, "init", "-q", "-b", "main")
    for f in files:
        (path / f).write_text("v1\n")
    git_out(path, "add", ".")
    git_out(path, "commit", "-q", "-m", "init")
    return path


class Worktrees(Base):
    def setUp(self):
        super().setUp()
        root = Path(os.path.realpath(self.tmp.name))
        self.repo = make_repo(root / "oura")
        self.wt = root / "oura-login"
        git_out(self.repo, "worktree", "add", "-q", str(self.wt), "-b", "fix-login")
        self.plain = root / "notes"
        self.plain.mkdir()
        gitinfo.identify_cached.cache_clear()

    def prompt(self, sid, cwd, text="改登录页"):
        run_claude_hook({"session_id": sid, "cwd": str(cwd), "hook_event_name": "UserPromptSubmit", "prompt": text})

    def test_main_checkout_and_worktree_are_one_project(self):
        self.prompt("m", self.repo)
        self.prompt("w", self.wt / "")
        main, wt = store.get_session("claude:m"), store.get_session("claude:w")
        self.assertEqual((main["project"], main["git"]["branch"], main["git"]["worktree"]), ("oura", "main", ""))
        self.assertEqual((wt["project"], wt["git"]["branch"], wt["git"]["worktree"]), ("oura", "fix-login", "oura-login"))
        self.assertEqual(cli.title(main), "oura · main")
        self.assertEqual(cli.title(wt), "oura · oura-login")
        out = ls_output()
        self.assertIn("oura · main", out)
        self.assertIn("oura · oura-login", out)

    def test_a_subfolder_and_a_detached_head(self):
        (self.wt / "src").mkdir()
        git_out(self.wt, "checkout", "-q", "--detach")
        git = gitinfo.identify(str(self.wt / "src"))
        self.assertEqual((git["project"], git["branch"], git["worktree"]), ("oura", "", "oura-login"))
        self.assertEqual(gitinfo.label(git), "oura-login")

    def test_not_a_git_repository(self):
        self.prompt("n", self.plain)
        sess = store.get_session("claude:n")
        self.assertEqual(sess["project"], "notes")
        self.assertEqual(sess["git"], {})
        self.assertEqual(cli.title(sess), "notes")
        self.assertIsNone(gitinfo.identify(str(self.plain / "gone")))

    def test_sessions_recorded_before_this_are_shown_the_same_way(self):
        store.update_session("claude:old", {"agent": "claude", "cwd": str(self.wt), "project": "oura-login",
                                            "status": "idle", "status_since": time.time()})
        self.assertIn("oura · oura-login", ls_output())
        with redirect_stdout(io.StringIO()) as out:
            cli.main(["show", "1"])
        self.assertIn("oura · oura-login", out.getvalue())

    def test_ideas_from_a_worktree_go_to_the_repo(self):
        self.prompt("w", self.wt)
        with mock.patch.object(os, "getcwd", return_value=str(self.wt)), redirect_stdout(io.StringIO()):
            cli.main(["idea", "登录页加记住我"])
        self.prompt("i", self.wt, "++ 登录失败要有提示")
        self.assertEqual([i["project"] for i in store.load_ideas()], ["oura", "oura"])
        store.update_session("claude:w", {"cwd": str(self.plain / "elsewhere")})  # no session to go by
        with mock.patch.object(os, "getcwd", return_value=str(self.wt)), redirect_stdout(io.StringIO()):
            cli.main(["idea", "第三个"])
        self.assertEqual(store.load_ideas()[-1]["project"], "oura")

    def warnings(self):
        return {s["key"]: s["warnings"] for _, s in cli.inbox()}

    def test_two_agents_in_one_folder(self):
        self.prompt("a", self.repo)
        self.prompt("b", self.repo, "写测试")
        run_claude_hook({"session_id": "b", "cwd": str(self.repo), "hook_event_name": "Stop"})  # your turn
        w = self.warnings()
        self.assertEqual([x["kind"] for x in w["claude:a"]], ["same_dir"])
        self.assertEqual(w["claude:b"][0]["text"], "同一目录有两个 agent")
        self.assertIn("⚠ 同一目录有两个 agent", ls_output())
        store.update_session("claude:b", {"status": "ended"})
        self.assertEqual(self.warnings()["claude:a"], [])

    def test_root_and_home_are_not_projects(self):
        for d in ("/", os.path.expanduser("~")):
            for sid in ("a", "b"):
                run_claude_hook({"session_id": sid + d, "cwd": d, "hook_event_name": "Stop"})
        self.assertEqual(sum(map(len, self.warnings().values())), 0)

    def test_only_running_or_your_turn_count(self):
        self.prompt("a", self.repo)
        run_claude_hook({"session_id": "b", "cwd": str(self.repo), "hook_event_name": "Notification",
                         "message": "Claude needs your permission to use Bash"})
        self.assertEqual(store.get_session("claude:b")["status"], "needs_you")
        self.assertEqual(self.warnings()["claude:a"], [])

    def test_two_worktrees_editing_the_same_files(self):
        self.prompt("a", self.repo)
        self.prompt("b", self.wt)
        (self.repo / "app.py").write_text("main change\n")
        (self.repo / "README.md").write_text("main change\n")
        (self.wt / "app.py").write_text("login change\n")
        w = self.warnings()
        self.assertEqual([(x["kind"], x["files"]) for x in w["claude:a"]], [("overlap", ["app.py"])])
        self.assertEqual(w["claude:b"][0]["text"], "和 oura · main 改了同一批文件")
        with redirect_stdout(io.StringIO()) as out:
            cli.main(["show", "oura · oura-login"])
        self.assertIn("app.py", out.getvalue())
        self.assertIn("和 oura · main 改了同一批文件", out.getvalue())

    def test_different_files_are_fine(self):
        self.prompt("a", self.repo)
        self.prompt("b", self.wt)
        (self.repo / "README.md").write_text("main change\n")
        (self.wt / "app.py").write_text("login change\n")
        self.assertEqual(self.warnings(), {"claude:a": [], "claude:b": []})

    def test_changed_files_are_read_at_most_every_30_seconds(self):
        self.prompt("a", self.repo)
        self.prompt("b", self.wt)
        real = gitinfo._git
        diffs = []

        def counting(cwd, *args, **kw):
            if args[:1] == ("diff",):
                diffs.append(cwd)
            return real(cwd, *args, **kw)
        with mock.patch.object(gitinfo, "_git", side_effect=counting):
            gitinfo.dirty_files(str(self.repo), now=1000)
            self.assertEqual(len(diffs), 1)
            (self.repo / "app.py").write_text("changed later\n")
            self.assertEqual(gitinfo.dirty_files(str(self.repo), now=1029), [])  # cached
            self.assertEqual(gitinfo.dirty_files(str(self.repo), now=1031), ["app.py"])
            self.assertEqual(len(diffs), 2)
            ls_output()
            ls_output()
            self.assertEqual(len(diffs), 4)  # both checkouts once, then the cache

    def test_hooks_never_run_git_diff(self):
        real = gitinfo._git
        with mock.patch.object(gitinfo, "_git", side_effect=lambda cwd, *a, **kw: (
                self.fail("git diff in a hook") if a[:1] == ("diff",) else real(cwd, *a, **kw))):
            self.prompt("a", self.repo)
            self.prompt("b", self.wt)
            run_claude_hook({"session_id": "a", "cwd": str(self.repo), "hook_event_name": "Stop"})

    def test_an_agent_in_home_does_not_take_the_ideas(self):
        run_claude_hook({"session_id": "h", "cwd": os.path.expanduser("~"), "hook_event_name": "Stop"})
        with mock.patch.object(os, "getcwd", return_value=str(self.wt)), redirect_stdout(io.StringIO()):
            cli.main(["idea", "登录页加记住我"])
        self.assertEqual(store.load_ideas()[-1]["project"], "oura")

    def test_leaving_the_repo_drops_its_name(self):
        self.prompt("a", self.wt)
        self.prompt("a", self.plain)
        sess = cli.with_identity(store.get_session("claude:a"))
        self.assertEqual(cli.title(sess), "notes")

    def test_git_failing_keeps_the_same_folder_warning(self):
        self.prompt("a", self.repo)
        self.prompt("b", self.repo, "写测试")
        self.prompt("c", self.wt)
        with mock.patch.object(gitinfo, "_git", return_value=None):
            w = self.warnings()
        self.assertEqual([x["kind"] for x in w["claude:a"]], ["same_dir"])
        self.assertEqual(w["claude:c"], [])
        with mock.patch.object(gitinfo, "_read_cache", side_effect=PermissionError):
            self.assertEqual([x["kind"] for x in self.warnings()["claude:b"]], ["same_dir"])

    def test_a_git_failure_is_not_cached_as_no_changes(self):
        (self.repo / "app.py").write_text("changed\n")
        self.assertEqual(gitinfo.dirty_files(str(self.repo), now=1000), ["app.py"])
        with mock.patch.object(gitinfo, "_git", return_value=None):
            self.assertEqual(gitinfo.dirty_files(str(self.repo), now=1100), ["app.py"])  # the last answer
            with self.assertRaises(OSError):
                gitinfo.dirty_files(str(self.wt), now=1100)
        self.assertEqual(gitinfo.dirty_files(str(self.wt), now=1101), [])  # asked again, not cached

    def test_two_processes_at_once_run_git_once(self):
        import threading
        calls = []
        real = gitinfo._git
        gate = threading.Event()

        def slow(cwd, *args, **kw):
            calls.append(args[0])
            gate.wait(0.3)
            return real(cwd, *args, **kw)
        with mock.patch.object(gitinfo, "_git", side_effect=slow):
            # flock is per open file, so two threads behave like two processes
            ts = [threading.Thread(target=gitinfo.dirty_files, args=(str(self.repo), 1000)) for _ in range(2)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(calls, ["diff"])

    def test_a_repo_in_home_still_warns(self):
        home = Path(os.path.realpath(self.tmp.name)) / "home"
        make_repo(home)
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.prompt("a", home)
            self.prompt("b", home, "写测试")
            self.assertEqual([x["kind"] for x in self.warnings()["claude:a"]], ["same_dir"])


if __name__ == "__main__":
    unittest.main()
