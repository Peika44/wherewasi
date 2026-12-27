import base64
import io
import json
import os
import shlex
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

from wherewasi import cli, focus, hooks, i18n, install, notify, store, summarize, text, tui  # noqa: E402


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
            "WWI_LANG": "en",
        })
        self.env.start()
        os.environ.pop("WWI_INTERNAL", None)
        # Codex threads without a rollout are ignored (background model calls): give each thread a terminal one.
        self.auto_rollout = mock.patch.object(hooks, "find_codex_rollout",
                                              side_effect=lambda tid: hooks_find(tid) or codex_rollout(tid))
        self.auto_rollout.start()
        self.addCleanup(mock.patch.stopall)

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
        self.assertEqual(sess["status"], "needs_you")  # source request is still unresolved


MARK_HOOK = "from wherewasi.cli"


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

    def test_hooks_never_run_the_projects_own_files(self):
        project = Path(self.tmp.name) / "project"
        (project / "wherewasi").mkdir(parents=True)
        for name in ("json.py", "typing.py", "site.py", "wherewasi/__init__.py"):
            (project / name).write_text("open('ran', 'w')")
        payload = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "safe", "cwd": str(project), "prompt": "hi"})
        for path in (None, ":/x", "/x:", "."):  # an empty entry is the current folder, read before any code runs
            env = {**os.environ, "WWI_INTERNAL": ""}
            env.pop("PYTHONPATH", None)
            if path:
                env["PYTHONPATH"] = path
            done = subprocess.run(shlex.join(install.hook_command("claude")), shell=True, input=payload, text=True,
                                  capture_output=True, cwd=project, env=env, timeout=30)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertEqual(store.get_session("claude:safe")["last_user"], "hi")
        self.assertFalse((project / "ran").exists())

    def test_older_hooks_are_upgraded_in_place(self):
        old, mine = "/py -m wherewasi hook claude", {"type": "command", "command": "echo wherewasi"}
        table = {"Stop": [{"hooks": [{"type": "command", "command": old}, mine]}]}
        p = install.claude_settings_path()
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps({"hooks": table}))
        self.assertIn("made 1 older", install.install_claude())
        new = shlex.join(install.hook_command("claude"))
        self.assertEqual(json.loads(p.read_text())["hooks"]["Stop"], [{"hooks": [{"type": "command", "command": new}, mine]}])
        self.assertTrue(install.install_claude().startswith("="))

        c = install.codex_config_path()
        c.parent.mkdir(parents=True)
        nested = json.dumps(["/py", "-m", "wherewasi", "hook", "codex", "--chain", "/a b", "x"]).replace("/", "\\/")
        c.write_text("notify = " + json.dumps(["/tool", "turn-ended", "--previous-notify", nested]) + "\n\n[tui]\nx = 1\n")
        c.with_name("hooks.json").write_text(json.dumps({"hooks": table}))
        self.assertIn("/hooks", install.install_codex())
        line, rest = c.read_text().split("\n", 1)
        argv = json.loads(line[len("notify = "):])
        self.assertEqual(argv[:3], ["/tool", "turn-ended", "--previous-notify"])
        self.assertEqual(json.loads(argv[3]), install.hook_command("codex") + ["--chain", "/a b", "x"])
        self.assertEqual(rest, "\n[tui]\nx = 1\n")
        self.assertEqual(json.loads(c.with_name("hooks.json").read_text())["hooks"]["Stop"][0]["hooks"][0]["command"], new)
        self.assertTrue(install.install_codex().startswith("="))
        self.assertNotIn("\n", install.install_codex())
        install.uninstall_codex()  # only ours goes, from both files
        line = c.read_text().split("\n", 1)[0]
        self.assertEqual(json.loads(line[len("notify = "):]), ["/tool", "turn-ended", "--previous-notify", '["/a b", "x"]'])
        self.assertNotIn(MARK_HOOK, c.with_name("hooks.json").read_text())

    def test_uninstall_keeps_hooks_that_only_mention_wherewasi(self):
        mine = {"type": "command", "command": "afplay /Users/me/wherewasi/hook ding.aiff"}
        claude, codex = install.claude_settings_path(), install.codex_config_path()
        for p in (claude, codex):
            p.parent.mkdir(parents=True)
        codex.write_text('notify = ["/me/wherewasi/n.sh"]  # mine\n')
        ours = [{"type": "command", "command": c} for c in ("/py -m wherewasi hook claude",
                "X=1 /py -m wherewasi hook claude || true", shlex.join(install.hook_command("claude")))]
        for p in (claude, codex.with_name("hooks.json")):
            p.write_text(json.dumps({"hooks": {"Stop": [{"hooks": ours}, {"hooks": [mine]}]}}))
        install.uninstall_claude()
        said = install.uninstall_codex()
        for p in (claude, codex.with_name("hooks.json")):
            self.assertEqual(json.loads(p.read_text())["hooks"], {"Stop": [{"hooks": [mine]}]})
        self.assertIn("still approved", said)  # the hook moved up, so Codex asks again
        self.assertIn("nothing to remove", said)
        self.assertEqual(codex.read_text(), 'notify = ["/me/wherewasi/n.sh"]  # mine\n')
        install.install_claude()  # and it does not count as installed
        self.assertEqual(len(json.loads(claude.read_text())["hooks"]["Stop"]), 2)

    def test_nested_notify_without_a_chain_leaves_the_other_tool(self):
        c = install.codex_config_path()
        c.parent.mkdir(parents=True)
        nested = json.dumps(["/py", "-m", "wherewasi", "hook", "codex"])
        c.write_text("notify = " + json.dumps(["/tool", "turn-ended", "--previous-notify", nested]) + "\n")
        install.uninstall_codex()
        self.assertEqual(c.read_text(), 'notify = ["/tool", "turn-ended"]\n')

    def test_old_hooks_that_cannot_be_upgraded_are_reported(self):
        c = install.codex_config_path()
        c.parent.mkdir(parents=True)
        for notify in ("notify = ['/py', '-m', 'wherewasi', 'hook', 'codex']", 'notify = ["/other"]', "model = 1"):
            c.write_text(notify + "\n")
            hooks_file = c.with_name("hooks.json")
            hooks_file.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
                {"type": "command", "command": "/py -m wherewasi hook claude"},
                {"type": "command", "command": "X=1 /py -m wherewasi hook claude || true"}]}]}}))
            said = install.install_codex()
            self.assertEqual(said.startswith("! Codex: can't read"), "'" in notify)
            self.assertIn("updated 1 hooks", said)
            self.assertIn("1 edited hooks still use", said)
        p = install.claude_settings_path()
        p.parent.mkdir(parents=True)
        p.write_text(hooks_file.read_text())
        self.assertIn("1 edited hooks still use", install.install_claude())
        self.assertIn("1 edited hooks still use", install.install_claude())

    def test_desktop_entry_quotes_the_command(self):
        self.assertEqual([install._desktop_quote(a) for a in ("/usr/bin/py", "a; 'b'", "100%")], ["/usr/bin/py", "\"a; 'b'\"", "100%%"])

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
        self.assertIn("需处理", lines[2])
        self.assertIn("oura", lines[3])
        self.assertIn("进行中", out.getvalue())
        with redirect_stdout(io.StringIO()) as out:
            cli.main(["show", "1"])
        self.assertIn("需要你做", out.getvalue())

    def test_note_uses_cwd(self):
        cwd = os.getcwd()
        cli.main(["hook", "codex", json.dumps({"type": "agent-turn-complete", "thread-id": "n1", "cwd": cwd,
                                               "input-messages": ["x"], "last-assistant-message": "done"})])
        with redirect_stdout(io.StringIO()):
            cli.main(["note", "回来先跑测试"])
        self.assertEqual(store.get_session("codex:n1")["note"], "回来先跑测试")

    def test_one_name_per_status_in_the_ui_language(self):
        self.assertEqual(i18n.status("needs_you"), "NEEDS YOU")
        with mock.patch.dict(os.environ, {"WWI_LANG": "auto", "LC_ALL": "", "LC_MESSAGES": "", "LANG": "zh_CN.UTF-8"}):
            self.assertEqual(i18n.status("needs_you"), "在等你")
            self.assertEqual(i18n.phrase("idle"), "轮到你")
            store.save_config({"lang": 123})
            self.assertEqual(i18n.status("idle"), "轮到你")  # a value that isn't a string: auto
            store.save_config({"lang": "en"})
            os.environ.pop("WWI_LANG")
            self.assertEqual(i18n.status("working"), "RUNNING")  # the config file wins over the locale
        for lang in ("en", "zh"):
            self.assertEqual(set(i18n.UI[lang]), set(i18n.UI["en"]))
            self.assertEqual(set(i18n.STATUS[lang]), {"needs_you", "idle", "working", "ended"})

    def test_wrap(self):
        self.assertEqual(text.wrap("The quick brown fox jumps", 10), ["The quick", "brown fox", "jumps"])
        self.assertEqual(text.wrap("推到 main（782f0f6、ae9c03c）", 14), ["推到 main（", "782f0f6、", "ae9c03c）"])
        self.assertEqual(text.wrap("abc def。ghi", 7), ["abc", "def。", "ghi"])  # 。 never starts a line
        self.assertEqual(text.wrap("one two three four", 8, max_lines=2), ["one two", "three…"])
        self.assertEqual(text.wrap("", 10), [])

    def test_show_wraps_under_the_label(self):
        cwd = "/p/" + "very-long-folder-name/" * 4 + "oura"
        store.add_idea("周报里加一个咖啡因截止时间的提醒，按每天最后一杯的时间画在睡眠曲线旁边", "oura", cwd=cwd,
                       context="睡眠和静息心率的周报" * 4)  # a card shows ideas filed from its own folder
        cli.main(["hook", "codex", json.dumps({"type": "agent-turn-complete", "thread-id": "w1" * 18, "cwd": cwd,
                                               "input-messages": ["加睡眠目标、每周总结和肠胃记录" * 6],
                                               "last-assistant-message": "done"})])
        with mock.patch.object(cli.shutil, "get_terminal_size", return_value=os.terminal_size((50, 20))), \
                redirect_stdout(io.StringIO()) as out:
            cli.main(["show", "1"])
        lines = out.getvalue().splitlines()
        goal = [l for l in lines[1:] if l.strip()][:3]
        self.assertTrue(goal[0].startswith("最近任务"))
        self.assertTrue(goal[1].startswith(" " * 10) and goal[1].strip())  # wrapped under the label
        self.assertIn("咖啡因", out.getvalue())  # the idea is there,
        self.assertIn("wwi go 1", lines[-1])  # and the footer,
        too_wide = [l for l in lines if text.display_width(l) > 50]  # and every line fits, title and path too
        self.assertEqual(too_wide, [])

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


class CodexClients(Base):
    """Terminal Codex notifies; the ChatGPT app's threads are only listed; its background model calls are ignored."""

    def setUp(self):
        super().setUp()
        self.auto_rollout.stop()  # these tests decide which rollout exists

    def turn(self, tid, chain_to=None):
        payload = json.dumps({"type": "agent-turn-complete", "thread-id": tid, "cwd": "/p/oura",
                              "input-messages": ["hi"], "last-assistant-message": "Done. Want the weekly view too?"})
        argv = ["hook", "codex"] + (["--chain", "/bin/notify-old"] if chain_to else []) + [payload]
        with mock.patch.object(hooks.subprocess, "Popen") as popen, \
                mock.patch.object(notify, "for_session") as told:
            cli.main(argv)
        chained = [c for c in popen.call_args_list if c[0][0][0] == "/bin/notify-old"]
        return told.called, bool(chained)

    def test_no_rollout_is_ignored_but_chained(self):
        told, chained = self.turn("bg1", chain_to=True)
        self.assertIsNone(store.get_session("codex:bg1"))
        self.assertFalse(told)
        self.assertTrue(chained)

    def test_desktop_app_is_listed_without_a_notification(self):
        codex_rollout("d1", originator="Codex Desktop")
        told, chained = self.turn("d1", chain_to=True)
        self.assertEqual(store.get_session("codex:d1")["app"], "chatgpt")
        self.assertFalse(told)
        self.assertTrue(chained)

    def test_a_hooked_desktop_turn_is_not_recorded_twice(self):
        store.update_session("codex:d2", {"agent": "codex", "app": "chatgpt", "hooked": True, "status": "idle", "turn": 4,
                                          "last_user": "hi"})
        codex_rollout("d2", originator="Codex Desktop")
        self.turn("d2")
        self.assertEqual(store.get_session("codex:d2")["turn"], 4)

    def test_terminal_codex_still_counts(self):
        path = codex_rollout("t1", originator="codex-tui")
        told, _ = self.turn("t1")
        self.assertTrue(told)
        self.assertEqual(store.get_session("codex:t1")["rollout_path"], path)

    def test_a_moved_rollout_is_looked_up_again(self):
        store.update_session("codex:m1", {"agent": "codex", "project": "oura", "status": "idle",
                                          "rollout_path": "/gone/rollout-m1.jsonl"})
        told, _ = self.turn("m1")  # no rollout anywhere now: ignored, not trusted from the cache
        self.assertFalse(told)
        self.assertIsNone(store.get_session("codex:m1"))
        store.update_session("codex:m2", {"agent": "codex", "project": "oura", "status": "idle",
                                          "rollout_path": "/gone/rollout-m2.jsonl"})
        path = codex_rollout("m2")
        self.assertTrue(self.turn("m2")[0])
        self.assertEqual(store.get_session("codex:m2")["rollout_path"], path)

    def test_other_clients_count(self):
        codex_rollout("e1", originator="codex_exec")
        self.assertTrue(self.turn("e1")[0])

    def test_originator_only_from_session_meta(self):
        line = json.dumps({"type": "event_msg", "payload": {"originator": "Codex Desktop"}})
        codex_rollout("s1", first_line=line)
        self.assertTrue(self.turn("s1")[0])

    def test_unreadable_rollout_is_not_ignored(self):
        codex_rollout("u1", first_line="{not json")
        told, _ = self.turn("u1")
        self.assertTrue(told)
        self.assertIsNotNone(store.get_session("codex:u1"))


class Headline(Base):
    def test_chinese_conversation(self):
        sess = {"key": "codex:a", "agent": "codex", "project": "stock_tracking", "status": "needs_you",
                "card": {"decide": "要不要顺便把上个月的数据补上？"}}
        self.assertEqual(notify.headline(sess), ("Codex 在等你", "stock_tracking"))
        sess.update(status="idle", card={"done": "已把上个月的数据补上。"})  # no request left: your turn
        self.assertEqual(notify.headline(sess)[0], "Codex 轮到你")

    def test_english_conversation(self):
        sess = {"key": "claude:a", "agent": "claude", "project": "oura", "status": "idle",
                "card": {"done": "Added the weekly view."}}
        self.assertEqual(notify.headline(sess), ("Claude · your turn", "oura"))
        with mock.patch.dict(os.environ, {"WWI_LANG": "zh"}):
            self.assertEqual(notify.headline(sess)[0], "Claude 轮到你")

    def test_subtitle_tells_sessions_of_a_project_apart(self):
        store.update_session("codex:b", {"key": "codex:b", "agent": "codex", "project": "app", "status": "idle",
                                         "branch": "main"})
        sess = {"key": "codex:a", "agent": "codex", "project": "app", "status": "needs_you", "branch": "feat-x"}
        self.assertEqual(notify.headline(sess)[1], "app feat-x")
        store.update_session("codex:b", {"status": "ended"})
        self.assertEqual(notify.headline(sess)[1], "app")

    def test_a_long_project_name_keeps_its_tag(self):
        long = "p" * 85
        store.update_session("codex:b", {"key": "codex:b", "agent": "codex", "project": long, "status": "idle",
                                         "branch": "main"})
        sess = {"key": "codex:a", "agent": "codex", "project": long, "status": "needs_you", "branch": "feat-x"}
        sub = notify.headline(sess)[1]
        self.assertTrue(sub.endswith(" feat-x"), sub)
        self.assertLessEqual(text.display_width(sub), notify.SUBTITLE_MAX)
        with mock.patch.object(notify.sys, "platform", "darwin"), \
                mock.patch.object(notify, "_terminal_notifier", return_value="/usr/local/bin/terminal-notifier"), \
                mock.patch.object(notify.subprocess, "Popen") as popen:
            notify.send("Codex 在等你", "body", "codex:a", sub)
        cmd = popen.call_args[0][0]
        self.assertTrue(cmd[cmd.index("-subtitle") + 1].endswith(" feat-x"))

    def test_notify_send_ends_options(self):
        with mock.patch.object(notify.sys, "platform", "linux"), \
                mock.patch.object(notify.shutil, "which", return_value="/usr/bin/notify-send"), \
                mock.patch.object(notify.subprocess, "Popen") as popen:
            notify.send("Codex · your turn", "--help", "", "app")
        self.assertEqual(popen.call_args[0][0], ["notify-send", "--", "Codex · your turn · app", "--help"])

    def test_a_session_whose_terminal_closed_does_not_count(self):
        """Same rows as `wwi ls`: an old Claude on another branch, its terminal closed, must not turn the tags
        of two live sessions on main into branch names (both would read "app main")."""
        now = time.time()
        rows = {"claude:old": ("feature", "/dev/ttys001", "old task", now - 300),
                "claude:a": ("main", "/dev/ttys002", "alpha task", now - 60),
                "claude:b": ("main", "/dev/ttys003", "beta task", now)}
        for key, (branch, tty, goal, t) in rows.items():
            store.update_session(key, {"key": key, "agent": "claude", "project": "app", "status": "idle",
                                       "branch": branch, "goal": goal, "term": {"tty": tty},
                                       "status_since": t})
        with mock.patch.object(cli, "claude_ttys", return_value={"/dev/ttys002", "/dev/ttys003"}):
            ls = cli.project_labels(cli.inbox())
            self.assertNotIn("claude:old", ls)
            for key in ("claude:a", "claude:b"):
                self.assertEqual(notify.headline(store.get_session(key))[1], ls[key])
        self.assertEqual({ls["claude:a"], ls["claude:b"]}, {"app alpha task", "app beta task"})

    def test_desktop_notification_uses_it(self):
        sess = {"key": "codex:a", "agent": "codex", "project": "oura", "status": "needs_you",
                "waiting_kind": "permission_prompt", "waiting_reason": "-x 有没有便血？", "goal": "加肠胃记录"}
        with mock.patch.dict(os.environ, {"WWI_NOTIFY": "all"}), \
                mock.patch.object(notify, "send") as send:
            notify.for_session(sess)
        send.assert_called_once_with("Codex 在等你", "-x 有没有便血？", "codex:a", "oura")

    def test_terminal_notifier_and_osascript_get_a_subtitle(self):
        with mock.patch.object(notify.sys, "platform", "darwin"), \
                mock.patch.object(notify, "_terminal_notifier", return_value="/usr/local/bin/terminal-notifier"), \
                mock.patch.object(notify.subprocess, "Popen") as popen:
            notify.send("Codex 在等你", "body", "codex:a", "-weird [project]")
        cmd = popen.call_args[0][0]
        self.assertEqual(cmd[cmd.index("-subtitle") + 1], "\u200b-weird [project]")
        with mock.patch.object(notify.sys, "platform", "darwin"), \
                mock.patch.object(notify, "_terminal_notifier", return_value=None), \
                mock.patch.object(notify.subprocess, "Popen") as popen:
            notify.send("Codex 在等你", "body", "codex:a", 'say "hi"')
        self.assertIn('subtitle "say \\"hi\\""', popen.call_args[0][0][2])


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
        self.assertTrue(any("需要你做" in line for line in tui.card_lines(sess)))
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
        self.assertIn("会话结束", ls_output("-a"))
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

    def test_a_session_whose_terminal_has_no_claude_or_a_newer_one_is_ended(self):
        self.prompt("gone", "/p/oura", {"tty": "/dev/ttys001"})
        self.prompt("old", "/p/web", {"tty": "/dev/ttys002"})
        self.prompt("new", "/p/web", {"tty": "/dev/ttys002"})
        self.prompt("no_tty", "/p/api", {})
        self.assertEqual(len(cli.inbox()), 4)  # no pid files yet: nothing is hidden on a guess
        sessions = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "sessions"
        sessions.mkdir(parents=True)
        (sessions / "4242.json").write_text(json.dumps({"pid": 4242, "sessionId": "stale-id"}))  # ids are ignored
        ttys = {4242: "/dev/ttys002", 1: "/dev/ttys001"}
        with mock.patch.object(focus, "process_ttys", return_value=ttys):
            self.assertEqual(sorted(s["key"] for _, s in cli.inbox()), ["claude:new", "claude:no_tty"])
            self.assertIn(cli.status_label("ended"), ls_output("-a"))
        with mock.patch.object(focus, "process_ttys", return_value={}):  # ps failed: can't tell
            self.assertEqual(len(cli.inbox()), 4)
        # One file that doesn't look as expected (a new format, a stray file) and nothing is hidden: it could be
        # the live process of a session that would otherwise vanish.
        for name, body in (("5.json", {"processId": 5}), ("6.json", {"pid": 7}), ("7.json", {"pid": 0}),
                           ("8.json", {"pid": True}), ("9.json", {"pid": 2 ** 40}), ("10.json", {"pid": "10"}),
                           ("11.json", []), ("12.json", None), ("13.json", "not json")):
            bad = sessions / name
            bad.write_text(body if isinstance(body, str) else json.dumps(body))
            with mock.patch.object(focus, "process_ttys", return_value=ttys):
                self.assertEqual(len(cli.inbox()), 4, name)
            bad.unlink()
        (sessions / "14.json").symlink_to(sessions / "4242.json")  # a link, even to a good file
        os.mkfifo(sessions / "15.json")  # reading it would block
        for name in ("14.json", "15.json"):
            others = [n for n in ("14.json", "15.json") if n != name]
            moved = [(sessions / n).rename(sessions / (n + ".off")) for n in others if (sessions / n).exists()]
            with mock.patch.object(focus, "process_ttys", return_value=ttys):
                self.assertEqual(len(cli.inbox()), 4, name)
            for n in others:
                if (sessions / (n + ".off")).exists():
                    (sessions / (n + ".off")).rename(sessions / n)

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
        self.assertEqual(lines[1].strip(), "需要你处理")
        self.assertIn("加睡眠目标", lines[2])
        self.assertIn("需处理", lines[3])
        self.assertIn("睡眠追踪", lines[4])
        self.assertTrue(any("可查看" in line for line in lines))
        self.assertTrue(any("需要你做" in line for line in lines))
        self.assertIn("返回会话", lines[23])

    def test_status_colour_is_separate_from_task_title(self):
        panel, scr = self.draw(24, 90)
        self.assertEqual(scr.attrs(2, 0, 30), {panel.sel_attr})
        self.assertEqual(scr.attrs(3, 0, 30), {panel.status["needs_you"]})

    def test_short_terminal_keeps_selected_task_and_jump_hint(self):
        panel, scr = self.draw(7, 60)
        self.assertIn("加睡眠目标", scr.line(2))
        self.assertIn("睡眠追踪", scr.line(4))
        self.assertIn("返回会话", scr.line(6))
        panel.key("j")
        panel.draw()
        self.assertTrue(any("web" in scr.line(y) for y in range(6)))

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
        os.environ["WWI_LANG"] = "zh"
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
        os.environ["WWI_LANG"] = "zh"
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


hooks_find = hooks.find_codex_rollout


def codex_rollout(tid, originator="codex-tui", first_line=None):
    """A rollout file for a Codex thread, as Codex writes it: session_meta first."""
    folder = Path(os.environ["CODEX_HOME"]) / "sessions" / "2026" / "12" / "06"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"rollout-2026-12-06T10-00-00-{tid}.jsonl"
    meta = {"type": "session_meta", "payload": {"id": tid, "originator": originator, "cwd": "/p"}}
    path.write_text((first_line if first_line is not None else json.dumps(meta)) + "\n")
    return str(path)


def codex_turn(tid, cwd, ask, prompt="加睡眠目标"):
    cli.main(["hook", "codex", json.dumps({"type": "agent-turn-complete", "thread-id": tid, "cwd": cwd,
                                           "input-messages": [prompt], "last-assistant-message": ask})])


def fake_repo(path, branch=None, head=None):
    """A folder with a .git/HEAD on that branch (no git needed)."""
    git = Path(path) / ".git"
    git.mkdir(parents=True)
    (git / "HEAD").write_text(head or f"ref: refs/heads/{branch}\n")
    return str(path)


class SameProject(Base):
    def test_git_branch(self):
        root = Path(self.tmp.name)
        repo = fake_repo(root / "main", "feat/x")
        (Path(repo) / "src" / "deep").mkdir(parents=True)
        self.assertEqual(hooks.git_branch(repo), "feat/x")
        self.assertEqual(hooks.git_branch(os.path.join(repo, "src", "deep")), "feat/x")  # from a subfolder
        wt_git = Path(repo) / ".git" / "worktrees" / "wt"
        wt_git.mkdir(parents=True)
        (wt_git / "HEAD").write_text("ref: refs/heads/fix/y\n")
        (root / "wt").mkdir()
        (root / "wt" / ".git").write_text(f"gitdir: {wt_git}\n")  # a worktree's .git is a file
        self.assertEqual(hooks.git_branch(str(root / "wt")), "fix/y")
        self.assertEqual(hooks.git_branch(fake_repo(root / "detached", head="3f2a9c0d\n")), "")
        self.assertEqual(hooks.git_branch(fake_repo(root / "evil", head="ref: refs/heads/a\x1b[31mb\n")), "")
        fifo_repo = root / "fifo"
        (fifo_repo / ".git").mkdir(parents=True)
        os.mkfifo(fifo_repo / ".git" / "HEAD")  # opening it to read would block for ever
        self.assertEqual(hooks.git_branch(str(fifo_repo)), "")
        (root / "plain").mkdir()
        self.assertEqual(hooks.git_branch(str(root / "plain")), "")
        self.assertEqual(hooks.git_branch(str(root / "missing")), "")

    def test_hooks_record_the_branch(self):
        repo = fake_repo(Path(self.tmp.name) / "oura", "feat/sleep")
        codex_turn("c1", repo, "done.")
        run_claude_hook({"session_id": "s1", "cwd": repo, "hook_event_name": "UserPromptSubmit", "prompt": "x"})
        self.assertEqual(store.get_session("codex:c1")["branch"], "feat/sleep")
        self.assertEqual(store.get_session("claude:s1")["branch"], "feat/sleep")
        plain = Path(self.tmp.name) / "plain"
        plain.mkdir()
        codex_turn("c2", str(plain), "done.")
        run_claude_hook({"session_id": "s2", "cwd": str(plain), "hook_event_name": "UserPromptSubmit", "prompt": "x"})
        run_claude_hook({"session_id": "s2", "cwd": str(plain), "hook_event_name": "Stop"})
        self.assertNotIn("branch", store.get_session("codex:c2"))  # outside a repo nothing is stored
        self.assertNotIn("branch", store.get_session("claude:s2"))

    def ls_projects(self):
        # each row's third line: "    project tag · agent · time"
        return {l.strip().split(" · ")[0] for l in ls_output().splitlines() if " · codex · " in l}

    def test_tag_is_the_branch_when_branches_differ(self):
        root = Path(self.tmp.name)
        codex_turn("c1", fake_repo(root / "a" / "app", "main"), "done.", prompt="修登录页")
        codex_turn("c2", fake_repo(root / "b" / "app", "feat/pay"), "done.", prompt="加支付")
        codex_turn("c3", "/p/web", "done.")
        self.assertEqual(self.ls_projects(), {"app main", "app feat/pay", "web"})
        codex_turn("c4", str(root / "c" / "app"), "done.", prompt="写文档")  # not in a repo: its goal instead
        self.assertEqual(self.ls_projects(), {"app main", "app feat/pay", "app 写文档", "web"})

    def test_tag_is_the_goal_when_branches_match(self):
        root = Path(self.tmp.name)
        codex_turn("c1", fake_repo(root / "a" / "app", "main"), "done.", prompt="修登录页")
        codex_turn("c2", fake_repo(root / "b" / "app", "main"), "done.", prompt="加支付功能和退款流程的所有页面")
        self.assertEqual(self.ls_projects(), {"app 修登录页", "app 加支付功能和…"})

    def test_a_long_project_name_gives_way_to_the_tag(self):
        root = Path(self.tmp.name)
        name = "project-with-a-very-long-name"
        codex_turn("c1", fake_repo(root / "a" / name, "foo"), "done.")
        codex_turn("c2", fake_repo(root / "b" / name, "bar"), "done.")
        projects = self.ls_projects()
        self.assertEqual({p.split()[-1] for p in projects}, {"foo", "bar"})
        self.assertTrue(all(text.display_width(p) <= cli.PROJECT_MAX for p in projects))

    def test_long_branches_show_the_part_that_differs(self):
        root = Path(self.tmp.name)
        codex_turn("c1", fake_repo(root / "a" / "app", "feature/payment-alpha"), "done.")
        codex_turn("c2", fake_repo(root / "b" / "app", "feature/payment-beta"), "done.")
        codex_turn("c3", fake_repo(root / "c" / "app", "main"), "done.")
        self.assertEqual(self.ls_projects(), {"app …alpha", "app …beta", "app main"})

    def test_notifications_use_the_status_words(self):
        for lang in ("en", "zh"):
            with mock.patch.dict(os.environ, {"WWI_LANG": lang}):
                for st in ("needs_you", "idle"):
                    self.assertEqual(i18n.phrase(st), i18n.status(st).lower())
                    title, _ = notify.push_message({"project": "oura", "agent": "codex", "status": st})
                    self.assertEqual(title, "wherewasi")

    def test_a_project_listed_once_has_no_tag(self):
        codex_turn("c1", fake_repo(Path(self.tmp.name) / "app", "main"), "done.")
        self.assertEqual(self.ls_projects(), {"app"})

    def test_ls_hint_fits_80_columns(self):
        codex_turn("c1", "/p/web", "done.")
        for lang in ("en", "zh"):
            with mock.patch.dict(os.environ, {"WWI_LANG": lang}):
                self.assertLessEqual(text.display_width(ls_output().splitlines()[-1]), 80)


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

    def test_rows_of_one_project_carry_a_tag(self):
        root = Path(self.tmp.name)
        codex_turn("w1", fake_repo(root / "a" / "web", "main"), "done.")
        codex_turn("w2", fake_repo(root / "b" / "web", "feat/pay"), "done.")

        async def body(a, scr, pilot):
            tags = {r.key: r.tag for r in scr.query(self.app_mod.SessionRow)}
            self.assertEqual(tags["codex:w1"], "main")
            self.assertEqual(tags["codex:w2"], "feat/pay")
            self.assertEqual(tags["codex:aa"], "")
            row = next(r for r in scr.query(self.app_mod.SessionRow) if r.key == "codex:w2")
            self.assertIn("web feat/pay", row.render().plain)

        self.run_app(body)

    def test_a_long_project_name_gives_way_to_the_tag_in_the_panel(self):
        root = Path(self.tmp.name)
        name = "project-with-a-really-very-long-name-indeed"
        codex_turn("w1", fake_repo(root / "a" / name, "main"), "done.")
        codex_turn("w2", fake_repo(root / "b" / name, "feat/pay"), "done.")

        async def body(a, scr, pilot):
            row = next(r for r in scr.query(self.app_mod.SessionRow) if r.key == "codex:w2")
            meta = row.render().plain.splitlines()[2]  # project tag · agent · time
            self.assertIn("feat/pay", meta)
            self.assertIn("codex", meta)

        self.run_app(body, size=(70, 30))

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
