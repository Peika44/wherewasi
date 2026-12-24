import io
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from unittest.mock import Mock, patch

from wherewasi import remote


class Remote(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = patch.dict(os.environ, {'WWI_HOME': tmp.name, 'WWI_NOTIFY': 'off',
                                           'CODEX_HOME': str(Path(tmp.name) / 'codex')})  # never this machine's logs
        self.env.start(); self.addCleanup(self.env.stop)
        live = patch.multiple(remote, CODEX_APP_SERVER=None, _codex_live_started=0.0)  # never this machine's Codex
        live.start(); self.addCleanup(live.stop)
        self.path = Path(tmp.name)
        self.project = remote.register('测试项目', tmp.name)

    def create(self, **kw):
        return remote.submit(dict(kind='create', project=self.project, agent='codex', prompt='检查布局', requestId='a'*32, **kw))

    def row(self, task):
        with remote.db() as c:
            return remote.task_row(c, task)

    def fake(self, code):
        return lambda task: [sys.executable, '-u', '-c', code]

    def finish(self, tid):
        remote.worker(tid, self.fake("import sys,json; p=sys.stdin.read(); print(json.dumps({'type':'thread.started','thread_id':'fake-session'})); print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'已检查布局。\\n\\n'+p}}))"))

    def test_idempotency_and_project_exclusion(self):
        first = self.create()
        self.assertEqual(self.create()['task'], first['task'])
        with self.assertRaises(remote.Conflict):
            remote.submit(dict(kind='create', project=self.project, agent='codex', prompt='不同内容', requestId='a'*32))
        with self.assertRaises(remote.Conflict):
            remote.submit(dict(kind='create', project=self.project, agent='codex', prompt='另一任务', requestId='b'*32))
        remote.register('改名', str(self.path))  # Must not delete a referenced project.
        self.assertEqual(self.row(first['task'])['name'], '改名')

    def test_real_subprocess_resume_clear_reply_and_stale_version(self):
        tid = self.create()['task']; self.finish(tid)
        task = self.row(tid)
        self.assertEqual(task['state'], 'idle'); self.assertIn('检查布局', task['reply'])
        request = dict(kind='send', task=tid, version=task['version'], prompt='继续检查', requestId='b'*32)
        remote.submit(request)
        self.assertEqual(self.row(tid)['reply'], '')
        self.assertEqual(remote.submit(request)['state'], 'queued')
        with self.assertRaises(remote.Conflict):
            remote.submit(dict(request, requestId='c'*32))
        self.finish(tid)
        self.assertIn('继续检查', self.row(tid)['reply'])
        with remote.db() as c:
            self.assertTrue(all(r[0] == '' for r in c.execute('SELECT prompt FROM commands')))

    def test_exited_but_unreaped_group_counts_as_stopped(self):
        process = Mock(pid=4242)
        with patch.object(remote.os, 'killpg', side_effect=[None, PermissionError, PermissionError, ProcessLookupError]):
            self.assertTrue(remote.terminate_group(process))

    def test_group_that_stays_out_of_reach_is_uncertain(self):
        clock = iter(range(1000))
        with patch.object(remote.os, 'killpg', side_effect=PermissionError), \
                patch.object(remote.time, 'monotonic', side_effect=lambda: next(clock)), \
                patch.object(remote.time, 'sleep'):
            self.assertFalse(remote.terminate_group(Mock(pid=4242)))

    def test_stop_running_process(self):
        tid = self.create()['task']
        thread = threading.Thread(target=remote.worker, args=(tid, self.fake('import sys,time;sys.stdin.read();time.sleep(30)')))
        thread.start()
        self.addCleanup(lambda: thread.join(5))
        end = time.time()+5
        while self.row(tid)['state'] != 'running' and time.time()<end:
            time.sleep(.02)
        task = self.row(tid)
        remote.submit(dict(kind='stop',task=tid,version=task['version'],requestId='s'*32))
        thread.join(6)
        self.assertFalse(thread.is_alive()); self.assertEqual(self.row(tid)['state'], 'stopped')

    def test_crash_not_replayed(self):
        tid=self.create()['task']
        with remote.db() as c:
            c.execute("UPDATE tasks SET state='running' WHERE id=?", (tid,))
            c.execute("UPDATE commands SET state='running'")
        remote.worker(tid, lambda _: self.fail('must not replay'))
        self.assertEqual(self.row(tid)['state'], 'uncertain')
        remote.close_task(tid)
        self.assertEqual(self.row(tid)['state'], 'stopped')

    def test_detached_worker_finishes_after_dispatcher_exits(self):
        fake = self.path / 'codex'
        fake.write_text('#!' + sys.executable + '\nimport sys,time,json\nsys.stdin.read()\ntime.sleep(.3)\nprint(json.dumps({"type":"thread.started","thread_id":"test-detached"}))\nprint(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":"已完成模拟执行"}}))\n')
        fake.chmod(0o700)
        tid = self.create()['task']
        with patch.dict(os.environ, {'PATH': str(self.path) + os.pathsep + os.environ['PATH']}):
            subprocess.run([sys.executable, '-c', 'from wherewasi.remote import dispatch; dispatch()'], check=True)
        deadline = time.monotonic() + 8
        while self.row(tid)['state'] in ('queued', 'running') and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(self.row(tid)['state'], 'idle')
        self.assertEqual(self.row(tid)['session'], 'test-detached')

    def test_project_process_lock_prevents_new_worker(self):
        tid=self.create()['task']
        with remote.task_lock(self.project,project=True):
            remote.worker(tid,lambda _: self.fail('project still busy'))
            with self.assertRaises(remote.Conflict):
                remote.close_task(tid)
        self.assertEqual(self.row(tid)['state'], 'queued')

    def test_agent_arguments_preserve_input_boundary(self):
        args=remote.agent_argv(dict(agent='codex',session='abc'))
        self.assertIn('resume',args);self.assertEqual(args[-1],'-')
        self.assertNotIn('--dangerously-bypass-approvals-and-sandbox',args)
        args=remote.agent_argv(dict(agent='claude',session='abc'))
        self.assertEqual(args[args.index('--permission-mode')+1],'auto')  # Claude's own check, never a bypass
        self.assertNotIn('--dangerously-skip-permissions',args);self.assertNotIn('bypassPermissions',args)

    def test_permission_failure_and_reply_parser(self):
        event=dict(type='result',session_id='abc',result='需要授权',permission_denials=[{'tool_name':'Bash'},{'tool_name':'Bash'}])
        sid, reply, err=remote.parse_event('claude',event)
        self.assertEqual(sid,'abc');self.assertEqual(reply,'需要授权');self.assertFalse(err)  # a refusal isn't a failed turn
        self.assertIn('Bash',remote.denial_note(event));self.assertEqual(remote.denial_note(dict(type='result')),'')
        self.assertTrue(remote.parse_event('claude',dict(type='result',is_error=True))[2])
        self.assertEqual(remote.parse_event('codex',dict(type='item.completed',item=dict(type='command_execution',text='secret')))[1],'')

    def test_refused_tool_keeps_the_task_open(self):
        tid = self.create(); tid = tid['task']
        with remote.db() as c:
            c.execute("UPDATE tasks SET agent='claude' WHERE id=?", (tid,))
        remote.worker(tid, self.fake("import sys,json; sys.stdin.read(); print(json.dumps({'type':'result','session_id':'s1','result':'现在的情况：都好。','permission_denials':[{'tool_name':'Bash'}]}))"))
        row = self.row(tid)
        self.assertEqual(row['state'], 'idle')  # you can send the next prompt
        self.assertEqual(row['reply'], '现在的情况：都好。')
        self.assertIn('Bash', row['error'])

    def test_turn_ends_while_agent_waits_on_a_background_server(self):
        # Claude Code prints its result, then waits for a background task (a dev server) that never exits.
        tid = self.create()['task']
        with remote.db() as c:
            c.execute("UPDATE tasks SET agent='claude' WHERE id=?", (tid,))
        code = "import sys,json,time; sys.stdin.read(); print(json.dumps({'type':'result','session_id':'s1','result':'助手已启动'})); time.sleep(60)"
        for kind, letter in (('send', 'b'), ('stop', 'c')):
            with patch.object(remote, 'LINGER_GRACE', .3):
                thread = threading.Thread(target=remote.worker, args=(tid, self.fake(code)))
                thread.start()
                self.addCleanup(lambda t=thread: t.join(10))
                deadline = time.monotonic() + 8
                while self.row(tid)['state'] != 'idle' and time.monotonic() < deadline:
                    time.sleep(.05)
                row = self.row(tid)
                self.assertEqual(row['state'], 'idle')
                self.assertEqual(row['reply'], '助手已启动')
                self.assertIn('后台进程', row['error'])
                self.assertTrue(thread.is_alive())  # the leftover process is not killed on its own
                remote.submit(dict(kind=kind, task=tid, version=row['version'], prompt='下一轮', requestId=letter*32))
                thread.join(10)
                self.assertFalse(thread.is_alive())  # the next prompt or a stop frees the task
            if kind == 'send':
                self.assertEqual(self.row(tid)['state'], 'queued')
                remote.worker(tid, self.fake("import sys,json; sys.stdin.read(); print(json.dumps({'type':'result','session_id':'s1','result':'第二轮'}))"))
                self.assertEqual(self.row(tid)['reply'], '第二轮')
                with remote.db() as c:
                    c.execute("UPDATE tasks SET state='queued' WHERE id=?", (tid,))
                    c.execute("INSERT INTO commands VALUES(?,?,?,?,?,?,?)", ('d'*32, '', tid, 'send', 'x', 'queued', time.time()))
            else:
                self.assertEqual(self.row(tid)['state'], 'stopped')

    def test_failed_agent_says_why_from_stderr(self):
        tid = self.create()['task']
        remote.worker(tid, self.fake("import sys; sys.stdin.read(); sys.stderr.write(\"Error: option '--permission-mode <mode>' argument 'manual' is invalid.\\n\"); sys.exit(1)"))
        row = self.row(tid)
        self.assertEqual(row['state'], 'failed')
        self.assertIn("argument 'manual' is invalid", row['error'])

    def test_failed_turn_with_session_can_receive_another_prompt(self):
        tid = self.create()['task']
        remote.worker(tid, self.fake("import sys,json; sys.stdin.read(); print(json.dumps({'type':'thread.started','thread_id':'s'})); print(json.dumps({'type':'turn.failed','error':{'message':'response too long'}})); sys.exit(1)"))
        row = self.row(tid)
        self.assertEqual(row['state'], 'failed')
        remote.submit(dict(kind='send', task=tid, version=row['version'], prompt='请简短总结', requestId='b'*32))
        self.finish(tid)
        self.assertEqual(self.row(tid)['state'], 'idle')

    def test_unsafe_or_sessionless_tasks_cannot_resume(self):
        tid = self.create()['task']
        for state, session in [('failed', ''), ('uncertain', 's'), ('running', 's'), ('stopped', 's')]:
            with remote.db() as c:
                c.execute('UPDATE tasks SET state=?,session=? WHERE id=?', (state, session, tid))
            with self.assertRaises(remote.Conflict):
                remote.submit(dict(kind='send', task=tid, version=self.row(tid)['version'], prompt='继续', requestId='b'*32))

    def test_large_output_does_not_lock_conversation(self):
        for size in (300_000, 4 * 1024 * 1024 + 10):
            with self.subTest(size=size):
                tid = self.create()['task']
                remote.worker(tid, self.fake("import sys,json; sys.stdin.read(); print(json.dumps({'type':'thread.started','thread_id':'s'})); print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'x'*%d}}))" % size))
                row = self.row(tid)
                self.assertEqual(row['state'], 'idle')
                self.assertLessEqual(len(row['reply']), 3003)
                if size == 300_000:
                    self.assertIn('…', row['reply'])
                    self.assertFalse(row['error'])
                else:
                    self.assertIn('省略', row['error'])
                remote.submit(dict(kind='send', task=tid, version=row['version'], prompt='简短总结', requestId=('b' if size == 300_000 else 'c')*32))
                self.finish(tid)
                # Reset only the isolated test database for the second case.
                with remote.db() as c:
                    c.execute('DELETE FROM commands')
                    c.execute('DELETE FROM tasks')

    def test_oversized_tool_output_is_not_a_reply(self):
        tid = self.create()['task']
        code = """import sys,json
sys.stdin.read()
print(json.dumps({'type':'thread.started','thread_id':'s'}))
print(json.dumps({'type':'item.completed','item':{'type':'command_execution','aggregated_output':'x'*4200000}}))
"""
        remote.worker(tid, self.fake(code))
        self.assertEqual(self.row(tid)['state'], 'failed')
        with remote.db() as c:
            self.assertEqual(c.execute('SELECT state FROM commands').fetchone()[0], 'failed')

    def test_oversized_claude_result_preserves_metadata(self):
        import io
        prefix = b'{"result":"'
        # Split an escaped quote across the first read. Metadata comes after the text.
        line = prefix + b'x' * (remote.EVENT_LIMIT - len(prefix)) + b'\\'
        tail = b'"more","session_id":"abc","type":"result","is_error":true}\nnext\n'
        stream = io.BytesIO(tail)
        event = json.loads(remote.compact_event(line, stream))
        self.assertTrue(remote.turn_ended('claude', event))
        sid, reply, failure = remote.parse_event('claude', event)
        self.assertEqual(sid, 'abc')
        self.assertTrue(failure)
        self.assertLess(len(reply), 100)
        self.assertEqual(stream.readline(), b'next\n')

    def test_lingering_child_ignores_term_after_large_result(self):
        tid = self.create()['task']
        with remote.db() as c:
            c.execute("UPDATE tasks SET agent='claude' WHERE id=?", (tid,))
        code = """import sys,json,time,subprocess
sys.stdin.read()
child = subprocess.Popen([sys.executable, '-c',
    "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print('ready',flush=True); time.sleep(15)"],
    stdout=subprocess.PIPE)
child.stdout.readline()
print(json.dumps({'result':'x'*4200000,'type':'result','session_id':'s'}))
time.sleep(15)
"""
        with patch.object(remote, 'LINGER_GRACE', .1):
            thread = threading.Thread(target=remote.worker, args=(tid, self.fake(code)))
            thread.start()
            self.addCleanup(thread.join, 18)
            deadline = time.monotonic() + 6
            while self.row(tid)['state'] != 'idle' and time.monotonic() < deadline:
                time.sleep(.05)
            row = self.row(tid)
            self.assertEqual(row['state'], 'idle')
            self.assertIn('省略', row['error'])
            self.assertEqual(row['session'], 's')
            remote.submit(dict(kind='send', task=tid, version=row['version'], prompt='继续', requestId='b'*32))
            thread.join(7)
            self.assertFalse(thread.is_alive())
            self.assertEqual(self.row(tid)['state'], 'queued')
            remote.worker(tid, self.fake("import sys,json; sys.stdin.read(); print(json.dumps({'type':'result','session_id':'s','result':'继续'}))"))
            self.assertEqual(self.row(tid)['reply'], '继续')

    def test_detached_pipe_holder_blocks_replay_without_hanging_worker(self):
        tid = self.create()['task']
        code = """import sys,json,time,subprocess
sys.stdin.read()
subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(7)'], start_new_session=True)
print(json.dumps({'type':'thread.started','thread_id':'s'}))
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'done'}}))
print(json.dumps({'type':'turn.completed'}))
time.sleep(10)
"""
        with patch.object(remote, 'LINGER_GRACE', .1):
            thread = threading.Thread(target=remote.worker, args=(tid, self.fake(code)))
            thread.start()
            self.addCleanup(thread.join, 12)
            deadline = time.monotonic() + 5
            while self.row(tid)['state'] != 'idle' and time.monotonic() < deadline:
                time.sleep(.05)
            row = self.row(tid)
            self.assertEqual(row['state'], 'idle')
            remote.submit(dict(kind='send', task=tid, version=row['version'], prompt='继续', requestId='b'*32))
            thread.join(4)
            self.assertFalse(thread.is_alive())
            self.assertEqual(self.row(tid)['state'], 'uncertain')
            remote.worker(tid, lambda _: self.fail('must not replay'))
            with remote.db() as c:
                cmd = c.execute("SELECT * FROM commands WHERE kind='send'").fetchone()
                self.assertEqual((cmd['state'], cmd['prompt']), ('uncertain', ''))

    DONE = ("print(json.dumps({'type':'thread.started','thread_id':'s'}));"
            "print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'done'}}));"
            "print(json.dumps({'type':'turn.completed'}))\n")

    def start(self, tid, code):
        thread = threading.Thread(target=remote.worker, args=(tid, self.fake(code)))
        thread.start()
        self.addCleanup(thread.join, 15)
        return thread

    def wait_for(self, check, seconds=8):
        end = time.monotonic() + seconds
        while not check() and time.monotonic() < end:
            time.sleep(.03)
        self.assertTrue(check())

    def gone(self, pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    def stop(self, tid):
        return remote.submit(dict(kind='stop', task=tid, version=self.row(tid)['version'], requestId='s'*32))

    def dead_group(self):
        process = subprocess.Popen(['true'], start_new_session=True)
        process.wait()
        return process.pid

    def live_group(self):
        process = subprocess.Popen(['sleep', '30'], start_new_session=True)
        self.addCleanup(process.wait); self.addCleanup(process.kill)
        return process.pid

    def leave_lingering(self, pgid):
        """A finished turn whose worker died while the agent's leftovers may still run."""
        tid = self.create()['task']; self.finish(tid)
        reply = self.row(tid)['reply']
        with remote.db() as c:
            c.execute('INSERT INTO leftovers VALUES(?,?,?)', (tid, pgid, reply))
        return tid

    def send(self, tid, prompt='继续'):
        return remote.submit(dict(kind='send', task=tid, version=self.row(tid)['version'], prompt=prompt, requestId='b'*32))

    def test_prompt_as_the_lingering_agent_exits_still_ends_its_group(self):
        tid = self.leave_lingering(1); self.send_as_worker(tid)
        process = subprocess.Popen(['sh', '-c', 'sleep 30 >/dev/null 2>&1 &'], start_new_session=True)
        process.wait()  # the agent itself is gone, its child is not
        self.assertTrue(remote.group_alive(process.pid))
        remote.linger(tid, process, ())
        self.assertFalse(remote.group_alive(process.pid))
        self.assertEqual(self.row(tid)['state'], 'queued')

    def send_as_worker(self, tid):
        with remote.task_lock(self.project, supervisor=True):
            return self.send(tid)

    def test_leftovers_without_the_lock_are_not_taken_for_gone(self):
        for action in ('none', 'stop'):
            with self.subTest(action):
                tid = self.leave_lingering(self.live_group())
                if action == 'stop':
                    self.stop(tid)
                remote.worker(tid, lambda _: self.fail('must not start'))
                self.assertEqual(self.row(tid)['state'], 'uncertain')
                remote.close_task(tid)
                with remote.db() as c:
                    c.execute('DELETE FROM commands')

    def test_no_prompt_is_accepted_or_lost_without_a_supervisor(self):
        tid = self.leave_lingering(self.live_group())
        with self.assertRaises(remote.Conflict):
            self.send(tid)
        self.assertIn('检查布局', self.row(tid)['reply'])  # the last reply stays
        self.send_as_worker(tid)  # accepted, then the worker dies
        remote.worker(tid, lambda _: self.fail('must not start'))
        self.assertEqual(self.row(tid)['state'], 'uncertain')
        self.assertRegex(self.row(tid)['reply'], '(?s)继续.*上一轮的回复.*检查布局')

    def test_database_of_an_earlier_build_still_works(self):
        with remote.db() as c:
            c.execute('CREATE TABLE lingering(task TEXT PRIMARY KEY)')
        tid = self.create()['task']; self.finish(tid)
        self.assertEqual(self.row(tid)['state'], 'idle')

    def test_stop_read_just_before_an_error_still_ends_the_group(self):
        tid = self.create()['task']
        pidfile = self.path / 'pid'
        code = ("import sys,subprocess,time\nsys.stdin.read()\n"
                "p=subprocess.Popen(['sleep','30'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
                f"open({str(pidfile)!r},'w').write(str(p.pid))\ntime.sleep(.5)")
        real, group = remote.terminate_group, []

        def fails_once(process):
            group.append(process)
            if len(group) == 1:
                process.wait()  # the agent leaves on its own, then the check breaks
                raise OSError('database is locked')
            return real(process)
        with patch.object(remote, 'terminate_group', fails_once):
            thread = self.start(tid, code)
            self.wait_for(lambda: pidfile.exists() and pidfile.read_text())
            self.stop(tid); thread.join(8)
        self.assertEqual(self.row(tid)['state'], 'stopped')
        self.wait_for(lambda: self.gone(int(pidfile.read_text())), 3)

    def test_concurrent_or_failing_limit_writes_do_not_cost_the_result(self):
        errors = []

        def write():
            try:
                for _ in range(50):
                    remote.save_claude_limit({'status': 'allowed'})
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=write) for _ in range(4)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertEqual((errors, remote.claude_limit()['status'], list(remote.root().glob('*.tmp'))), ([], 'allowed', []))
        with patch.object(remote.os, 'replace', side_effect=OSError):
            remote.save_claude_limit({'status': 'allowed'})

    def test_stop_ends_what_an_already_finished_agent_started(self):
        tid = self.create()['task']
        pidfile = self.path / 'pid'
        # The agent exits at once; its child holds none of its pipes. The stop lands before the turn is recorded.
        code = ("import sys,json,subprocess\nsys.stdin.read()\n"
                "p=subprocess.Popen(['sleep','30'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
                f"open({str(pidfile)!r},'w').write(str(p.pid))\n" + self.DONE)
        real, asked = remote.finish_readers, []

        def finish(readers, timeout):
            result = real(readers, timeout)
            if not asked:
                asked.append(self.stop(tid))
            return result
        with patch.object(remote, 'finish_readers', finish):
            remote.worker(tid, self.fake(code))
        self.assertEqual(self.row(tid)['state'], 'stopped')
        self.wait_for(lambda: self.gone(int(pidfile.read_text())), 3)

    def test_child_holding_output_after_the_agent_left_is_lingering(self):
        tid = self.create()['task']
        real = remote.finish_readers
        with patch.object(remote, 'finish_readers', lambda readers, timeout: real(readers, min(timeout, .5))):
            thread = self.start(tid, "import sys,json,subprocess\nsys.stdin.read()\nsubprocess.Popen(['sleep','30'])\n" + self.DONE)
            self.wait_for(lambda: self.row(tid)['state'] == 'idle')
            self.assertIn('后台进程', self.row(tid)['error'])
            self.assertEqual(self.stop(tid)['state'], 'accepted')
            thread.join(8)
        self.assertFalse(thread.is_alive())
        self.assertEqual((self.row(tid)['state'], self.row(tid)['error']), ('stopped', ''))  # and no stale note

    def test_agent_outliving_its_worker_is_reported_not_waited_for(self):
        tid = self.create()['task']
        with remote.task_lock(self.project, project=True), remote.task_lock(tid), \
                patch.object(remote.subprocess, 'Popen') as popen:
            with remote.task_lock(self.project, supervisor=True):
                remote.dispatch()
                self.assertEqual(self.row(tid)['state'], 'queued')  # a worker is looking after it
            clock = 1000  # whole seconds: a float would round the grace period
            with patch.object(remote.time, 'monotonic', side_effect=lambda: clock):
                remote.dispatch()
                clock += remote.ORPHAN_GRACE - 1
                remote.dispatch()
                self.assertEqual(self.row(tid)['state'], 'queued')  # Codex's helper lets go within seconds
                clock += 1
                remote.dispatch()
        popen.assert_not_called()
        self.assertEqual(self.row(tid)['state'], 'uncertain')
        with remote.db() as c:
            self.assertEqual(c.execute('SELECT state,prompt FROM commands').fetchone()[:], ('uncertain', ''))

    def test_lingering_mark_left_by_a_reboot_does_not_cost_a_prompt(self):
        tid = self.create()['task']; self.finish(tid)
        with remote.db() as c:
            c.execute('INSERT INTO leftovers VALUES(?,?,?)', (tid, self.dead_group(), ''))
            c.execute('UPDATE tasks SET error=? WHERE id=?', (remote.LINGER_NOTE, tid))
        with patch.object(remote.subprocess, 'Popen') as popen:
            remote.dispatch()
        popen.assert_called_once()
        remote.worker(tid, lambda _: self.fail('nothing to run'))
        row = self.row(tid)
        self.assertEqual((row['state'], row['error']), ('idle', ''))
        self.assertIn('检查布局', row['reply'])
        remote.submit(dict(kind='send', task=tid, version=row['version'], prompt='继续', requestId='b'*32))
        self.finish(tid)
        self.assertIn('继续', self.row(tid)['reply'])

    def test_failed_turn_ends_even_if_codex_stays(self):
        tid = self.create()['task']
        with patch.object(remote, 'LINGER_GRACE', .1):
            thread = self.start(tid, "import sys,json,time\nsys.stdin.read()\nprint(json.dumps({'type':'thread.started','thread_id':'s'}));print(json.dumps({'type':'turn.failed','error':{'message':'no'}}))\ntime.sleep(30)")
            self.wait_for(lambda: self.row(tid)['state'] == 'failed')
            self.assertEqual(self.row(tid)['session'], 's')
            self.stop(tid); thread.join(8)
        self.assertEqual(self.row(tid)['state'], 'stopped')

    def test_stop_works_while_the_agent_ignores_its_input(self):
        tid = remote.submit(dict(kind='create', project=self.project, agent='codex', prompt='长' * 6000, requestId='a'*32))['task']
        with patch.object(remote, 'where_note', return_value='x' * 300000):  # more than any pipe holds
            thread = self.start(tid, 'import time;time.sleep(30)')
            self.wait_for(lambda: self.row(tid)['state'] == 'running')
            time.sleep(.3); self.stop(tid); thread.join(8)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.row(tid)['state'], 'stopped')

    def test_malformed_event_does_not_hide_a_failure(self):
        tid = self.create()['task']
        remote.worker(tid, self.fake("import sys,json\nsys.stdin.read()\nfor e in ({'type':'thread.started','thread_id':'s'},{'type':'item.completed','item':{'type':'agent_message','text':'x'}},{'type':'item.started','item':{'type':[]}},{'type':'turn.failed','error':{'message':'no'}}): print(json.dumps(e))"))
        self.assertEqual(self.row(tid)['state'], 'failed')
        with patch.object(remote, 'parse_event', side_effect=TypeError):
            remote.submit(dict(kind='send', task=tid, version=self.row(tid)['version'], prompt='再来', requestId='b'*32))
            self.finish(tid)
        self.assertEqual(self.row(tid)['state'], 'failed')

    def test_result_with_thousands_of_short_strings_is_kept(self):
        line = json.dumps({'type': 'result', 'permission_denials': [{'tool_input': 'x' * 1000}] * 4300, 'is_error': False,
                           'session_id': '01a2a703-0c1c-7230-8a97-207608188d8f', 'result': 'done'}).encode() + b'\n'
        self.assertGreater(len(line), remote.EVENT_LIMIT)
        stream = io.BytesIO(line)
        event = json.loads(remote.compact_event(stream.readline(remote.EVENT_LIMIT + 1), stream))
        self.assertEqual(remote.parse_event('claude', event), ('01a2a703-0c1c-7230-8a97-207608188d8f', 'done', ''))

    def test_sub_agent_text_is_not_progress(self):
        event = {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'private'}]}}
        for mark in ({'parent_tool_use_id': 't'}, {'isSidechain': True}):
            self.assertEqual(remote.progress_event('claude', {**event, **mark}), '')

    def test_progress_is_visible_before_process_finishes(self):
        tid = self.create()['task']
        code = "import sys,json,time; sys.stdin.read(); print(json.dumps({'type':'thread.started','thread_id':'s'})); print(json.dumps({'type':'item.started','item':{'type':'command_execution','command':'secret'}})); time.sleep(3); print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'完成'}}))"
        thread = threading.Thread(target=remote.worker, args=(tid, self.fake(code)))
        thread.start()
        self.addCleanup(lambda: thread.join(6))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            snap = remote.snapshot()['tasks'][0]
            if snap['event_at'] and snap['heartbeat']:
                break
            time.sleep(.03)
        self.assertTrue(thread.is_alive())
        self.assertEqual(snap['state'], 'running')
        self.assertEqual(snap['progress'], '正在执行：命令')
        self.assertNotIn('secret', snap['progress'])
        self.assertGreaterEqual(snap['heartbeat'], snap['started'])
        version = snap['version']
        time.sleep(.1)
        self.assertEqual(self.row(tid)['version'], version)  # heartbeats do not invalidate commands
        thread.join(6)
        self.assertEqual(self.row(tid)['state'], 'idle')
        remote.submit(dict(kind='send', task=tid, version=self.row(tid)['version'], prompt='下一轮', requestId='b'*32))
        self.assertIsNone(remote.snapshot()['tasks'][0]['progress'])

    def test_progress_only_exposes_public_activity(self):
        self.assertEqual(remote.progress_event('codex', {'type':'item.completed','item':{'type':'reasoning','text':'private'}}), '')
        self.assertEqual(remote.progress_event('claude', {'type':'assistant','message':{'content':[{'type':'thinking','thinking':'private'}]}}), '')
        self.assertEqual(remote.progress_event('claude', {'type':'assistant','message':{'content':[{'type':'tool_use','name':'Read','input':{'path':'private'}}]}}), '正在执行：读取文件')
        self.assertEqual(remote.progress_event('claude', {'type':'user','message':{'content':[{'type':'tool_result','content':'private'}]}}), '工具已返回，等待 Agent 继续')
        self.assertEqual(remote.progress_event('claude', {'type':'assistant','message':{'content':[{'type':'text','text':'正在检查布局'}]}}), '正在检查布局')

    def test_new_projects_only_under_the_local_root(self):
        with self.assertRaises(ValueError):  # off until set on this machine
            remote.create_project('app')
        self.assertFalse(remote.snapshot()['canCreateProjects'])
        base = self.path / 'Developer'
        base.mkdir()
        with self.assertRaises(ValueError):
            remote.set_project_root(Path.home())
        remote.set_project_root(base)
        snap = remote.snapshot()
        self.assertTrue(snap['canCreateProjects'])
        self.assertNotIn(str(base), json.dumps(snap))  # the browser never learns the path
        pid = remote.create_project('my-app_2')
        self.assertTrue((base / 'my-app_2' / '.git').is_dir())
        self.assertIn({'id': pid, 'name': 'my-app_2'}, remote.snapshot()['projects'])
        self.assertEqual(remote.create_project('my-app_2'), pid)  # a retried request
        for bad in ('../x', 'a/b', '.hidden', '-x', '', 'x' * 65, '中文', 'a b', None):
            with self.assertRaises(ValueError):
                remote.create_project(bad)
        (base / 'existing').mkdir()
        with self.assertRaises(remote.Conflict):  # never adopts a folder it didn't make
            remote.create_project('existing')
        self.assertEqual(sorted(p.name for p in base.iterdir()), ['existing', 'my-app_2'])
        remote.set_project_root(None)
        self.assertFalse(remote.snapshot()['canCreateProjects'])

    def test_limits_are_the_last_reported_ones(self):
        self.assertEqual(remote.snapshot()['limits'], {'claude': None, 'codex': None})
        codex = self.path / 'codex' / 'sessions' / '2026' / '12' / '06'
        codex.mkdir(parents=True)
        rate = {'primary': {'used_percent': 23.0, 'window_minutes': 300, 'resets_at': 1795529825},
                'secondary': {'used_percent': 16.0, 'window_minutes': 10080, 'resets_at': 1795906655}, 'plan_type': 'plus'}
        (codex / 'rollout-a.jsonl').write_text(
            json.dumps({'type': 'event_msg', 'payload': {'type': 'token_count', 'rate_limits': rate}}) + '\n'
            + json.dumps({'type': 'event_msg', 'payload': {'type': 'token_count', 'rate_limits': {'primary': None}}}) + '\n')
        tid = self.create()['task']
        with remote.db() as c:
            c.execute("UPDATE tasks SET agent='claude' WHERE id=?", (tid,))
        info = {'status': 'allowed', 'resetsAt': 1796629200, 'rateLimitType': 'five_hour', 'overageStatus': 'rejected', 'x': [1]}
        remote.worker(tid, self.fake("import sys,json; sys.stdin.read(); print(json.dumps({'type':'rate_limit_event','rate_limit_info':%r})); print(json.dumps({'type':'result','session_id':'s','result':'好'}))" % info))
        limits = remote.snapshot()['limits']
        self.assertEqual(limits['codex']['primary']['used_percent'], 23.0)  # the last line with numbers, not the empty one
        self.assertEqual(limits['codex']['secondary']['window_minutes'], 10080)
        self.assertEqual({k for k in limits['claude'] if k != 'at'}, {'status', 'resetsAt', 'rateLimitType'})  # known fields only

    def test_agent_is_told_which_machine_it_is_on(self):
        tid = self.create()['task']
        with patch.object(remote.socket, 'gethostname', return_value='Test-mini.local'), \
                patch.object(remote.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '100.1.2.3\n', '')):
            remote.worker(tid, self.fake("import sys,json; p=sys.stdin.read(); print(json.dumps({'type':'thread.started','thread_id':'s'})); print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':p}}))"))
        reply = self.row(tid)['reply']
        self.assertTrue(reply.startswith('[wherewasi 面板]'))
        self.assertIn('Test-mini.local / 100.1.2.3', reply)
        self.assertTrue(reply.endswith('检查布局'))  # the prompt itself follows, unchanged
        self.assertEqual(self.row(tid)['title'], '检查布局')  # and the task title doesn't carry the note

    def test_codex_usage_limit_refusal_wins_over_old_numbers(self):
        limit = "You've hit your usage limit. Upgrade to Pro, or try again at Dec 7th, 2026 12:18 AM."
        remote.parse_event('codex', {'type': 'error', 'message': limit})
        status = remote.snapshot()['limits']['codex']
        self.assertTrue(status['blocked']); self.assertEqual(status['until'], 'Dec 7th, 2026 12:18 AM')

    FAKE_APP_SERVER = (
        "import sys,json\n"
        "for line in sys.stdin:\n"
        "    m=json.loads(line)\n"
        "    if m.get('id')==1: print(json.dumps({'id':1,'result':{}}),flush=True)\n"
        "    if m.get('id')==2: print(json.dumps({'id':2,'result':{'rateLimits':{"
        "'primary':{'usedPercent':0,'windowDurationMins':300,'resetsAt':4102444800},"
        "'secondary':{'usedPercent':16,'windowDurationMins':10080,'resetsAt':4102444800}}}}),flush=True)\n")

    def test_codex_live_reading_wins_over_an_old_block(self):
        remote.parse_event('codex', {'type': 'error', 'message': "You've hit your usage limit. Try again at 9 AM."})
        self.assertTrue(remote.snapshot()['limits']['codex']['blocked'])  # live reading is off here
        with patch.object(remote, 'CODEX_APP_SERVER', [sys.executable, '-c', self.FAKE_APP_SERVER]):
            remote.refresh_codex_live().join(15)
            status = remote.codex_status()
        self.assertNotIn('blocked', status)
        self.assertEqual(status['primary'], {'used_percent': 0, 'window_minutes': 300, 'resets_at': 4102444800})
        self.assertEqual(status['secondary']['used_percent'], 16)
        self.assertAlmostEqual(status['at'], time.time(), delta=30)

    def test_codex_live_reading_at_most_once_a_minute(self):
        with patch.object(remote, 'CODEX_APP_SERVER', [sys.executable, '-c', self.FAKE_APP_SERVER]):
            first = remote.refresh_codex_live()
            self.assertIsNotNone(first)
            for _ in range(5):
                self.assertIsNone(remote.refresh_codex_live())
            first.join(15)

    def test_codex_live_reading_failures_are_quiet(self):
        for argv in (['/nonexistent/codex', 'app-server'], [sys.executable, '-c', 'import sys; sys.exit(3)'],
                     [sys.executable, '-c', 'print("not json"); print("{}")']):
            with patch.object(remote, 'CODEX_APP_SERVER', argv):
                self.assertIsNone(remote.read_codex_live())
        with patch.object(remote, 'CODEX_APP_SERVER', [sys.executable, '-c', 'import time; time.sleep(60)']):
            started = time.time()
            self.assertIsNone(remote.read_codex_live(timeout=1))
            self.assertLess(time.time() - started, 10)
        with patch.multiple(remote, CODEX_APP_SERVER=[sys.executable, '-c', 'import time; time.sleep(60)'],
                            CODEX_LIVE_TIMEOUT=1):
            started = time.time(); remote._codex_live_started = 0.0
            remote.snapshot()  # the request never waits for Codex
            self.assertLess(time.time() - started, 5)
            remote._codex_live_thread.join(30)  # done before the real `codex` is back in place
            self.assertFalse(remote._codex_live_thread.is_alive())

    def test_codex_live_timeout_kills_a_wrappers_children(self):
        wrapper = ('import subprocess,sys,time; subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"]);'
                   'time.sleep(60)')  # the child inherits stdout
        with patch.object(remote, 'CODEX_APP_SERVER', [sys.executable, '-c', wrapper]):
            started = time.time()
            self.assertIsNone(remote.read_codex_live(timeout=1))
            self.assertLess(time.time() - started, 10)

    def test_codex_windows_without_a_usable_percent_are_dropped(self):
        self.assertEqual(remote.codex_windows({'primary': {'usedPercent': True, 'resetsAt': 9},
                                               'secondary': {'resetsAt': 9}}, 'usedPercent', 'x', 'resetsAt'), {})
        (remote.root() / 'codex-live.json').write_text(json.dumps({'primary': {'used_percent': 5, 'secret': 1},
                                                                   'at': 'later', 'extra': 1}))
        self.assertIsNone(remote.codex_status())  # a broken cache is ignored, not an error
        (remote.root() / 'codex-live.json').write_text(json.dumps({'primary': {'used_percent': 5, 'secret': 1},
                                                                   'at': 50, 'extra': 1}))
        self.assertEqual(remote.codex_status(), {'primary': {'used_percent': 5}, 'at': 50})

    def test_codex_live_deadline_holds_when_a_child_escapes_the_group(self):
        wrapper = ('import subprocess,sys,time; subprocess.Popen([sys.executable,"-c","import time; time.sleep(8)"],'
                   'start_new_session=True); time.sleep(60)')
        with patch.object(remote, 'CODEX_APP_SERVER', [sys.executable, '-c', wrapper]):
            started = time.time()
            self.assertIsNone(remote.read_codex_live(timeout=1))
            self.assertLess(time.time() - started, 5)

    def test_codex_live_asks_only_after_initialize_answers(self):
        strict = ("import sys,json\nready=False\n"
                  "for line in sys.stdin:\n"
                  "    m=json.loads(line)\n"
                  "    if m.get('id')==1: print(json.dumps({'id':1,'result':{}}),flush=True); continue\n"
                  "    if m.get('method')=='initialized': ready=True; continue\n"
                  "    if m.get('id')==2 and ready: print(json.dumps({'id':2,'result':{'rateLimits':{'primary':"
                  "{'usedPercent':7}}}}),flush=True)\n")
        with patch.object(remote, 'CODEX_APP_SERVER', [sys.executable, '-c', strict]):
            self.assertEqual(remote.read_codex_live(timeout=10)['primary'], {'used_percent': 7})
        refuse = "import sys,json\nfor line in sys.stdin: print(json.dumps({'id':1,'error':{'message':'no'}}),flush=True)\n"
        with patch.object(remote, 'CODEX_APP_SERVER', [sys.executable, '-c', refuse]):
            self.assertIsNone(remote.read_codex_live(timeout=5))

    def test_codex_numbers_must_be_finite_percentages(self):
        for bad in (float('nan'), float('inf'), -20, 120):
            self.assertEqual(remote.codex_windows({'primary': {'used_percent': bad}}), {})
        (remote.root() / 'codex-live.json').write_text('{"primary": {"used_percent": 5}, "at": NaN}')
        self.assertIsNone(remote.codex_status())
        json.dumps(remote.snapshot(), allow_nan=False)  # the panel's JSON stays valid

    def test_codex_log_numbers_newest_across_sessions(self):
        day = self.path / 'codex' / 'sessions' / '2026' / '12' / '07'
        day.mkdir(parents=True)
        line = lambda stamp, used: json.dumps({'timestamp': stamp, 'payload': {'rate_limits': {'primary': {'used_percent': used}}}})
        (day / 'b.jsonl').write_text(line('2026-12-07T10:00:00Z', 5) + '\n')
        (day / 'a.jsonl').write_text(line('2026-12-07T08:00:00Z', 92) + '\n{"timestamp":"2026-12-07T11:00:00Z"}\n')
        os.utime(day / 'b.jsonl', (1, 1))  # a.jsonl changed last, but b.jsonl has the newer numbers
        self.assertEqual(remote.codex_limit()['primary']['used_percent'], 5)

    def test_codex_log_numbers_are_dated_by_their_line_not_the_file(self):
        log = self.path / 'codex' / 'sessions' / '2026' / '12' / '07' / 'r.jsonl'
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps({'timestamp': '2026-12-07T08:00:00.000Z', 'payload': {'rate_limits': {
            'primary': {'used_percent': 92, 'resets_at': 1}}}}) + '\n' + json.dumps({'timestamp': 'x', 'payload': {}}) + '\n')
        status = remote.codex_limit()
        self.assertEqual(status['primary']['used_percent'], 92)
        self.assertAlmostEqual(status['at'], 1796630400, delta=1)

    def test_codex_failure_says_why(self):
        limit = "You've hit your usage limit. Try again at Dec 7th, 2026 12:18 AM."
        self.assertIn('Dec 7th', remote.parse_event('codex', {'type': 'error', 'message': limit})[2])
        self.assertIn('usage limit', remote.parse_event('codex', {'type': 'turn.failed', 'error': {'message': limit}})[2])
        self.assertTrue(remote.parse_event('codex', {'type': 'turn.failed'})[2])  # no message: the generic one

    def test_invalid_requests(self):
        for value in ([],{},dict(kind='create',requestId='x'*32,project='/tmp',agent='shell',prompt='rm')):
            with self.assertRaises(ValueError):remote.submit(value)

    def test_http_auth_origin_and_asset(self):
        server=remote.ThreadingHTTPServer(('127.0.0.1',0),remote.Handler)
        server.origin=f'http://127.0.0.1:{server.server_port}';server.secret='test-secret'
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        def request(method,path,headers=None,body=None):
            conn=HTTPConnection('127.0.0.1',server.server_port)
            conn.request(method,path,body=body,headers=headers or {});response=conn.getresponse();out=(response.status,response.read());conn.close();return out
        self.assertEqual(request('GET','/')[0],200)
        self.assertEqual(request('GET','/api/snapshot')[0],401)
        auth={'Authorization':'Bearer test-secret'}
        self.assertEqual(request('GET','/api/snapshot',auth)[0],200)
        self.assertEqual(request('GET','/api/snapshot',dict(auth,Origin='https://evil.test'))[0],403)
        self.assertEqual(request('GET','/',{'Host':'evil.test'})[0],403)
        self.assertEqual(request('POST','/api/command',auth,'[]')[0],400)
        self.assertEqual(request('POST','/api/project',{},json.dumps({'name':'x'}))[0],401)
        self.assertEqual(request('POST','/api/project',auth,json.dumps({'name':'x'}))[0],400)  # off: no root set here
        payload=dict(kind='create',project=self.project,agent='codex',prompt='测试',requestId='a'*32)
        self.assertEqual(request('POST','/api/command',auth,json.dumps(payload))[0],200)
        snapshot=json.loads(request('GET','/api/snapshot',auth)[1])
        self.assertNotIn('path',snapshot['projects'][0]);self.assertEqual(len(snapshot['tasks']),1)
