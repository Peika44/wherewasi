import unittest
from unittest.mock import patch
from wherewasi import focus


class JumpFeedback(unittest.TestCase):
    def test_application_name_is_not_a_session_target(self):
        with patch.object(focus, "_activate_app") as activate:
            ok, message = focus.focus({"term": {"program": "Apple_Terminal"}})
        self.assertFalse(ok)
        self.assertIn("没有标签页", message)
        activate.assert_not_called()

    def test_raising_application_is_not_successful_session_jump(self):
        with patch.object(focus.sys, "platform", "darwin"), \
                patch.object(focus, "_focus_iterm", return_value=False), \
                patch.object(focus, "_focus_terminal_app", return_value=False), \
                patch.object(focus, "_activate_app", return_value=True):
            ok, message = focus.focus({"term": {"program": "Apple_Terminal", "tty": "/dev/ttys999"}})
        self.assertFalse(ok)
        self.assertIn("未定位到原会话标签页", message)

    def test_missing_terminal_explains_limitation(self):
        ok, message = focus.focus({})
        self.assertFalse(ok)
        self.assertIn("未记录会话终端", message)


class JumpUIFeedback(unittest.TestCase):
    def test_enter_displays_wrapped_failure(self):
        import asyncio
        import importlib.util
        import os
        import tempfile
        if not importlib.util.find_spec('textual'):
            self.skipTest('textual is not installed')
        from wherewasi import store
        from wherewasi.app import WatchApp
        from textual.widgets import Static

        async def run():
            app = WatchApp(interval=60)
            async with app.run_test(size=(44, 28)) as pilot:
                await pilot.pause()
                with patch.object(focus, 'attach_argv', return_value=None), patch.object(focus, '_activate_app') as activate:
                    await pilot.press('enter')
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                message = app.inbox.query_one('#msg', Static)
                self.assertTrue(message.display)
                self.assertGreater(message.size.height, 1)
                activate.assert_not_called()

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'WWI_HOME': tmp}):
            store.update_session('codex:test', {'project': 'demo', 'agent': 'codex', 'status': 'idle',
                                              'term': {'program': 'Apple_Terminal'}})
            asyncio.run(run())
