__version__ = "0.1.0"


def self_command(*args) -> list:
    """argv that runs `wwi ARGS` with this Python from any folder. Not `python -m wherewasi`: that imports from the
    current folder first, so a json.py in the project an agent works on would run each time a hook does."""
    import os
    import sys

    source = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # -E: an empty entry in PYTHONPATH is the current folder too, and Python reads it before this code runs.
    # The standard library stays first, then this copy of wherewasi, then installed packages.
    code = (f"import sys; s = {source!r}; "
            "sys.path[:] = sorted([s] + [p for p in sys.path if p], key=lambda p: p == s or '-packages' in p); "
            "from wherewasi.cli import main; sys.exit(main())")
    return [sys.executable, "-E", "-c", code, *args]
