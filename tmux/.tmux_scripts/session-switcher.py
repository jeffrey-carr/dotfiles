#!/usr/bin/env python3
"""Fuzzy tmux session switcher with a live preview (prefix + s).

The list holds every session except the current one. Sessions with an alert (a pane
rang the bell, as Claude Code does when it needs input) come first, then the most
recently used, so Enter on the first row goes to whatever needs you, or else back to
the previous session. Typing filters on the session name only. Enter on a name that
matches nothing creates that session.

ctrl-w switches the list to every window of every session (and back). ctrl-r renames
the selected session or window, ctrl-x kills it.

The preview shows the session's windows with their git branch and state, the last
command each window's shell ran, and the bottom of the active (or selected) window.
The last command comes from the @last_cmd, @last_exit, @last_cmd_start and
@last_cmd_end pane options, which the command hooks in ~/.zshrc set.

Outside tmux (the `ts` function in ~/.zshrc) it lists every session and attaches to
the one you pick, starting the tmux server if none is running.

  session-switcher.py                         open the switcher (runs fzf)
  session-switcher.py --rows [sessions|windows]  print the rows fzf reads
  session-switcher.py --preview NAME [WINDOW_ID] print the preview
"""

import os
import re
import shlex
import subprocess
import sys
import time

os.environ["PATH"] = f"/opt/homebrew/bin:/usr/local/bin:{os.environ.get('PATH', '')}"

SCRIPT = os.path.abspath(__file__)
HOME = os.path.expanduser("~")
# main() stores where the popup was opened from here, so the reloads that fzf runs
# (after ctrl-x, ctrl-r, ctrl-w) still leave the current session and window out.
CURRENT_ENV = "SESSION_SWITCHER_CURRENT"
CURRENT_WINDOW_ENV = "SESSION_SWITCHER_CURRENT_WINDOW"

# The list mode lives in fzf's input label; fzf passes it to every command it runs
# as $FZF_INPUT_LABEL.
SESSIONS_LABEL = " \U000f01c4 Sessions "
WINDOWS_LABEL = "  Windows "

# Overlay sessions that belong to other bindings (scratchpad, arcade). Same filter as
# sessionizer.sh.
HIDDEN_SESSIONS = {"scratch", "tetris"}
HIDDEN_PREFIXES = ("arcade_",)

SHELLS = {"zsh", "bash", "fish", "sh"}
# Claude Code's process name is its version number, e.g. "2.1.332".
VERSION_NAME = re.compile(r"^\d+\.\d+\.\d+$")

ICONS = {
    "shell": "",  # nf-fa-terminal
    "nvim": "",  # nf-custom-vim
    "vim": "",
    "claude": "\U000f06a9",  # nf-md-robot
    "agy": "\U000f06a9",
    "lazygit": "",  # nf-dev-git
    "git": "",
    "go": "",  # nf-seti-go
    "python": "",  # nf-dev-python
    "python3": "",
    "node": "",  # nf-dev-nodejs_small
    "bun": "",
    "ssh": "\U000f048b",  # nf-md-server
    "btop": "",  # nf-fa-tachometer
    "htop": "",
    "less": "",  # nf-fa-book
    "man": "",
    "docker": "\U000f0868",  # nf-md-docker
    "psql": "\U000f01bc",  # nf-md-database
}
DEFAULT_ICON = "\U000f018d"  # nf-md-console
BELL = "\U000f009e"  # nf-md-bell_ring
BRANCH = ""  # powerline branch

RESET = "\033[0m"
BOLD = "1"
RED, GREEN, YELLOW, BLUE, MAGENTA, CYAN, GRAY = "31", "32", "33", "34", "35", "36", "90"

# CSI sequences (colors) and OSC sequences (hyperlinks) that capture-pane -e can emit.
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")

SESSION_FIELDS = [
    "session_name",
    "session_windows",
    "session_attached",
    "session_last_attached",
    "session_activity",
    "session_alerts",
    "pane_current_command",
]

WINDOW_FIELDS = [
    "session_name",
    "window_id",
    "window_index",
    "window_bell_flag",
    "window_activity",
    "pane_current_command",
    "window_name",  # last, so a tab in a name can't shift the other fields
]

PANE_FIELDS = [
    "session_windows",
    "session_attached",
    "session_activity",
    "window_id",
    "window_index",
    "window_name",
    "window_active",
    "window_bell_flag",
    "window_panes",
    "pane_index",
    "pane_active",
    "pane_id",
    "pane_current_command",
    "pane_current_path",
    "@last_exit",
    "@last_cmd_start",
    "@last_cmd_end",
    "@last_cmd",  # last, so a stray tab in it can't shift the other fields
]


def paint(text, *codes):
    return f"\033[{';'.join(codes)}m{text}{RESET}"


def visible_len(text):
    return len(ANSI_RE.sub("", text))


def clip(text, width):
    return text if len(text) <= width else text[: max(1, width - 1)] + "…"


def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def tmux(*args):
    # From $HOME, so a tmux server that this starts (new-session outside tmux) can't
    # sit in a directory that is deleted later. See the tmux() wrapper in ~/.zshrc.
    try:
        return subprocess.run(["tmux", *args], capture_output=True, text=True, cwd=HOME).stdout
    except OSError:
        return ""


def tmux_rows(args, fields):
    """Run a tmux list command and return one {field: value} dict per line."""
    fmt = "\t".join("#{" + field + "}" for field in fields)
    rows = []
    for line in tmux(*args, "-F", fmt).splitlines():
        parts = line.split("\t", len(fields) - 1)
        if len(parts) == len(fields):
            rows.append(dict(zip(fields, parts)))
    return rows


def span(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def short_ago(timestamp, now):
    """Age for the narrow list column: now, 3m, 2h, 4d."""
    if timestamp is None:
        return ""
    return "now" if now - timestamp < 60 else span(now - timestamp)


def long_ago(timestamp, now):
    if timestamp is None:
        return ""
    return "just now" if now - timestamp < 60 else f"{span(now - timestamp)} ago"


def command_name(cmd):
    cmd = cmd.lstrip("-")  # login shells show up as "-zsh"
    if VERSION_NAME.match(cmd):
        return "claude"
    return cmd or "?"


def command_icon(name):
    if name in SHELLS:
        return ICONS["shell"]
    return ICONS.get(name, DEFAULT_ICON)


def short_path(path):
    if path == HOME or path.startswith(HOME + "/"):
        return "~" + path[len(HOME) :]
    return path


def hidden(session_name):
    return session_name in HIDDEN_SESSIONS or session_name.startswith(HIDDEN_PREFIXES)


def current_session():
    """The session this was opened from, or "" outside tmux (then no session is hidden)."""
    if CURRENT_ENV in os.environ:
        return os.environ[CURRENT_ENV]
    if not os.environ.get("TMUX"):
        return ""
    return tmux("display-message", "-p", "#S").strip()


def current_window():
    if CURRENT_WINDOW_ENV in os.environ:
        return os.environ[CURRENT_WINDOW_ENV]
    if not os.environ.get("TMUX"):
        return ""
    return tmux("display-message", "-p", "#{window_id}").strip()


def mode():
    return "windows" if "Windows" in os.environ.get("FZF_INPUT_LABEL", "") else "sessions"


def badge(alert, attached=False):
    if alert:
        return paint(BELL, RED, BOLD)
    return paint("●", GREEN) if attached else " "


def session_rows():
    """Rows for fzf: name, window id (empty here), then the display fields.

    fzf shows fields 3.. (--with-nth), matches only the padded name (--nth=2 of the
    shown fields) and prints the first two fields on accept (--accept-nth=1,2).
    """
    current = current_session()
    sessions = [
        s
        for s in tmux_rows(["list-sessions"], SESSION_FIELDS)
        if s["session_name"] != current and not hidden(s["session_name"])
    ]
    # Alerts first. Then by last use; sessions that were never attached (made with -d,
    # or restored by resurrect) go after the rest, newest activity first.
    sessions.sort(
        key=lambda s: (
            bool(s["session_alerts"]),
            to_int(s["session_last_attached"]) or 0,
            to_int(s["session_activity"]) or 0,
        ),
        reverse=True,
    )

    now = time.time()
    names = [s["session_name"] for s in sessions]
    cmds = [command_name(s["pane_current_command"]) for s in sessions]
    name_width = min(max(map(len, names), default=0), 32)
    cmd_width = min(max(map(len, cmds), default=0), 12)
    rows = []
    for session, name, cmd in zip(sessions, names, cmds):
        attached = (to_int(session["session_attached"]) or 0) > 0
        rows.append(
            "\t".join(
                [
                    name,
                    "",
                    badge(bool(session["session_alerts"]), attached),
                    paint(name.ljust(name_width), BOLD),
                    paint(f"{session['session_windows']}w".rjust(3), GRAY),
                    f"{paint(command_icon(cmd), CYAN)} {cmd.ljust(cmd_width)}",
                    paint(short_ago(to_int(session["session_activity"]), now).rjust(3), GRAY),
                ]
            )
        )
    return rows


def window_rows():
    """Rows for every window of every session, except the one the popup covers."""
    skip = current_window()
    windows = [
        w
        for w in tmux_rows(["list-windows", "-a"], WINDOW_FIELDS)
        if w["window_id"] != skip and not hidden(w["session_name"])
    ]
    windows.sort(
        key=lambda w: (w["window_bell_flag"] == "1", to_int(w["window_activity"]) or 0),
        reverse=True,
    )

    now = time.time()
    labels = [f"{w['session_name']}:{w['window_index']} {w['window_name']}" for w in windows]
    cmds = [command_name(w["pane_current_command"]) for w in windows]
    label_width = min(max(map(len, labels), default=0), 40)
    cmd_width = min(max(map(len, cmds), default=0), 12)
    rows = []
    for window, label, cmd in zip(windows, labels, cmds):
        rows.append(
            "\t".join(
                [
                    window["session_name"],
                    window["window_id"],
                    badge(window["window_bell_flag"] == "1"),
                    paint(label.ljust(label_width), BOLD),
                    f"{paint(command_icon(cmd), CYAN)} {cmd.ljust(cmd_width)}",
                    paint(short_ago(to_int(window["window_activity"]), now).rjust(3), GRAY),
                ]
            )
        )
    return rows


def last_command_line(pane, now, width):
    """`❯ make test  ✓ · took 4s · 3m ago` for a pane, or "" if its shell set nothing."""
    cmd = pane["@last_cmd"]
    if not cmd:
        return ""
    start = to_int(pane["@last_cmd_start"])
    end = to_int(pane["@last_cmd_end"])
    exit_code = to_int(pane["@last_exit"])

    if exit_code is None:
        # preexec clears @last_exit and precmd sets it, so the command is still running.
        status = paint("⋯ running", YELLOW)
        if start is not None:
            status += paint(f" · {span(now - start)}", GRAY)
    else:
        status = paint("✓", GREEN) if exit_code == 0 else paint(f"✗ {exit_code}", RED)
        details = []
        if start is not None and end is not None and end - start >= 2:
            details.append(f"took {span(end - start)}")
        if end is not None:
            details.append(long_ago(end, now))
        if details:
            status += paint(" · " + " · ".join(details), GRAY)

    room = width - visible_len(status) - 4
    if room > 8 and len(cmd) > room:
        cmd = cmd[: room - 1] + "…"
    return f"{paint('❯', MAGENTA)} {cmd}  {status}"


def git_info(path, cache):
    """`<branch> ↑1 ↓2 ±3` for a folder, or "" outside git. One git call per folder."""
    if path in cache:
        return cache[path]
    info = ""
    try:
        result = subprocess.run(
            ["git", "-C", path, "status", "--porcelain=v2", "--branch"],
            capture_output=True,
            text=True,
            timeout=1,
        )
    except (OSError, subprocess.TimeoutExpired):
        result = None
    if result is not None and result.returncode == 0:
        branch, ahead, behind, changed = "", 0, 0, 0
        for line in result.stdout.splitlines():
            if line.startswith("# branch.head "):
                branch = line[len("# branch.head ") :]
            elif line.startswith("# branch.ab "):
                parts = line.split()
                ahead, behind = abs(to_int(parts[2]) or 0), abs(to_int(parts[3]) or 0)
            elif line and not line.startswith("#"):
                changed += 1
        pieces = [paint(f"{BRANCH} {clip(branch, 30)}", MAGENTA)]
        if ahead:
            pieces.append(paint(f"↑{ahead}", GREEN))
        if behind:
            pieces.append(paint(f"↓{behind}", YELLOW))
        if changed:
            pieces.append(paint(f"±{changed}", YELLOW))
        info = " ".join(pieces)
    cache[path] = info
    return info


def pane_snippet(pane_id, room):
    """The last `room` non-blank lines of a pane, with its colors."""
    lines = tmux("capture-pane", "-e", "-p", "-t", pane_id).rstrip("\n").split("\n")
    while lines and not ANSI_RE.sub("", lines[-1]).strip():
        lines.pop()
    return lines[-room:] if room > 0 else []


def preview(name, window_id=""):
    cols = to_int(os.environ.get("FZF_PREVIEW_COLUMNS")) or 100
    rows_available = to_int(os.environ.get("FZF_PREVIEW_LINES")) or 40
    panes = tmux_rows(["list-panes", "-s", "-t", f"={name}"], PANE_FIELDS)
    if not panes:
        print(paint(f"No session named {name!r}.", RED))
        return

    now = time.time()
    first = panes[0]
    window_count = to_int(first["session_windows"]) or 0
    meta = [
        f"{window_count} window{'' if window_count == 1 else 's'}",
        "attached" if (to_int(first["session_attached"]) or 0) > 0 else "detached",
        f"active {long_ago(to_int(first['session_activity']), now)}",
    ]
    out = [f"{paint(chr(0xF01C4) + ' ' + name, BOLD, MAGENTA)}  {paint(' · '.join(meta), GRAY)}", ""]

    # One line per window, from the window's active pane.
    windows = sorted(
        (p for p in panes if p["pane_active"] == "1"),
        key=lambda p: to_int(p["window_index"]) or 0,
    )
    # The selected window in windows mode, else the session's active window.
    focus = next((p for p in windows if p["window_id"] == window_id), None) or next(
        (p for p in windows if p["window_active"] == "1"), windows[0]
    )
    index_width = max(len(p["window_index"]) for p in windows)
    wname_width = min(max(len(p["window_name"]) for p in windows), 24)
    cmd_width = min(max(len(command_name(p["pane_current_command"])) for p in windows), 12)
    git_cache = {}
    for pane in windows:
        focused = pane is focus
        cmd = command_name(pane["pane_current_command"])
        extra_panes = (to_int(pane["window_panes"]) or 1) - 1
        if pane["window_bell_flag"] == "1":
            marker = paint(BELL, RED, BOLD)
        else:
            marker = paint("▸", MAGENTA) if focused else " "
        index = paint(pane["window_index"].rjust(index_width), BOLD if focused else GRAY)
        wname = pane["window_name"].ljust(wname_width)
        if focused:
            wname = paint(wname, BOLD)
        icon = paint(command_icon(cmd), CYAN)
        line = f"{marker} {index}  {wname}  {icon} {cmd.ljust(cmd_width)}"
        git = git_info(pane["pane_current_path"], git_cache)
        if git:
            line += f"  {git}"
        line += f"  {paint(short_path(pane['pane_current_path']), BLUE)}"
        if extra_panes:
            line += paint(f"  +{extra_panes} pane{'' if extra_panes == 1 else 's'}", GRAY)
        out.append(line)
        # Under the window name: marker, space, index, two spaces.
        indent = index_width + 4
        last = last_command_line(pane, now, cols - indent)
        if last:
            out.append(" " * indent + last)

    label = (
        f" window {focus['window_index']} · pane {focus['pane_index']}"
        f" · {command_name(focus['pane_current_command'])} "
    )
    out.append("")
    out.append(paint("──" + label + "─" * max(0, cols - len(label) - 2), GRAY))
    out.extend(pane_snippet(focus["pane_id"], rows_available - len(out)))

    sys.stdout.write("\n".join(out) + RESET + "\n")


def session_exists(name):
    try:
        check = subprocess.run(["tmux", "has-session", "-t", f"={name}"], capture_output=True)
    except OSError:
        return False
    return check.returncode == 0


def switch_to(name):
    if not os.environ.get("TMUX"):
        os.execvp("tmux", ["tmux", "attach-session", "-t", f"={name}"])
    tmux("switch-client", "-t", f"={name}")


def kill(name, window_id):
    if window_id:
        tmux("kill-window", "-t", window_id)
    else:
        tmux("kill-session", "-t", f"={name}")


def rename(name, window_id):
    """Ask for a new name on the terminal (fzf hands it over in execute())."""
    if window_id:
        old = tmux("display-message", "-p", "-t", window_id, "#{window_name}").strip()
        what = f"window {paint(f'{name}:{old}', BOLD)}"
    else:
        old = name
        what = f"session {paint(name, BOLD)}"
    sys.stdout.write(f"\n  Rename {what}  {paint('(empty to keep it)', GRAY)}\n")
    try:
        new = input(f"  {paint('❯', MAGENTA)} ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not new or new == old:
        return
    if window_id:
        tmux("rename-window", "-t", window_id, new)
    else:
        # tmux does not allow "." or ":" in session names.
        tmux("rename-session", "-t", f"={name}", re.sub(r"[.:]", "-", new))


def toggle_action():
    """The fzf actions for ctrl-w: switch the label (the mode) and reload the rows."""
    me = shlex.quote(SCRIPT)
    if mode() == "sessions":
        return f"change-input-label({WINDOWS_LABEL})+reload({me} --rows windows)+first"
    return f"change-input-label({SESSIONS_LABEL})+reload({me} --rows sessions)+first"


def main():
    current = current_session()
    os.environ[CURRENT_ENV] = current
    os.environ[CURRENT_WINDOW_ENV] = current_window()
    rows = session_rows()
    me = shlex.quote(SCRIPT)

    fzf = [
        "fzf",
        "--ansi",
        "--layout=reverse",
        "--style=full",
        "--delimiter=\t",
        "--with-nth=3..",
        "--nth=2",
        "--accept-nth=1,2",
        "--tabstop=1",
        "--tiebreak=begin,index",
        "--highlight-line",
        "--prompt=❯ ",
        "--pointer=▌",
        "--ghost=filter, or type a new name",
        f"--input-label={SESSIONS_LABEL}",
        "--header=enter switch/new · ctrl-w windows · ctrl-r rename · ctrl-x kill · ctrl-/ preview\n"
        + (f"current: {current}" if current else "not in tmux: enter attaches"),
        "--color=16,fg+:bold,hl:yellow:bold,hl+:yellow:bold,border:magenta,label:magenta:bold,"
        "prompt:magenta,pointer:magenta,info:bright-black,header:bright-black,ghost:bright-black",
        f"--preview={me} --preview {{1}} {{2}}",
        "--preview-window=right,60%,nowrap,<140(down,55%,nowrap)",
        "--bind=enter:accept-or-print-query",
        f"--bind=ctrl-w:transform({me} --toggle)",
        f"--bind=ctrl-x:execute-silent({me} --kill {{1}} {{2}})+reload({me} --rows)",
        f"--bind=ctrl-r:execute({me} --rename {{1}} {{2}})+reload({me} --rows)",
        "--bind=ctrl-/:toggle-preview",
        "--bind=focus:transform-preview-label(printf ' %s ' {1})",
        f"--bind=load:transform-list-label({me} --list-label)",
    ]
    result = subprocess.run(fzf, input="\n".join(rows), text=True, stdout=subprocess.PIPE)
    # 0: a row was picked. 1: no match, so accept-or-print-query printed the query.
    if result.returncode not in (0, 1):
        return
    picked = result.stdout.strip("\n").split("\n")[-1]
    name, _, window_id = picked.partition("\t")
    name, window_id = name.strip(), window_id.strip()
    if not name:
        return

    if window_id:
        tmux("select-window", "-t", window_id)
    elif not session_exists(name):
        # A typed name that matched nothing. tmux does not allow "." or ":" in names.
        name = re.sub(r"[.:]", "-", name)
        if not session_exists(name):
            tmux("new-session", "-d", "-s", name, "-c", HOME)
    switch_to(name)


if __name__ == "__main__":
    args = sys.argv[1:]
    command = args[0] if args else ""
    if command == "--rows":
        which = args[1] if len(args) > 1 else mode()
        print("\n".join(window_rows() if which == "windows" else session_rows()))
    elif command == "--preview" and len(args) >= 2:
        preview(args[1], args[2] if len(args) > 2 else "")
    elif command == "--toggle":
        print(toggle_action())
    elif command == "--list-label":
        print(f" {os.environ.get('FZF_TOTAL_COUNT', '0')} {mode()} ")
    elif command == "--kill" and len(args) >= 2:
        kill(args[1], args[2] if len(args) > 2 else "")
    elif command == "--rename" and len(args) >= 2:
        rename(args[1], args[2] if len(args) > 2 else "")
    else:
        main()
