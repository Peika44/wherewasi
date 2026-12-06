"""Reading agent transcripts and building a card without any model."""
from __future__ import annotations

import json
import os
import re
import unicodedata
from collections import deque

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


def strip_wrappers(s: str) -> str:
    """Take the agents' wrapper tags out of a user message, keeping what the user actually wrote or pasted.

    A long paste is marked "[pasted] " so a truncated line still says where it came from."""

    def repl(m):
        name, body = m.group(1), m.group(2).strip()
        if name not in _UNWRAP:
            return ""
        body = strip_wrappers(body)
        return PASTE_MARK + body if len(body) > LONG_PASTE and not body.startswith(PASTE_MARK) else body

    s = _BLOCK.sub(repl, s or "")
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


_ASK = re.compile(
    r"(要不要|是否|需要你|请确认|你想|你希望|你更|选哪|哪一个|哪种|还是|可以吗|"
    r"would you|should i|do you want|want me to|which (one|option)|let me know|"
    r"can you confirm|please confirm|shall i)",
    re.I,
)
_OPTION = re.compile(r"^\s*(?:[-*•]|\d+[.)、]|[A-Da-d][.)、])\s+(.+)$")


def find_question(text: str):
    """Return (question, line_index) for the ask in the last lines of an agent message."""
    lines = [l for l in (text or "").splitlines() if l.strip()]
    for i in range(len(lines) - 1, max(-1, len(lines) - 8), -1):
        line = strip_md(lines[i])
        if not line:
            continue
        if line.endswith(("?", "？")):
            return trunc(line, 220), i
        if _ASK.search(line) and len(line) < 200 and not _OPTION.match(lines[i]):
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

    done = first_meaningful_line(last_asst)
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
