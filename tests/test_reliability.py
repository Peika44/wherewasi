"""Regression cases from the community alpha readiness review."""
import os
import tempfile
import unittest
from unittest.mock import patch

from wherewasi import cli, hooks, notify, store, summarize


class Reliability(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"WWI_HOME": self.tmp.name, "WWI_NOTIFY": "needs_you"})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("WWI_SUMMARIZER", None)

    def session(self, question="Implementation complete."):
        return store.update_session("codex:test", {
            "project": "api", "cwd": "/a/api", "status": "idle",
            "recent": [{"role": "assistant", "text": question}],
        })

    def test_default_does_not_use_available_credentials(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test"}), patch.object(summarize.shutil, "which", return_value="claude"):
            self.assertEqual(summarize.pick_backend(store.load_config()), "heuristic")
            self.assertEqual(summarize.pick_backend({}), "heuristic")
            store.save_config({"summarizer": "auto"})
            self.assertEqual(summarize.pick_backend(store.load_config()), "anthropic")

    def test_model_discovered_wait_notifies_once(self):
        self.session()
        card = {"goal": "Implement", "done": "", "blocked": "", "decide": "Choose deployment target", "options": []}
        with patch.object(hooks, "summarize", return_value=(card, "fake")), patch.object(notify, "send") as send:
            hooks.work("codex:test", 0, True, delay=0)
        self.assertEqual(store.get_session("codex:test")["status"], "needs_you")
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], "Choose deployment target")

    def test_model_rephrasing_does_not_notify_twice(self):
        self.session("Should I deploy?")
        card = {"goal": "Implement", "done": "", "blocked": "", "decide": "Deploy now?", "options": []}
        with patch.object(hooks, "summarize", return_value=(card, "fake")), patch.object(notify, "send") as send:
            hooks.work("codex:test", 0, True, delay=0)
        send.assert_called_once()

    def test_stale_model_does_not_notify(self):
        self.session()
        def result(*args):
            store.update_session("codex:test", {"status": "working"}, incr_turn=True)
            return {"decide": "Old question"}, "fake"
        with patch.object(hooks, "summarize", side_effect=result), patch.object(notify, "send") as send:
            hooks.work("codex:test", 0, True, delay=0)
        send.assert_not_called()
        self.assertEqual(store.get_session("codex:test")["status"], "working")

    def test_failed_push_can_retry_and_success_is_deduplicated(self):
        sess = self.session()
        cfg = {"ntfy_topic": "test"}
        with patch.object(notify, "ntfy_post", side_effect=["offline", None]) as post:
            self.assertFalse(notify.push_session(sess, cfg))
            self.assertTrue(notify.push_session(sess, cfg))
            self.assertFalse(notify.push_session(sess, cfg))
        self.assertEqual(post.call_count, 2)

    def test_push_lease_excludes_concurrent_worker_and_expires(self):
        token = store.claim_push("test", "idle|", 1000, 60)
        self.assertTrue(token)
        self.assertFalse(store.claim_push("test", "idle|", 1001, 60))
        replacement = store.claim_push("test", "idle|", 1031, 60)
        self.assertTrue(replacement)
        store.finish_push("test", token, "idle|", 1032, True)
        self.assertFalse(store.claim_push("test", "idle|", 1033, 60))
        store.finish_push("test", replacement, "idle|", 1034, False)
        self.assertTrue(store.claim_push("test", "idle|", 1035, 60))

    def test_failed_change_preserves_previous_success(self):
        token = store.claim_push("test", "old", 1000, 60)
        store.finish_push("test", token, "old", 1000, True)
        token = store.claim_push("test", "new", 1061, 60)
        store.finish_push("test", token, "new", 1061, False)
        self.assertFalse(store.claim_push("test", "old", 1062, 60))
        self.assertTrue(store.claim_push("test", "new", 1062, 60))

    def test_cards_isolate_same_name_projects_and_normalize_paths(self):
        sess = self.session()
        store.add_idea("mine", "api", "/a/api/../api")
        store.add_idea("other", "api", "/b/api")
        store.add_idea("legacy without path", "api")
        self.assertEqual([i["text"] for i in cli.card_view("idle", sess)["ideas"]], ["mine"])
        self.assertEqual(len(cli.open_ideas()), 3)  # all records remain accessible


if __name__ == "__main__":
    unittest.main()
