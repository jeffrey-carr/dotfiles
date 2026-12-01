#!/usr/bin/env python3
"""Search the scrollback of every tmux pane at once (prefix + /).

Every line of every pane's history and screen is one fzf row, newest first. The
preview shows the lines around the hit. Enter jumps to that pane and puts it in
copy mode on the hit, so the output around it is right there.

  pane-search.py                          open the search (runs fzf)
  pane-search.py --context DIR PANE LINE  print the preview for one row
"""

import os
import re
import shlex
import subprocess
import sys
import tempfile

os.environ["PATH"] = f"/opt/homebrew/bin:/usr/local/bin:{os.environ.get('PATH', '')}"

SCRIPT = os.path.abspath(__file__)
HOME = os.path.expanduser("~")

# Overlay sessions that belong to other bindings. Same filter as session-switcher.py.
HIDDEN_SESSIONS = {"scratch", "tetris"}
HIDDEN_PREFIXES = ("arcade_",)

# Lines shorter than this (prompt arrows, box corners) are noise in the results.
MIN_LENGTH = 3
# tmux copy-mode searches for this much of the line; enough to be unique.
SEARCH_CHARS = 120

RESET = "\033[0m"
BOLD, REVERSE = "1", "7"
YELLOW, MAGENTA, CYAN, GRAY = "33", "35", "36", "90"

PANE_FIELDS = [
    "pane_id",
    "session_name",
    "window_index",
    "window_name",
    "pane_index",
    "pane_current_command",
    "window_activity",
]


def paint(text, *codes):
    return f"\033[{';'.join(codes)}m{text}{RESET}"


def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def tmux(*args):
    try:
        return subprocess.run(["tmux", *args], capture_output=True, text=True, cwd=HOME).stdout
    except OSError:
        return ""


def tmux_rows(args, fields):
    fmt = "\t".join("#{" + field + "}" for field in fields)
    rows = []
    for line in tmux(*args, "-F", fmt).splitlines():
        parts = line.split("\t", len(fields) - 1)
        if len(parts) == len(fields):
            rows.append(dict(zip(fields, parts)))
    return rows


def command_name(cmd):
    cmd = cmd.lstrip("-")
    # Claude Code's process name is its version number, e.g. "2.1.332".
    return "claude" if re.match(r"^\d+\.\d+\.\d+$", cmd) else cmd


def pane_file(folder, pane_id, ext):
    return os.path.join(folder, pane_id.lstrip("%") + ext)


def visible_panes():
    panes = [
        p
        for p in tmux_rows(["list-panes", "-a"], PANE_FIELDS)
        if p["session_name"] not in HIDDEN_SESSIONS
        and not p["session_name"].startswith(HIDDEN_PREFIXES)
    ]
    panes.sort(key=lambda p: to_int(p["window_activity"]) or 0, reverse=True)
    return panes


def capture_all(folder):
    """Save each pane's full capture in `folder` and return the fzf rows.

    A row is `pane_id<TAB>line number<TAB>label<TAB>text`. fzf shows fields 3..
    and the preview and the jump use the first two.
    """
    panes = visible_panes()
    labels = {p["pane_id"]: f"{p['session_name']}:{p['window_index']}.{p['pane_index']}" for p in panes}
    label_width = max((len(label) for label in labels.values()), default=0)

    rows = []
    for pane in panes:
        pane_id = pane["pane_id"]
        lines = tmux("capture-pane", "-p", "-S", "-", "-E", "-", "-t", pane_id).split("\n")
        # The empty screen rows below the prompt; trimming the end keeps line numbers.
        while lines and not lines[-1].strip():
            lines.pop()
        with open(pane_file(folder, pane_id, ".txt"), "w") as f:
            f.write("\n".join(lines))
        with open(pane_file(folder, pane_id, ".meta"), "w") as f:
            f.write(
                f"{labels[pane_id]}\t{pane['window_name']}\t{command_name(pane['pane_current_command'])}"
            )

        label = paint(labels[pane_id].ljust(label_width), GRAY)
        seen = set()
        # Bottom up, so the newest copy of a repeated line is the one that stays.
        for number in range(len(lines) - 1, -1, -1):
            text = lines[number].rstrip()
            key = text.strip()
            if len(key) < MIN_LENGTH or key in seen:
                continue
            seen.add(key)
            rows.append(f"{pane_id}\t{number}\t{label}\t{text}")
    return rows


def context(folder, pane_id, number):
    """The preview: the lines around line `number` of a pane, the hit highlighted."""
    height = to_int(os.environ.get("FZF_PREVIEW_LINES")) or 30
    try:
        with open(pane_file(folder, pane_id, ".txt")) as f:
            lines = f.read().split("\n")
        with open(pane_file(folder, pane_id, ".meta")) as f:
            label, window_name, command = (f.read().split("\t") + ["", "", ""])[:3]
    except OSError:
        print(paint("This pane is gone.", YELLOW))
        return

    header = f"{paint(label, BOLD, MAGENTA)}  {paint(f'{window_name} · {command} · line {number + 1}', GRAY)}"
    room = max(1, height - 2)
    start = max(0, min(number - room // 2, len(lines) - room))
    number_width = len(str(start + room))
    out = [header, ""]
    for i in range(start, min(len(lines), start + room)):
        gutter = paint(str(i + 1).rjust(number_width), GRAY)
        if i == number:
            out.append(f"{gutter} {paint(lines[i] or ' ', REVERSE, YELLOW)}")
        else:
            out.append(f"{gutter} {lines[i]}")
    sys.stdout.write("\n".join(out) + "\n")


def jump(folder, pane_id, number):
    try:
        with open(pane_file(folder, pane_id, ".txt")) as f:
            text = f.read().split("\n")[number].strip()
    except (OSError, IndexError):
        text = ""

    session = tmux("display-message", "-p", "-t", pane_id, "#{session_name}").strip()
    if not session:
        return
    tmux("select-window", "-t", pane_id)
    tmux("select-pane", "-t", pane_id)
    if text:
        # Copy mode starts at the bottom, so searching back lands on the newest copy of
        # the line, which is the one the row came from (older copies were dropped).
        tmux("copy-mode", "-t", pane_id)
        tmux("send-keys", "-t", pane_id, "-X", "search-backward-text", text[:SEARCH_CHARS])

    if os.environ.get("TMUX"):
        tmux("switch-client", "-t", f"={session}")
    else:
        os.execvp("tmux", ["tmux", "attach-session", "-t", f"={session}"])


def main():
    me = shlex.quote(SCRIPT)
    with tempfile.TemporaryDirectory(prefix="pane-search-") as folder:
        rows = capture_all(folder)
        where = shlex.quote(folder)
        fzf = [
            "fzf",
            "--ansi",
            "--exact",
            "--layout=reverse",
            "--style=full",
            "--delimiter=\t",
            "--with-nth=3..",
            "--accept-nth=1,2",
            "--tabstop=1",
            "--scheme=history",
            "--highlight-line",
            "--prompt=❯ ",
            "--pointer=▌",
            "--ghost=text from any pane: an error, a URL, a PR link…",
            "--input-label= 󰍉 Search all panes ",
            "--header=enter jump · ctrl-/ preview · exact match ('word for fuzzy)",
            "--color=16,fg+:bold,hl:yellow:bold,hl+:yellow:bold,border:magenta,label:magenta:bold,"
            "prompt:magenta,pointer:magenta,info:bright-black,header:bright-black,ghost:bright-black",
            f"--preview={me} --context {where} {{1}} {{2}}",
            "--preview-window=down,50%,nowrap",
            "--bind=ctrl-/:toggle-preview",
            "--bind=load:transform-list-label(printf ' %s lines ' \"$FZF_TOTAL_COUNT\")",
        ]
        result = subprocess.run(fzf, input="\n".join(rows), text=True, stdout=subprocess.PIPE)
        if result.returncode != 0:
            return
        parts = result.stdout.strip("\n").split("\t")
        if len(parts) >= 2 and to_int(parts[1]) is not None:
            jump(folder, parts[0], int(parts[1]))


if __name__ == "__main__":
    if len(sys.argv) >= 5 and sys.argv[1] == "--context":
        context(sys.argv[2], sys.argv[3], to_int(sys.argv[4]) or 0)
    else:
        main()
