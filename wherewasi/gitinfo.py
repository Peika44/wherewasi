"""Which repository a folder belongs to, so sessions in different worktrees of one repo count as one project.

identify() runs one `git rev-parse` (a few milliseconds), so hooks can call it. dirty_files() runs
`git diff`, which can be slow on a big repo: it is cached for CACHE_SECONDS and never called from a hook.
"""
from __future__ import annotations

import contextlib
import functools
import json
import os
import subprocess
import time

from . import store

CACHE_SECONDS = 30


def _git(cwd: str, *args, timeout: float = 2.0):
    try:
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except Exception:
        return None
    return r.stdout if r.returncode == 0 else None


def identify(cwd: str):
    """{repo, project, branch, worktree, toplevel} for a folder in a git repo, else None.

    repo is the main checkout (from --git-common-dir), so every worktree of it gets the same project name.
    worktree is the linked worktree's folder name, "" in the main checkout."""
    if not cwd or not os.path.isdir(cwd):
        return None
    out = _git(cwd, "rev-parse", "--git-common-dir", "--show-toplevel", "--abbrev-ref", "HEAD")
    if out is None:
        out = _git(cwd, "rev-parse", "--git-common-dir", "--show-toplevel")  # a repo with no commits yet
        if out is None:
            return None
        out += "HEAD\n"
    lines = out.splitlines()
    if len(lines) < 3:
        return None
    common = os.path.realpath(os.path.join(cwd, lines[0]))
    top = os.path.realpath(lines[1])
    repo = os.path.dirname(common) if os.path.basename(common) == ".git" else common  # bare repos: the .git dir
    branch = lines[2].strip()
    return {
        "repo": repo,
        "project": os.path.basename(repo.rstrip("/")) or repo,
        "branch": "" if branch == "HEAD" else branch,
        "worktree": "" if top == repo else os.path.basename(top),
        "toplevel": top,
    }


@functools.lru_cache(maxsize=256)
def identify_cached(cwd: str):
    """identify() once per process: for sessions recorded before wherewasi knew about worktrees."""
    return identify(cwd)


def label(git: dict) -> str:
    """What follows the project name: the worktree's name, else the branch."""
    if not git:
        return ""
    return git.get("worktree") or git.get("branch") or ""


# ---------------------------------------------------------------- uncommitted changes, cached

def _cache_path():
    return store.home() / "dirty_cache.json"


@contextlib.contextmanager
def _cache_lock():
    """Held while one process reads git, so two at once don't both run it. Separate from the store's lock,
    which hooks wait on: git diff can take seconds."""
    f = open(store.home() / ".dirty_cache.lock", "a+")
    try:
        try:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX)
        except ImportError:
            pass
        yield
    finally:
        f.close()


def _read_cache() -> dict:
    try:
        return json.loads(_cache_path().read_text("utf-8"))
    except Exception:
        return {}


def dirty_files(toplevel: str, now=None) -> list:
    """Files with uncommitted changes in a checkout (`git diff --name-only HEAD`), relative to its root.
    Read at most once every CACHE_SECONDS per checkout; the cache is shared by every wwi process.
    Raises OSError when git can't tell (timeout, broken repo) and there's no earlier answer to fall back on."""
    now = time.time() if now is None else now
    with _cache_lock():
        cache = _read_cache()
        hit = cache.get(toplevel)
        if hit and now - hit.get("at", 0) < CACHE_SECONDS:
            return hit["files"]
        out = _git(toplevel, "diff", "--name-only", "HEAD", timeout=5.0)
        if out is None:  # a failure isn't "nothing changed": keep the last answer, ask again next time
            if hit:
                return hit["files"]
            raise OSError(f"git diff failed in {toplevel}")
        files = sorted(set(out.split("\n")) - {""})
        cache = {k: v for k, v in cache.items() if now - v.get("at", 0) < 3600}
        cache[toplevel] = {"at": now, "files": files}
        tmp = _cache_path().with_name("dirty_cache.json.tmp")
        tmp.write_text(json.dumps(cache), "utf-8")
        os.replace(tmp, _cache_path())
        return files
