"""Reading agent transcripts and building a card without any model."""
from __future__ import annotations

import json
import os
import re
import unicodedata
from collections import deque
from datetime import datetime

MAX_RECENT_CHARS = 12000

_SKIP_USER_PREFIXES = (
    "<command-",
    "<local-command",
    "<system-reminder",
    "Caveat:",
    "[Request interrupted",
)


def trunc(s: str, n: int) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def strip_md(s: str) -> str:
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    return re.sub(r"[*_`#>]+", "", s).strip()


# Tags the agents wrap around text. Those in _UNWRAP hold what the user wrote or pasted: keep the body.
# Any other <snake_case> or <kebab-case> block is context the agent added (Codex's <environment_context>,
# Claude Code's <system-reminder>, ...): drop it with its body.
_UNWRAP = ("pasted_content", "pasted-content", "pasted_text", "user_query", "user_message")
_WRAPPER = r"[a-zA-Z]+(?:[_-][a-zA-Z0-9]+)+"
_BLOCK = re.compile(rf"<({_WRAPPER})(?:\s[^<>]*)?>(.*?)</\1(?:\s[^<>]*)?>", re.S)  # Claude Code puts the id on both tags
_LONE_OPEN = re.compile(rf"<(?:{'|'.join(_UNWRAP)})(?:\s[^<>]*)?>\s*")
_LONE_CLOSE = re.compile(rf"\s*</(?:{'|'.join(_UNWRAP)})(?:\s[^<>]*)?>")
PASTE_MARK = "[pasted] "
LONG_PASTE = 200


# Codex Desktop puts a list of attachments before what you typed.
_ATTACHMENTS = re.compile(r"\A\s*# Files (?:mentioned|pasted|attached)[^\n]*:\n.*?^## My request[^\n]*:[ \t]*\n(?=.*\S)", re.S | re.M)


def strip_wrappers(s: str) -> str:
    """Take the agents' wrapper tags out of a user message, keeping what the user actually wrote or pasted.

    A long paste is marked "[pasted] " so a truncated line still says where it came from."""

    def repl(m):
        name, body = m.group(1), m.group(2).strip()
        if name not in _UNWRAP:
            return ""
        body = strip_wrappers(body)
        return PASTE_MARK + body if len(body) > LONG_PASTE and not body.startswith(PASTE_MARK) else body

    s = _ATTACHMENTS.sub("", s or "", count=1)
    s = _BLOCK.sub(repl, s)
    # a paste whose closing tag an earlier truncation cut off
    s = _LONE_OPEN.sub(lambda m: PASTE_MARK if len(s) - m.end() > LONG_PASTE else "", s)
    s = _LONE_CLOSE.sub("", s)
    return s.strip()


strip_codex_context = strip_wrappers  # the old name


def _blocks(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def _tool_label(block: dict) -> str:
    name = block.get("name", "tool")
    inp = block.get("input") or {}
    detail = ""
    if isinstance(inp, dict):
        for k in ("file_path", "path", "command", "pattern", "url", "description"):
            if inp.get(k):
                detail = str(inp[k])
                break
    return trunc(f"[{name}] {detail}".strip(), 120)


def read_claude_transcript(path: str, keep: int = 40):
    """Return (first_user_text, recent_messages) from a Claude Code transcript JSONL.

    recent_messages is a list of {"role": user|assistant|tool, "text": str}.
    """
    first_user = ""
    recent = deque(maxlen=keep)
    if not path or not os.path.exists(path):
        return first_user, []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except Exception:
                continue
            if entry.get("isMeta") or entry.get("isSidechain"):
                continue
            etype = entry.get("type")
            msg = entry.get("message") or {}
            if etype == "user":
                texts = [b.get("text", "") for b in _blocks(msg.get("content")) if b.get("type") == "text"]
                text = "\n".join(t for t in texts if t).strip()
                if not text or text.startswith(_SKIP_USER_PREFIXES):
                    continue
                text = strip_wrappers(text)
                if not text:
                    continue
                if unicodedata.normalize("NFKC", text[:2]) == "++":  # an idea for wherewasi, not for the agent
                    continue
                if not first_user:
                    first_user = text
                recent.append({"role": "user", "text": text})
            elif etype == "assistant":
                for b in _blocks(msg.get("content")):
                    if b.get("type") == "text" and b.get("text", "").strip():
                        recent.append({"role": "assistant", "text": b["text"].strip()})
                    elif b.get("type") == "tool_use":
                        recent.append({"role": "tool", "text": _tool_label(b)})
    return first_user, cap_recent(list(recent))


def read_codex_rollout(path: str, keep: int = 40):
    """(first_user_text, recent_messages, time of the last answer) from a Codex rollout.

    Only what you typed and the final answers: a turn's running commentary is not its reply."""
    first_user, answered_at = "", 0.0
    recent = deque(maxlen=keep)
    try:
        f = open(path, encoding="utf-8", errors="replace")
    except (OSError, TypeError):
        return first_user, [], answered_at
    with f:
        for line in _lines(f):
            if '"message"' not in line:  # most of a rollout is tool output: don't parse it
                continue
            try:
                entry = json.loads(line)
                item = entry.get("payload") or {}
                if entry.get("type") != "response_item" or item.get("type") != "message":
                    continue
                role = item.get("role")
                texts = [b.get("text") or "" for b in _blocks(item.get("content"))
                         if b.get("type") in ("input_text", "output_text", "text")]
            except Exception:
                continue
            if role == "user":
                text = strip_wrappers("\n".join(t for t in texts if not re.match(r"\s*</?image\b", t)))
                if not text or text.startswith("# AGENTS.md instructions"):
                    continue
                first_user = first_user or text
                recent.append({"role": "user", "text": text})
            elif role == "assistant" and item.get("phase") != "commentary":
                text = "\n".join(texts).strip()
                if text:
                    recent.append({"role": "assistant", "text": text})
                    answered_at = _timestamp(entry)
    return first_user, cap_recent(list(recent)), answered_at


def _lines(f):
    """The file's lines, as far as it can be read."""
    try:
        yield from f
    except OSError:
        return


def _timestamp(entry: dict) -> float:
    try:
        return datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, AttributeError, TypeError):
        return 0.0


def codex_turn_ended(path: str, since: float) -> bool:
    """Did the thread's latest turn finish or get cancelled after `since`? Codex runs no hook for a cancelled turn."""
    window = 256 * 1024
    try:
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            while True:  # the turn's start is in the log too, so this stops within the latest turn
                f.seek(max(0, size - window))
                for line in reversed(f.read(window).decode("utf-8", "replace").splitlines()):
                    if '"event_msg"' not in line:
                        continue
                    try:
                        entry = json.loads(line)
                        kind = (entry.get("payload") or {}).get("type")
                    except (ValueError, AttributeError):
                        continue
                    if kind in ("task_started", "turn_aborted", "task_complete"):
                        return kind != "task_started" and _timestamp(entry) > since
                if window >= size:
                    return False
                window *= 4
    except OSError:
        return False


def cap_recent(recent, limit: int = MAX_RECENT_CHARS):
    """Keep the newest messages that fit in limit characters."""
    out, total = [], 0
    for m in reversed(recent):
        text = m["text"]
        if len(text) > 3000:
            text = text[:1500] + "\n…\n" + text[-1500:]
        if total + len(text) > limit and out:
            break
        out.append({"role": m["role"], "text": text})
        total += len(text)
    return list(reversed(out))


# Recognize a request with an action and an addressee/choice, never a bare
# question mark or a mention of "needs you" inside a completion statement.
_REQUEST = re.compile(
    r"^(?:请(?:你)?(?:选择|确认|提供|输入|授权|批准|允许|告诉我)|"
    r"需要你(?:选择|确认|提供|输入|授权|批准)|"
    r"(?:下一步)?(?:要不要|是否要|你想|你希望|你更倾向|你选|选哪|(?:那)?先改哪个)|"
    r"(?:please\s+)?(?:choose|select|confirm|provide|enter|approve|authorize)\b|"
    r"(?:can|could|would) you (?:please )?(?:choose|select|confirm|provide|enter|approve|authorize)\b|"
    r"(?:should I|shall I|do you want me to|would you like me to)\b|"
    r"(?:Claude|Codex) needs your permission to\b)", re.I)


_OPTION = re.compile(r"^\s*(?:[-*•]|\d+[.)、]|[A-Da-d][.)、])\s+(.+)$")


def recap_parts(value):
    """Display a useful recap, excluding its UI footer; separate the explicit next step."""
    value = (value or "").strip()
    try:
        data = json.loads(value)
        if isinstance(data, dict) and isinstance(data.get("summary"), str):
            value = data["summary"]
    except (ValueError, TypeError):
        pass
    if not re.match(r"^recap\s*[:：]", value, re.I) and "下一步：" not in value and "Next step:" not in value:
        return "", ""
    value = re.sub(r"^recap\s*[:：]\s*", "", value, flags=re.I)
    value = re.sub(r"\s*\(turn off recaps in /config\)\s*$", "", value, flags=re.I)
    parts = re.split(r"(?:下一步|Next step)\s*[:：]\s*", value, maxsplit=1, flags=re.I)
    progress = parts[0].strip()
    action = parts[1].strip() if len(parts) == 2 else ""
    # Agent-owned plans and explicit no-op instructions are not user actions.
    if re.match(r"^(?:我(?:会|将|来|先)|接下来我|无需|不需要|不用|暂不|没有待办|I(?:'ll| will)|We will|No action)", action, re.I):
        action = ""
    # A labeled next step still needs an actual action, not "none" or speculation.
    if action and not re.search(r"选择|确认|提供|输入|授权|批准|信任|打开|安装|运行|检查|点击|\b(?:choose|confirm|provide|enter|approve|trust|open|install|run|check|click)\b", action, re.I):
        action = ""
    return progress, action


def find_question(text: str):
    """Return (question, line_index) for the ask in the last lines of an agent message."""
    recap, next_step = recap_parts(text)
    if next_step:
        return trunc(next_step, 220), -1
    lines = [l for l in (text or "").splitlines() if l.strip()]
    for i in range(len(lines) - 1, max(-1, len(lines) - 8), -1):
        line = strip_md(lines[i])
        if not line:
            continue
        if lines[i].lstrip().startswith((">", "`")):
            continue
        if re.search(r"你想.*的话|如果.*(?:需要|想)|\bif you (?:want|need)\b", line, re.I):
            continue
        request = _REQUEST.search(line)
        # A question followed by concrete alternatives is an explicit choice.
        choice = (line.endswith(("?", "？", ":", "：")) and len(find_options(text, i)) >= 2
                  and bool(re.search(r"你|要不要|有没有|是否|选|哪|\b(?:you|which|choose|select)\b", line, re.I)))
        if len(line) < 240 and (request or choice) and not _OPTION.match(lines[i]):
            return trunc(line, 220), i
    return "", -1


def find_options(text: str, q_index: int):
    lines = [l for l in (text or "").splitlines() if l.strip()]
    if q_index < 0:
        return []
    after = [_OPTION.match(l) for l in lines[q_index + 1 : q_index + 7]]
    opts = [strip_md(m.group(1)) for m in after if m]
    if not opts:
        before = lines[max(0, q_index - 6) : q_index]
        opts = [strip_md(m.group(1)) for m in (_OPTION.match(l) for l in before) if m]
    return [trunc(o, 80) for o in opts if o][:4]


def first_meaningful_line(text: str) -> str:
    for line in (text or "").splitlines():
        line = strip_md(line)
        if len(line) > 3:
            return line
    return ""


def heuristic_card(goal: str, recent) -> dict:
    last_user_idx = max((i for i, m in enumerate(recent) if m["role"] == "user"), default=-1)
    tail = recent[last_user_idx + 1 :]
    asst = [m["text"] for m in tail if m["role"] == "assistant"]
    tools = [m["text"] for m in tail if m["role"] == "tool"]
    last_asst = asst[-1] if asst else ""

    question, qi = find_question(last_asst)
    options = find_options(last_asst, qi)

    recap, _ = recap_parts(last_asst)
    done = recap or first_meaningful_line(last_asst)
    if question and done == question:
        done = ""
    if not done and tools:
        done = "; ".join(tools[-3:])
    return {
        "goal": trunc(goal, 200),
        "done": trunc(done, 200),
        "blocked": "",
        "decide": question,
        "options": options,
    }


def has_cjk(s: str) -> bool:
    return any("一" <= ch <= "鿿" or "぀" <= ch <= "ヿ" for ch in s or "")


def char_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def display_width(s: str) -> int:
    return sum(char_width(ch) for ch in s)


def clip(s: str, width: int) -> str:
    """Like fit, but keeps the spacing (for text that is already laid out in columns)."""
    s = (s or "").replace("\t", "    ")
    s = "".join(ch for ch in s if ch.isprintable() or ch == " ")
    if display_width(s) > width:
        out, w = [], 0
        for ch in s:
            if w + char_width(ch) > width - 1:
                break
            out.append(ch)
            w += char_width(ch)
        s = "".join(out) + ("…" if width > 0 else "")
    return s + " " * max(0, width - display_width(s))


# A line may break after any wide (CJK) character, and between words of everything else.
_WIDE = "⺀-鿿가-힯豈-﫿︰-﹏＀-｠￠-￦"
_NO_LINE_START = "、。，．！？：；）」』】〕》〉”’,.!?:;)]}…%"
_WRAP_TOKEN = re.compile(rf"[{_WIDE}]\s*|[^\s{_WIDE}]+\s*")


def wrap(s: str, width: int, max_lines: int = 0) -> list:
    """Break text into lines of at most width display columns: at spaces for words, anywhere between CJK
    characters. max_lines cuts it there, ending in "…"."""
    s = " ".join((s or "").split())
    width = max(4, width)
    lines, toks = [], []  # toks: the words and characters on the line being filled

    def flush():
        if toks:
            lines.append("".join(toks).rstrip())
            toks.clear()

    for tok in _WRAP_TOKEN.findall(s):
        tw = display_width(tok.rstrip())
        if toks and display_width(("".join(toks) + tok).rstrip()) > width and tw <= width:
            # never start a line with 、。） and the like: take the word before it along
            carry = ([toks.pop()] if tok[0] in _NO_LINE_START and len(toks) > 1
                     and display_width((toks[-1] + tok).rstrip()) <= width else [])
            flush()
            toks.extend(carry)
        if tw > width:  # a word longer than a whole line breaks inside
            for ch in tok:
                if display_width("".join(toks) + ch) > width and not ch.isspace():
                    flush()
                toks.append(ch)
        else:
            toks.append(tok)
    flush()
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]
        last, lw = "", 0
        for ch in lines[-1]:
            if lw + char_width(ch) > width - 1:
                break
            last += ch
            lw += char_width(ch)
        lines[-1] = last.rstrip() + "…"
    return lines


def fit(s: str, width: int) -> str:
    """Truncate to a terminal display width, then pad to it."""
    s = " ".join((s or "").split())
    out, w = [], 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if w + cw > width - (1 if display_width(s) > width else 0):
            out.append("…")
            w += 1
            break
        out.append(ch)
        w += cw
    return "".join(out) + " " * max(0, width - w)
