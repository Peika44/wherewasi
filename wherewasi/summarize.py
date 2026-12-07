"""Turn the recent conversation into a "where was I" card with a small model.

Backends (config key "summarizer"):
  auto        anthropic if ANTHROPIC_API_KEY is set, else claude-cli if `claude` is on PATH, else heuristic
  anthropic   Messages API with a small model (WWI_MODEL, default claude-haiku-5-5)
  claude-cli  `claude -p --model haiku` (uses your Claude Code login)
  heuristic   no model; regex over the last agent message
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.request

from . import store

PROMPT = """You write a "where was I" card for a developer who runs several coding agents at once and is switching back to this one. They have forgotten the details. Read the conversation excerpt and reply with ONLY a JSON object, no markdown:
{"goal": "...", "done": "...", "blocked": "...", "decide": "...", "options": ["..."]}
- goal: the latest active task, not necessarily the first request, one short sentence
- done: what the agent just finished, concrete (files, results, numbers), at most 2 short sentences
- blocked: what it is stuck on or waiting for; "" if nothing
- decide: only an explicit unresolved request for authorization, a choice, or missing input in the latest reply; "" if uncertain. A question mark, turn ending, completion report, rhetorical question or optional offer is not a pending action. Never repeat done here.
- options: the concrete choices for that decision (max 4); [] if none
Write in the same language the human writes in. Be terse.
"""


def build_input(goal: str, recent) -> str:
    lines = []
    if goal:
        lines.append(f"[first request in this session]\n{goal}\n")
    for m in recent:
        lines.append(f"[{m['role']}]\n{m['text']}\n")
    return PROMPT + "\n--- conversation excerpt ---\n" + "\n".join(lines)


def parse_card(output: str):
    if not output:
        return None
    start, end = output.find("{"), output.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(output[start : end + 1])
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    card = {k: str(data.get(k) or "").strip() for k in ("goal", "done", "blocked", "decide")}
    opts = data.get("options") or []
    card["options"] = [str(o).strip() for o in opts if str(o).strip()][:4] if isinstance(opts, list) else []
    return card


def pick_backend(cfg: dict) -> str:
    name = cfg.get("summarizer", "heuristic")
    if name != "auto":
        return name
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if shutil.which("claude"):
        return "claude-cli"
    return "heuristic"


def _anthropic(prompt: str, model: str) -> str:
    body = json.dumps(
        {"model": model, "max_tokens": 600, "messages": [{"role": "user", "content": prompt}]}
    ).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body,
        headers={
            "x-api-key": os.environ["ANTHROPIC_API_KEY"],
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


def _claude_cli(prompt: str) -> str:
    env = dict(os.environ, WWI_INTERNAL="1")  # our own hooks must ignore this run
    proc = subprocess.run(
        ["claude", "-p", "--model", "haiku"],
        input=prompt,
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(store.home()),  # keep project CLAUDE.md files out of the prompt
        env=env,
    )
    return proc.stdout


def summarize(goal: str, recent, cfg=None):
    """Return (card, source) or (None, reason) when no model card could be made."""
    cfg = cfg or store.load_config()
    backend = pick_backend(cfg)
    if backend == "heuristic" or not recent:
        return None, "heuristic"
    prompt = build_input(goal, recent)
    if backend == "anthropic":
        out = _anthropic(prompt, cfg.get("model") or "claude-haiku-5-5")
    elif backend == "claude-cli":
        out = _claude_cli(prompt)
    else:
        return None, f"unknown summarizer {backend!r}"
    card = parse_card(out)
    return (card, backend) if card else (None, "unparseable")
