# Setting up wherewasi from scratch

For a person installing wherewasi for the first time, and for a coding agent doing it for them: every step has
commands you can run as they are, and says how to check that it worked. ([中文版](SETUP_CN.md))

When you're done you have:

- **The inbox**: `wwi` / `wwi watch` list every Claude Code and Codex session on this machine: which one is
  waiting on you, and where each one left off.
- **The task panel** (optional): start tasks from a browser or your phone, read recaps, continue the
  conversation, stop a task. The agents run on this machine.

> For agents: go in order, and only move on once a section's "Check" passes. Some steps need the person
> themselves (signing in to an account, system settings, approving something in a browser): stop and tell
> them exactly what to click; don't work around it. Never write the access key into a file, a log, or
> anywhere other than your reply to the person.

## 0. Check the machine

| Needed | Notes |
|---|---|
| macOS 13+ or Linux | Not native Windows (the panel uses `fcntl`); use WSL there |
| Python 3.9+ | `python3 --version` |
| git | `git --version` |
| At least one agent CLI, signed in | Claude Code 2.x (`claude --version`) or Codex (`codex --version`). The panel runs only these two |

Agents use whatever account is signed in on this machine, and its usage limits. Use an account and a model
service you are entitled to use yourself; don't share someone else's subscription.

**Check**: all four commands print a version, and `claude` or `codex` can hold a conversation in a terminal.

## 1. Install wherewasi

pipx is the easy way (one isolated environment per tool, and `wwi` lands on your PATH):

```sh
# macOS: brew install pipx;  Linux: python3 -m pip install --user pipx
pipx ensurepath            # then open a new terminal
pipx install git+https://github.com/Peika44/wherewasi
```

If GitHub or PyPI is slow or blocked where you are, download the repository as a zip, unpack it (say to
`~/Developer/wherewasi`), and install from there with a nearby PyPI mirror:

```sh
pipx install ~/Developer/wherewasi --pip-args="-i https://pypi.tuna.tsinghua.edu.cn/simple"
```

To change the code or update with `git pull`, use an editable install instead:

```sh
git clone https://github.com/Peika44/wherewasi ~/Developer/wherewasi
cd ~/Developer/wherewasi
python3 -m venv .venv && .venv/bin/pip install -e .
ln -sf "$PWD/.venv/bin/wwi" /usr/local/bin/wwi    # or any folder on your PATH
```

**Check**: `wwi --version` prints a version.

## 2. Connect the agents (the inbox)

```sh
wwi install
```

This adds hooks to `~/.claude/settings.json` and `~/.codex/config.toml` (each file is backed up first) and,
on macOS, registers `wwi://` links. Restart agents that are already running so they load the hooks.

**Check**: say anything to Claude Code or Codex, then run `wwi`: the session is listed.

If you only want the inbox, you're done. Everyday commands: `wwi` (list), `wwi show 1` (card), `wwi watch`
(interactive panel), `wwi go 1` (jump to that terminal).

## 3. The task panel

The panel listens on `127.0.0.1` only and needs an access key. A browser can only pick projects you
registered on this machine; it can never name a path.

**What you are turning on**: anyone with the key can have an agent edit files and run commands on this
machine, in the projects you registered. Keep the key to yourself, and reach the panel only from this
machine or over a private network (section 5), never from the open internet.

```sh
wwi remote add-project my-app ~/Developer/my-app   # register a project; any name; add as many as you like
wwi remote project-root ~/Developer                # optional: let the panel create new projects, only in here
wwi remote token                                   # create and print the access key (for you only)
wwi remote serve                                   # start it; Ctrl+C stops it
```

Open **http://127.0.0.1:8765** (use `127.0.0.1`, not `localhost`, or the request is refused) and enter the
key. The browser remembers it after unlocking; *Lock* in the top corner forgets it.

What agents may do in the panel:

- **Claude**: `--permission-mode auto`. Edits and routine commands (git, builds, tests) run; Claude's own
  check refuses what it judges risky. Needs Claude Code 2.x.
- **Codex**: the `workspace-write` sandbox, so it can edit files in the project.
- Anything refused is noted on the task. The task doesn't fail because of it, and you can keep talking.
  A project has at most one open task at a time.

**Check**: start a task with the prompt "Reply with one sentence: the panel works". A reply appears within
a minute.

## 4. Start it automatically (optional)

### macOS (launchd)

Replace `YOU` with your user name and `WWI` with the output of `which wwi`, and save this as
`~/Library/LaunchAgents/dev.wherewasi.remote.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>dev.wherewasi.remote</string>
  <key>ProgramArguments</key><array><string>WWI</string><string>remote</string><string>serve</string></array>
  <key>EnvironmentVariables</key><dict>
    <!-- every folder an agent CLI lives in: Homebrew, global npm, ~/.local/bin, ... -->
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/Users/YOU/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <!-- restarting the server must not kill a task that is running -->
  <key>AbandonProcessGroup</key><true/>
  <key>StandardOutPath</key><string>/Users/YOU/.wherewasi/remote/serve.log</string>
  <key>StandardErrorPath</key><string>/Users/YOU/.wherewasi/remote/serve.log</string>
</dict></plist>
```

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/dev.wherewasi.remote.plist
launchctl kickstart -k gui/$(id -u)/dev.wherewasi.remote    # restart it after an update
```

The server has to run in a logged-in desktop session, or Claude Code can't read its sign-in from the
keychain. On a machine that stays on, turn on automatic login, start up after a power failure, and no sleep
when the display is off.

### Linux (systemd user service)

```ini
# ~/.config/systemd/user/wherewasi-remote.service
[Unit]
Description=wherewasi task panel
[Service]
ExecStart=%h/.local/bin/wwi remote serve
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
KillMode=process
Restart=always
[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload && systemctl --user enable --now wherewasi-remote
loginctl enable-linger "$USER"     # keep it running when you're not logged in
```

**Check**: after a reboot, without running anything, http://127.0.0.1:8765 still opens.

## 5. Use it from your phone (optional)

Use [Tailscale](https://tailscale.com) for a private network of your own devices. Don't open ports on your
router, and don't use Funnel to put the panel on the public internet.

1. Install Tailscale on the computer and the phone, signed in to the same account.
2. On the computer:
   ```sh
   tailscale status --json | python3 -c "import json,sys;print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))"
   # prints something like my-mac.tailXXXX.ts.net
   tailscale serve --bg http://127.0.0.1:8765
   ```
   The first time, it prints a link: open it and allow Serve and HTTPS certificates (the person has to do this).
3. Start the server with that address: `wwi remote serve --origin https://my-mac.tailXXXX.ts.net`
   (add `--origin` and the address to the launchd or systemd command too, and restart it).
4. On the phone, open `https://my-mac.tailXXXX.ts.net` and enter the key.

`--origin` must match the browser's address exactly: https, no trailing `/`.

**Check**: with the phone's Wi-Fi off, on mobile data, the panel opens and shows your tasks.

## 6. Updating

```sh
pipx upgrade wherewasi                  # pipx install
git -C ~/Developer/wherewasi pull       # editable install
```

Then restart the server (`kickstart` from section 4, or `systemctl --user restart wherewasi-remote`) and run
`wwi install` once more (a new version may add hooks; running it again changes nothing otherwise).

## 7. When something goes wrong

| What you see | What to do |
|---|---|
| The page doesn't open | Is the server running: `lsof -nP -iTCP:8765 -sTCP:LISTEN`; read `~/.wherewasi/remote/serve.log` |
| "不允许的 Host / 来源" (host or origin not allowed) | Use the exact `--origin` address; locally, `127.0.0.1` |
| A task says "未正常结束：…" (didn't finish) | After the colon is the agent's own error: an unsupported flag → update the agent; not signed in → sign in |
| Claude says `Please run /login` or `Invalid API key` | Run `claude` in a terminal on this machine and sign in. An SSH session can't read the keychain: sign in from the desktop |
| Codex reports its usage limit | The top of the panel shows when it resets; try again then |
| "此项目已有任务" (project already has a task) | Open that task and continue it, or stop and close it |
| The agent can't find `cargo`, `node`, ... | They aren't on the server's PATH: add their folders to the PATH in section 4 and restart |
| You want a new key | Delete `~/.wherewasi/remote/token`, restart the server, run `wwi remote token` |

The panel's own text is in Chinese for now; the table above gives the messages you're most likely to meet.

Everything lives in `~/.wherewasi/`, on this machine only; nothing is uploaded. To uninstall: `wwi uninstall`,
`pipx uninstall wherewasi`, and remove the launchd plist or systemd service.

Design and boundaries: [REMOTE_PANEL.md](REMOTE_PANEL.md). The full inbox guide: [README](../README.md).
