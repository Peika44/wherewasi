"""Remaining Claude and Codex limits on the Mac app's terminal page. No real agent is started."""
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from wherewasi import desktop, limits, remote


class Limits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for p in (patch.dict(os.environ, {'WWI_HOME': str(self.tmp / 'wwi'), 'CODEX_HOME': str(self.tmp / 'codex'),
                                          'CLAUDE_CONFIG_DIR': str(self.tmp / 'claude')}),
                  patch.object(remote, 'CODEX_APP_SERVER', None)):
            p.start()
            self.addCleanup(p.stop)
        (self.tmp / 'claude').mkdir()

    def status(self, value):
        out = io.StringIO()
        with patch('sys.stdin', io.StringIO(value if isinstance(value, str) else json.dumps(value))), redirect_stdout(out):
            desktop.main(['claude-status'])
        self.assertEqual(out.getvalue(), '')

    def test_claude_numbers_only_are_kept(self):
        self.status({'cwd': '/secret', 'session_id': 'x', 'rate_limits': {
            'five_hour': {'used_percentage': 23.5, 'resets_at': time.time() + 3600},
            'seven_day': {'used_percentage': 90, 'resets_at': time.time() + 3 * 86400}}})
        saved = json.loads((remote.root() / limits.CLAUDE_FILE).read_text())
        self.assertEqual(set(saved), {'primary', 'secondary', 'at'})
        self.assertEqual(set(saved['primary']), {'used_percent', 'resets_at'})
        shown = limits.snapshot(live=False)['claude']
        self.assertTrue(shown['text'].startswith('5 小时剩 76% · 本周剩 10%（'))
        self.assertTrue(shown['low'])

    def test_no_numbers_are_never_made_up(self):
        for value in ({}, [], 'not json', {'rate_limits': None}, {'rate_limits': {'five_hour': {'used_percentage': 'x'}}}):
            self.status(value)
        shown = limits.snapshot()
        self.assertNotIn('%', shown['claude']['text'] + shown['codex']['text'])
        (remote.root() / limits.CLAUDE_FILE).write_text('{broken')
        self.assertNotIn('%', limits.snapshot()['claude']['text'])

    def test_used_up_reset_and_old_readings(self):
        now = time.time()
        spent = limits.describe({'primary': {'used_percent': 100, 'window_minutes': 300, 'resets_at': now + 60},
                                 'secondary': {'used_percent': 16, 'window_minutes': 10080, 'resets_at': now + 999999}, 'at': now}, now)
        self.assertRegex(spent['text'], r'^5 小时剩 0%（\d\d:\d\d 重置） · 本周剩 84%$')
        self.assertTrue(spent['low'])
        past = limits.describe({'primary': {'used_percent': 100, 'resets_at': now - 1}, 'at': now - 7200}, now)
        self.assertEqual(past, {'text': '5 小时额度已重置 · 2 小时前', 'low': False})
        self.assertEqual(limits.describe({'blocked': True, 'until': '4:39 AM', 'at': now}, now)['text'], '额度已用完，4:39 AM 恢复')
        self.assertEqual(limits.describe({'blocked': True, 'until': '', 'at': now - 3 * 86400}, now)['text'], '额度已用完 · 3 天前')

    def test_codex_is_asked_only_for_a_live_reading(self):
        reading = {'primary': {'used_percent': 40, 'window_minutes': 300}, 'at': time.time()}
        with patch.object(remote, 'read_codex_live', return_value=reading) as ask:
            limits.snapshot(live=False)
            ask.assert_not_called()
            with patch.dict(os.environ):
                self.assertEqual(limits.snapshot()['codex']['text'], '5 小时剩 60%')
            ask.return_value = None  # signed out or slow: the last numbers stay
            with patch.dict(os.environ):
                self.assertEqual(limits.snapshot()['codex']['text'], '5 小时剩 60%')

    def test_your_own_status_line_is_left_alone(self):
        path = self.tmp / 'claude' / 'settings.json'
        self.assertIn('claude-status', limits.claude_settings())
        path.write_text('{"hooks": {}}')
        self.assertIn('claude-status', limits.claude_settings())
        path.write_text('{"statusLine": {"type": "command", "command": "mine"}}')
        self.assertEqual(limits.claude_settings(), '')
        path.write_text('{broken')
        self.assertEqual(limits.claude_settings(), '')

    def test_the_status_line_command_never_runs_the_projects_own_files(self):
        (self.tmp / 'json.py').write_text("open('ran', 'w')")
        (self.tmp / 'wherewasi').mkdir()
        (self.tmp / 'wherewasi' / '__init__.py').write_text("open('ran', 'w')")
        command = json.loads(limits.claude_settings())['statusLine']['command']
        value = json.dumps({'rate_limits': {'five_hour': {'used_percentage': 5}}})
        done = subprocess.run(['/bin/sh', '-c', command], input=value, text=True, capture_output=True, cwd=self.tmp, timeout=20)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, '', ''))
        self.assertEqual(limits.snapshot(live=False)['claude']['text'], '5 小时剩 95%')
        self.assertFalse((self.tmp / 'ran').exists())

    def test_odd_numbers_do_not_break_the_page(self):
        self.status({'rate_limits': {'five_hour': {'used_percentage': 101, 'resets_at': 1e300}}})
        self.assertEqual(limits.snapshot(live=False)['claude']['text'], '5 小时剩 0%')


if __name__ == '__main__':
    unittest.main()
