#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/项目 ' one" build
for name in claude codex; do
    printf '#!/bin/sh\necho MOCK-%s\necho "ARGS:$*:"\nread -r value\necho "GOT:$value"\n' "$(echo "$name" | tr a-z A-Z)" > "$tmp/$name"
    chmod +x "$tmp/$name"
done
printf '%s\n' 'export PATH="$HOME:/usr/bin:/bin"' > "$tmp/.zshrc"
clang -target "$(uname -m)-apple-macosx13.0" -c macos/TerminalPTY.c -o "$tmp/pty.o"
swiftc -swift-version 5 -target "$(uname -m)-apple-macosx13.0" -module-cache-path "$PWD/build/terminal-cache" \
    -import-objc-header macos/TerminalPTY.h macos/TerminalSession.swift tests/TerminalTests.swift "$tmp/pty.o" -o "$tmp/check"
HOME="$tmp" "$tmp/check" "$tmp/项目 ' one" "$PWD/macos/terminal/index.html"
