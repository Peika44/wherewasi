"""Build the local native app using Apple's Swift compiler; no package downloads.

python3 tools/build_macos.py [--open]
The developer build references this checkout and this Python interpreter.
"""
import argparse
import json
import os
from pathlib import Path
import plistlib
import platform
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--open', action='store_true')
    args = parser.parse_args()
    if sys.platform != 'darwin':
        parser.error('The native window currently requires macOS.')
    app = ROOT / 'build' / 'Wherewasi.app'
    executable = app / 'Contents' / 'MacOS' / 'Wherewasi'
    resources = app / 'Contents' / 'Resources'
    executable.parent.mkdir(parents=True, exist_ok=True)
    resources.mkdir(parents=True, exist_ok=True)
    cache = ROOT / 'build' / 'swift-cache'
    cache.mkdir(exist_ok=True)
    pty = ROOT / 'build' / 'TerminalPTY.o'
    target = platform.machine() + '-apple-macosx13.0'
    subprocess.run(['clang', '-target', target, '-O2', '-c', str(ROOT / 'macos/TerminalPTY.c'), '-o', str(pty)], check=True)
    subprocess.run(['swiftc', '-swift-version', '5', '-O', '-target', target, '-module-cache-path', str(cache),
                    str(ROOT / 'macos' / 'main.swift'), str(ROOT / 'macos' / 'Notebook.swift'),
                    str(ROOT / 'macos' / 'NotebookView.swift'), str(ROOT / 'macos' / 'Sessions.swift'),
                    str(ROOT / 'macos' / 'InboxView.swift'), str(ROOT / 'macos' / 'TasksView.swift'),
                    str(ROOT / 'macos' / 'RemotePanel.swift'),
                    str(ROOT / 'macos/TerminalSession.swift'), str(ROOT / 'macos/TerminalWorkspace.swift'),
                    '-import-objc-header', str(ROOT / 'macos/TerminalPTY.h'), str(pty),
                    '-o', str(executable),
                    '-framework', 'AppKit', '-framework', 'SwiftUI', '-framework', 'WebKit'], check=True)
    shutil.copytree(ROOT / 'macos/terminal', resources / 'terminal', dirs_exist_ok=True)
    (resources / 'bridge.json').write_text(json.dumps({'python': sys.executable, 'source': str(ROOT)}))
    (resources / 'demo.json').write_bytes((ROOT / 'macos' / 'demo.json').read_bytes())
    (resources / 'AppIcon.icns').write_bytes((ROOT / 'macos' / 'AppIcon.icns').read_bytes())
    with (app / 'Contents' / 'Info.plist').open('wb') as f:
        plistlib.dump({'CFBundleIdentifier': 'dev.wherewasi.inbox', 'CFBundleName': 'Wherewasi',
                      'CFBundleDisplayName': 'Wherewasi', 'CFBundleExecutable': 'Wherewasi',
                      'CFBundlePackageType': 'APPL', 'CFBundleIconFile': 'AppIcon.icns', 'CFBundleVersion': '3',
                      'CFBundleShortVersionString': '0.1.0', 'LSMinimumSystemVersion': '13.0',
                      'NSHighResolutionCapable': True,
                      'NSAppleEventsUsageDescription': 'Only when you click Return to session, wherewasi selects the recorded terminal tab.'}, f)
    subprocess.run(['codesign', '--force', '--sign', '-', str(app)], check=True)
    # A rebuild changes the contents of an existing bundle, not its parent directory.
    os.utime(app, None)
    print(app)
    if args.open:
        subprocess.run(['open', str(app)], check=True)


if __name__ == '__main__':
    main()
