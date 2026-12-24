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
        env = patch.dict(os.environ, WWI_HOME=tmp.name)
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
