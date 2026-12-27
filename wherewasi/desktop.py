"""Local JSON bridge for the optional macOS window. No server or model calls."""
import json
import os
import sys

from . import cli, focus, limits, semantics, store, local_reply
from .text import strip_wrappers, trunc


def return_target(sess):
    """Conservative capability, not a promise that OS automation will succeed."""
    term = sess.get('term') or {}
    if sess.get('app') in focus.APPS:
        return True, f"在 {focus.APPS[sess['app']][0]} 中打开"  # the app keeps the conversation after its process ends
    if cli.live_status(sess) == 'ended':
        return False, '会话已结束'
    if term.get('tmux_pane'):
        return (True, '返回 tmux 会话') if focus.tmux_pane_alive(term) else (False, '原 tmux pane 已关闭')
    if term.get('iterm'):
        return True, '返回 iTerm 会话'
    if term.get('tty') and term.get('program') in ('Apple_Terminal', 'iTerm.app'):
        return (True, '返回终端会话') if os.path.exists(term['tty']) else (False, '原终端已关闭')
    if term.get('wezterm_pane') and focus._which('wezterm'):
        return True, '返回 WezTerm 会话'
    if term.get('kitty_window') and focus._which('kitty'):
        return True, '尝试返回 kitty 会话'
    return False, '未记录可定位的终端；请手动返回原会话'


AGENT_LABELS = {'claude': 'Claude Code', 'codex': 'Codex'}


def agent_label(sess):
    """Where the conversation is, as you would name it."""
    if sess.get('app') in focus.APPS:
        return focus.APPS[sess['app']][0] + ' app'
    return AGENT_LABELS.get(sess.get('agent'), sess.get('agent') or '?')


def messages(sess):
    """The saved conversation as turns: what you said, then the agent's last reply to it. Oldest first."""
    turns = []
    for m in sess.get('recent') or []:
        text = strip_wrappers(m.get('text')) if m.get('role') == 'user' else semantics.readable_reply(m.get('text'))
        if m.get('role') not in ('user', 'assistant') or not text:
            continue
        if m['role'] == 'assistant' and turns and turns[-1]['role'] == 'assistant':
            turns.pop()  # an earlier remark in the same turn
        turns.append(dict(role=m['role'], text=text))
    asked = strip_wrappers(sess.get('last_user'))
    said = next((t['text'] for t in reversed(turns) if t['role'] == 'user'), '')
    saved = sess.get('card_turn') == sess.get('turn')  # the saved conversation includes the latest turn
    if asked and not saved and (sess.get('status') == 'working' or trunc(said, 300) != asked):
        turns.append(dict(role='user', text=asked))
    return turns


def snapshot(show_all=False):
    sessions = store.load_sessions()
    hidden = sum(bool(semantics.auxiliary_reason(s)) for s in sessions.values())
    cards = []
    for state, sess in cli.inbox(show_all):
        view = cli.card_view(state, sess)
        can_return, return_reason = return_target(sess)
        progress, source = semantics.progress(sess, state)
        cards.append(dict(replyBlock=local_reply.unavailable(sess, state), id=sess['key'], turn=sess.get('turn', 0), title=semantics.task_title(sess), project=view['project'],
                          agent=view['agent'], status=state, time=view['ago'], progress=progress,
                          progressLabel='最近回复（节选）' if source == 'reply' else '已有进展',
                          reply='' if semantics.unanswered(sess, state) else
                          semantics.readable_reply(semantics.latest_reply(sess.get('recent'))),
                          action=view['decide'], hasAction=view['has_action'], options=view['options'],
                          cwd=view['cwd'], source=view['source'], note=view['note'],
                          auxiliary=semantics.auxiliary_reason(sess),
                          agentLabel=agent_label(sess), messages=messages(sess),
                          terminalID=(sess.get('term') or {}).get('wherewasi'),
                          canReturn=can_return, returnReason=return_reason))
    return dict(cards=cards, hidden=hidden)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ['snapshot']:
        result = snapshot('--all' in args)
    elif args[:1] == ['limits']:
        result = limits.snapshot(live='--cached' not in args)
    elif args == ['claude-status']:  # Claude Code's status line command: prints nothing, so no line is shown
        try:
            limits.save_claude(json.load(sys.stdin))
        except (ValueError, OSError):
            pass
        return
    elif args == ['reply']:
        try:
            request = json.load(sys.stdin)
            result = local_reply.send(request['id'], request['turn'], request['prompt'])
        except (ValueError, OSError, KeyError, TypeError) as error:
            result = dict(ok=False, message=str(error) if isinstance(error, ValueError) else '发送失败，请检查原会话。')
    elif len(args) == 2 and args[0] == 'focus':
        sess = store.get_session(args[1])
        allowed, reason = return_target(sess) if sess else (False, '会话不存在')
        ok, message = focus.focus(sess) if allowed else (False, reason)
        result = dict(ok=ok, message=message)
    else:
        result = dict(error='Expected snapshot [--all] or focus SESSION_KEY')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
