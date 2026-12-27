__version__ = "0.1.0"


def self_command(*args) -> list:
    """argv that runs `wwi ARGS` with this Python from any folder. Not `python -m wherewasi`: that imports from the
    current folder first, so a json.py in the project an agent works on would run each time a hook does."""
    import os
    import sys

    source = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (f"import sys; sys.path[:] = [p for p in sys.path if p] + [{source!r}]; "
            "from wherewasi.cli import main; sys.exit(main())")
    return [sys.executable, "-c", code, *args]
