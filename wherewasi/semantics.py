"""Shared, conservative session meaning for CLI, both panels, and notifications.

No I/O, model calls or additional transcript collection.
"""
import os
import re

from .text import has_cjk, find_question, find_options, strip_md, strip_wrappers, trunc, recap_parts

# Claude Code notification types that always mean you have something to do.
ACTION_NOTICES = {"permission_prompt": ("请在会话中批准或拒绝授权请求", "Approve or deny the permission request"),
                  "elicitation_dialog": ("请在会话中提供所需输入", "Provide the input the agent asked for")}

LABEL = {"needs_you": "需处理", "idle": "有新回复", "working": "进行中", "ended": "会话结束"}
GROUPS = (("需要你处理", ("needs_you",)), ("可查看", ("idle",)),
          ("进行中", ("working",)), ("会话已结束", ("ended",)))


def is_zh(sess) -> bool:
    """Card wording follows the language you use with the agent. WWI_LANG / `lang` is only for wherewasi's
    own words (i18n), never the card's."""
    card = sess.get("card") or {}
    return has_cjk(" ".join(str(v) for v in card.values()) + (sess.get("goal") or "") + (sess.get("last_user") or ""))


def brief(text, limit=100):
    """One sentence rather than a flattened paragraph, bounded even without punctuation."""
    line = next((strip_md(x).strip() for x in (readable_reply(text) or "").splitlines() if x.strip()), "")
    return trunc(re.split(r"(?<=[。！？!?])\s*|(?<=\.)\s+", line, maxsplit=1)[0], limit)


def latest_reply(recent):
    tail = []
    for m in recent or []:
        if m.get("role") == "user":
            tail = []
        elif m.get("role") == "assistant":
            tail.append(m.get("text") or "")
    return tail[-1] if tail else ""


def grounded_card(card, recent):
    """Model wording cannot invent a pending action. Use the source request verbatim.

    Uncertain/free-form questions deliberately remain new replies. The model may
    improve progress summaries but cannot independently promote session status.
    """
    card = dict(card or {})
    reply = latest_reply(recent)
    question, index = find_question(reply)
    card.update(decide=question, options=find_options(reply, index) if question else [])
    if question and brief(card.get("done")) == brief(question):
        card["done"] = ""
    return card


def current_card(sess):
    card = sess.get("card") or {}
    if sess.get("card_turn", sess.get("turn", 0)) != sess.get("turn", 0):
        return {}
    return card


def action(sess):
    if sess.get("status") in ("working", "ended"):
        return "", []
    reason = sess.get("waiting_reason") or ""
    kind = sess.get("waiting_kind")
    if kind in ACTION_NOTICES:
        return brief(reason) or ACTION_NOTICES[kind][0 if is_zh(sess) else 1], []
    request, _ = find_question(reason)
    if request:
        return request, []
    if sess.get("card_turn", sess.get("turn", 0)) != sess.get("turn", 0):
        return "", []  # the card is from an earlier turn: it can't say what you owe now
    card = current_card(sess)
    if "recent" in sess:
        card = grounded_card(card, sess["recent"])
        return card.get("decide", ""), card.get("options", [])
    request, _ = find_question(card.get("decide") or "")
    return request, card.get("options", []) if request else []


def status(sess):
    state = sess.get("status", "idle")
    if state in ("working", "ended"):
        return state
    return "needs_you" if action(sess)[0] else "idle"


def task_title(sess):
    # Prefer the latest user request; the original goal is only a fallback.
    recent_user = next((m.get("text") for m in reversed(sess.get("recent") or [])
                        if m.get("role") == "user" and m.get("text")), "")
    for candidate in (sess.get("last_user"), recent_user, current_card(sess).get("goal"), sess.get("goal")):
        candidate = strip_wrappers(candidate or "")
        if not candidate or candidate.startswith(("Write a brief catch-up for a user returning to this task.",
                                                  "You are a helpful assistant.", "你是代码审查者，只读，不改代码。")):
            continue
        return brief(candidate, 72)
    reply = readable_reply(latest_reply(sess.get("recent")))
    recap, _ = recap_parts(reply)
    title = re.split(r"[，；;]", recap or reply, maxsplit=1)[0]
    title = re.sub(r"^当前正(?:在)?", "", title)
    return brief(title or ("未命名任务" if is_zh(sess) else "Untitled task"), 48)


def unanswered(sess, state):
    """The turn stopped without a reply: what's saved is the reply to an earlier one."""
    recent = sess.get("recent") or [{}]
    return state == "idle" and (sess.get("status") == "working" or recent[-1].get("role") == "user")


def progress(sess, state):
    if state == "working":
        return ("正在处理最近任务" if is_zh(sess) else "Working on the latest task"), "progress"
    if unanswered(sess, state):
        return ("这一轮没有回复，可能中途停了" if is_zh(sess) else "No reply this turn; it may have been cancelled"), "progress"
    card = current_card(sess)
    recap, _ = recap_parts(latest_reply(sess.get("recent")))
    if recap:
        return trunc(recap, 240), "progress"
    done = brief(card.get("done"), 180)
    ask = action(sess)[0]
    if done and done != brief(ask, 180):
        reported = re.match(r"^(?:已|完成|修复了|新增了|测试|Updated|Implemented|Fixed|Added|Tests? passed|I (?:updated|fixed|implemented))", done, re.I)
        return done, "reply" if sess.get("card_source") == "heuristic" and not reported else "progress"
    reply = latest_reply(sess.get("recent"))
    if reply and brief(reply, 180) != brief(ask, 180):
        return brief(reply, 180), "reply"
    return ("暂无可用进展摘要" if is_zh(sess) else "No progress summary yet"), "progress"


def auxiliary_reason(sess):
    """Hide only recognized generated helper sessions, never all headless agents.

    Classification is reversible (show-all includes them) and uses existing data.
    A generic assistant prompt alone is insufficient: require helper-shaped output.
    """
    prompt = (sess.get('goal') or sess.get('last_user') or '').strip()
    if prompt.startswith('Write a brief catch-up for a user returning to this task.'):
        reply = readable_reply(latest_reply(sess.get('recent')))
        return '' if len(reply.strip()) > 20 else '空的自动摘要'
    if prompt.startswith('You are a helpful assistant.'):
        data = structured_reply(latest_reply(sess.get('recent')))
        if data and set(data) <= {'title', 'description'} and 'title' in data:
            return '自动生成的会话标题'
    return ''


def structured_reply(value):
    import json
    try:
        parsed = json.loads((value or '').strip())
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, TypeError):
        return None


def readable_reply(value):
    """Unwrap known textual output, without turning arbitrary JSON into a task."""
    data = structured_reply(value)
    if data is None:
        return value
    for field in ('summary', 'description', 'message'):
        if isinstance(data.get(field), str):
            return data[field]
    return '返回了结构化结果，请在原会话查看'
