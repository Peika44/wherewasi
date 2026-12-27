import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from wherewasi import local_reply, store


class LocalReplyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, WWI_HOME=tmp.name, CODEX_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.sid = 'ca9e84bc-0e9a-4efa-b0fc-32b7d90eebad'
        self.log = self.root / 'session.jsonl'
        self.log.touch()
        self.exe = self.root / 'fake-cli'
        self.exe.write_text('#!' + sys.executable + '\n' + '''
import sys,json,os
assert os.environ['WWI_INTERNAL']=='1'
prompt=sys.stdin.read()
args=sys.argv[1:]
sid=args[args.index('--resume' if '-p' in args else 'resume')+1]
assert prompt not in args
assert not any('bypass' in a for a in args)
if prompt=='wrong': sid='bad'
if '-p' in args:
    print(json.dumps(dict(type='result',session_id=sid,result=prompt)))
else:
    print(json.dumps(dict(type='thread.started',thread_id=sid)))
    print(json.dumps(dict(type='item.completed',item=dict(type='agent_message',text=prompt))))
    print(json.dumps(dict(type='turn.completed')))
''')
        self.exe.chmod(0o700)
        exe = patch.object(local_reply.shutil, 'which', return_value=str(self.exe))
        exe.start()
        self.addCleanup(exe.stop)

    def session(self, agent='claude', **changes):
        key = agent + ':' + self.sid
        fields = dict(status='idle', agent=agent, session_id=self.sid, cwd=str(self.root),
                      transcript_path=str(self.log), rollout_path=str(self.log),
                      term={'tty': '/dev/ttys123'}, status_since=self.log.stat().st_mtime)
        store.update_session(key, {**fields, **changes}, incr_turn=True)
        return key

    def test_both_clis_receive_literal_stdin_and_update_only_the_selected_turn(self):
        for agent in ('claude', 'codex'):
            key = self.session(agent)
            prompt = '测试 $HOME; "hi"\n第二行'
            self.assertTrue(local_reply.send(key, 1, prompt)['ok'])
            saved = store.get_session(key)
            self.assertEqual(saved['recent'][-1], {'role': 'assistant', 'text': prompt})
            self.assertEqual(saved['turn'], 2)
            self.assertEqual(saved['term'], {'tty': '/dev/ttys123'})
            with self.assertRaises(ValueError):
                local_reply.send(key, 1, prompt)

    def test_mismatch_does_not_write_reply(self):
        key = self.session()
        with self.assertRaisesRegex(ValueError, '不一致'):
            local_reply.send(key, 1, 'wrong')
        self.assertEqual(store.get_session(key)['turn'], 1)

    def test_late_completion_preserves_newer_turn(self):
        key = self.session()
        def race(*args):
            store.update_session(key, {'last_user': 'new'}, incr_turn=True)
            return 'old answer'
        with patch.object(local_reply, 'run_agent', race):
            result = local_reply.send(key, 1, 'old')
        self.assertEqual(result['reply'], 'old answer')
        self.assertEqual(store.get_session(key)['last_user'], 'new')

    def test_shared_service_recording_the_prompt_first_is_not_a_race(self):
        key = self.session()
        def prompted(*args):
            store.update_session(key, {'last_user': 'mine', 'status': 'working', 'prompted': True}, incr_turn=True)
            return 'answer'
        with patch.object(local_reply, 'run_agent', prompted):
            self.assertEqual(local_reply.send(key, 1, 'mine'), {'ok': True, 'message': ''})
        self.assertEqual(store.get_session(key)['turn'], 2)

    def test_never_dispatch_busy_desktop_approval_or_invalid_sessions(self):
        for fields in [dict(status='working'), dict(status='ended'), dict(app='chatgpt'),
                       dict(waiting_kind='permission_prompt'), dict(session_id='--last')]:
            key = self.session(**fields)
            with patch.object(local_reply, 'run_agent') as run, self.assertRaises(ValueError):
                try:
                    local_reply.send(key, store.get_session(key)['turn'], 'hello')
                finally:
                    run.assert_not_called()

    def test_concurrent_request_blocked(self):
        key = self.session()
        with (self.root / ('reply-' + self.sid + '.lock')).open('a') as lock:
            local_reply.fcntl.flock(lock, local_reply.fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, '正在处理'):
                local_reply.send(key, 1, 'test')

    def read_codex(self, events, stderr=b'', code=0):
        output = io.BytesIO(b'\n'.join(json.dumps(x).encode() for x in events))
        diagnostics = io.BytesIO()
        diagnostics.write(stderr)
        return local_reply._read_result('codex', self.sid, output, diagnostics, code)

    def test_reconnected_turn_must_have_a_final_answer_and_completion(self):
        events = [{'type': 'thread.started', 'thread_id': self.sid}, {'type': 'turn.started'},
                  {'type': 'error', 'message': 'connection interrupted'},
                  {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'progress', 'phase': 'commentary'}}]
        with self.assertRaisesRegex(ValueError, '本轮已启动'):
            self.read_codex(events + [{'type': 'turn.completed'}])
        events.append({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'done', 'phase': 'final_answer'}})
        with self.assertRaises(ValueError):
            self.read_codex(events)
        self.assertEqual(self.read_codex(events + [{'type': 'turn.completed'}]), 'done')
        with self.assertRaisesRegex(ValueError, '额度'):
            self.read_codex(events + [{'type': 'turn.failed', 'error': {'message': 'rate limit'}}], code=1)

    def test_startup_diagnostics_never_echo_private_text(self):
        with self.assertRaisesRegex(ValueError, '权限不足') as exc:
            self.read_codex([], b'permission denied: private-user-prompt', 7)
        self.assertNotIn('private-user-prompt', str(exc.exception))
        self.assertIn('退出码 7', str(exc.exception))

    def test_match_managed_cli_to_thread_release(self):
        key = self.session('codex')
        home = self.root / 'codex'
        current = home / 'packages/app-server-daemon/current'
        release = current.parent / '0.180.0-test'
        (release / 'bin').mkdir(parents=True)
        (release / 'bin/codex').symlink_to(self.exe)
        current.symlink_to(release)
        env = {'CODEX_HOME': str(home), 'PATH': ''}
        self.log.write_text(json.dumps({'payload': {'id': self.sid, 'cli_version': '0.180.0'}}))
        with patch.object(local_reply.shutil, 'which', return_value='fallback'):
            self.assertEqual(local_reply._executable(store.get_session(key), env), str(self.exe.resolve()))
            self.log.write_text(json.dumps({'payload': {'id': self.sid, 'cli_version': '0.170.0'}}))
            self.assertEqual(local_reply._executable(store.get_session(key), env), 'fallback')

    def test_shared_service_only_for_idle_matching_thread(self):
        import socket
        with tempfile.TemporaryDirectory(dir='/tmp') as tmp, socket.socket(socket.AF_UNIX) as server:
            path = Path(tmp) / 'app-server-control/app-server-control.sock'
            path.parent.mkdir()
            server.bind(str(path))
            sess = store.get_session(self.session('codex'))
            env = {'CODEX_HOME': tmp}
            thread = {'id': self.sid, 'status': {'type': 'idle'}, 'cwd': str(self.root)}
            with patch.object(local_reply, '_read_thread', return_value=thread):
                self.assertEqual(local_reply._codex_route(sess, env), ['--remote', 'unix://' + str(path)])
                thread['status']['type'] = 'active'
                with self.assertRaisesRegex(ValueError, '未发送'):
                    local_reply._codex_route(sess, env)
                thread['status']['type'] = 'idle'
                thread['cwd'] = '/other'
                with self.assertRaisesRegex(ValueError, '项目目录'):
                    local_reply._codex_route(sess, env)
                thread['status']['type'] = 'notLoaded'
                self.assertEqual(local_reply._codex_route(sess, env), [])
                thread['id'] = 'other'
                with self.assertRaisesRegex(ValueError, '不匹配'):
                    local_reply._codex_route(sess, env)

    def test_shared_hook_preserves_single_reply(self):
        key = self.session('codex')
        def record(*args):
            store.update_session(key, {'recent': [{'role': 'user', 'text': 'hi'},
                                                  {'role': 'assistant', 'text': 'ok'}]}, incr_turn=True)
            return 'ok'
        with patch.object(local_reply, 'run_agent', record):
            self.assertEqual(local_reply.send(key, 1, 'hi'), {'ok': True, 'message': ''})
        self.assertEqual(store.get_session(key)['turn'], 2)
