import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from wherewasi import cli, desktop, focus, hooks, notify, semantics, store, text

RECAP = ('recap: Open Oura 已经改成在 MacBook 上写代码、在 mini 上构建，mini 也会自动续签，'
         '代码备份在私有 GitHub 仓库 Peika44/open_health。下一步：在 iPhone 的「设置 → 通用 → VPN 与设备管理」'
         '里信任开发者证书，App 才能打开。 (turn off recaps in /config)')


class Desktop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {'WWI_HOME': tmp.name, 'WWI_SYNC': '1', 'WWI_NO_TERM': '1',
                                     'WWI_SUMMARIZER': 'heuristic', 'WWI_NOTIFY': 'off'})
        env.start()
        self.addCleanup(env.stop)
        # Codex threads without a rollout are ignored as Codex Desktop/background calls; these are terminal turns.
        terminal = patch.object(hooks, 'ignored_codex_thread', return_value=False)
        terminal.start()
        self.addCleanup(terminal.stop)

    def session(self, prompt, reply, tid='test'):
        hooks.handle_codex({'type': 'agent-turn-complete', 'thread-id': tid, 'cwd': '/demo/app',
                            'input-messages': [prompt], 'last-assistant-message': reply})
        return store.get_session('codex:' + tid)

    def test_only_embedded_terminal_exports_tab_identity(self):
        with patch.object(focus, '_controlling_tty', return_value=''):
            env = {'TERM_PROGRAM': 'Wherewasi', 'WWI_TERMINAL_ID': 'my-tab'}
            term = focus.capture(env)
            self.assertNotIn('wherewasi', focus.capture(dict(env, TERM_PROGRAM='Apple_Terminal')))
        sess = self.session('test', 'done')
        store.update_session(sess['key'], {'term': term})
        card = desktop.snapshot()['cards'][0]
        self.assertEqual(card['terminalID'], 'my-tab')
        self.assertFalse(card['canReturn'])  # only the owning window can confirm the tab still exists

    def test_useful_recap_has_progress_and_specific_next_step(self):
        s = self.session('让 Open Oura 在手机运行', RECAP)
        v = cli.card_view(cli.live_status(s), s)
        self.assertTrue(v['has_action'])
        self.assertIn('信任开发者证书', v['decide'])
        self.assertNotIn('/config', v['decide'])
        self.assertIn('MacBook', v['rows'][1][2])
        self.assertNotIn('下一步', v['rows'][1][2])
        self.assertEqual(semantics.auxiliary_reason(s), '')

    def test_detail_keeps_reply_steps_beyond_card_excerpt(self):
        reply = '开发上的事暂时告一段落，接下来主要是你在手机上用起来：\n\n1. 打开 Open Oura 看看新界面。\n2. 打开感受记录提醒。'
        self.session('现在应该干什么？', reply)
        card = desktop.snapshot()['cards'][0]
        self.assertEqual(card['reply'], reply)
        self.assertIn('2. 打开感受记录提醒', card['reply'])

    def test_generated_useful_recap_stays_visible_and_has_readable_title(self):
        s = self.session('Write a brief catch-up for a user returning to this task.', json.dumps({'summary': RECAP}))
        self.assertEqual(len(cli.inbox()), 1)
        self.assertNotIn('Write a brief', semantics.task_title(s))
        self.assertNotIn('summary', semantics.task_title(s))
        self.assertIn('Open Oura', semantics.task_title(s))

    def test_title_helpers_hidden_reversibly_not_deleted(self):
        self.session('You are a helpful assistant.', '{"title":"测试","description":"内部标题生成"}')
        self.assertEqual(cli.inbox(), [])
        self.assertEqual(len(cli.inbox(True)), 1)
        self.assertEqual(len(store.load_sessions()), 1)
        self.assertEqual(desktop.snapshot()['hidden'], 1)
        self.assertEqual(len(desktop.snapshot(True)['cards']), 1)

    def test_headless_real_task_is_not_hidden(self):
        self.session('You are a helpful assistant.', '已修复登录接口并通过测试。')
        self.assertEqual(len(cli.inbox()), 1)

    def test_auxiliary_does_not_notify(self):
        s = self.session('You are a helpful assistant.', '{"title":"test","description":"choose a title"}')
        with patch.dict(os.environ, {'WWI_NOTIFY': 'all'}), patch.object(notify, 'send') as send:
            notify.for_session(s)
        send.assert_not_called()

    def test_conditional_offer_is_not_action(self):
        self.assertEqual(text.find_question('你想试点击通知的话，先运行！')[0], '')

    def test_unknown_target_disabled_and_cannot_focus(self):
        s = self.session('修复通知', '已修复配置。')
        store.update_session(s['key'], {'term': {'program': 'Apple_Terminal'}})
        self.assertFalse(desktop.snapshot()['cards'][0]['canReturn'])
        with patch.object(desktop.focus, 'focus') as jump, redirect_stdout(io.StringIO()) as output:
            desktop.main(['focus', s['key']])
        jump.assert_not_called()
        self.assertFalse(json.loads(output.getvalue())['ok'])

    def test_closed_tmux_not_returnable(self):
        with patch.object(desktop.focus, 'tmux_pane_alive', return_value=None):
            self.assertEqual(desktop.return_target({'status': 'working', 'term': {'tmux_pane': '%1'}}),
                             (False, '原 tmux pane 已关闭'))

    def test_snapshot_uses_same_actions_and_supports_no_sessions(self):
        self.assertEqual(desktop.snapshot()['cards'], [])
        s = self.session('选择方案', '请选择方案：\n1. A\n2. B')
        card = desktop.snapshot()['cards'][0]
        self.assertEqual(card['action'], cli.card_view('needs_you', s)['decide'])
        self.assertEqual(card['options'], ['A', 'B'])
        self.assertNotIn('recent', card)

    def test_recap_agent_plan_is_not_a_user_action(self):
        self.assertEqual(text.find_question("recap: 已修复配置。下一步：我会运行测试。")[0], "")

    def test_recap_noop_is_not_a_user_action(self):
        self.assertEqual(text.find_question("recap: 已完成。下一步：无需运行其他命令。")[0], "")
