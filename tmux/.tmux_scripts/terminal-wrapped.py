#!/usr/bin/env python3
"""Terminal Wrapped: stats on the commands your shells ran (prefix + W, or `wrapped`).

Reads the log that the zsh command hooks in ~/.zshrc write, one command per line:
start time (epoch), duration in seconds, exit status, folder, command (tab-separated).

  terminal-wrapped.py              the last 7 days
  terminal-wrapped.py --days 30    the last 30 days
  terminal-wrapped.py --all        everything in the log
  terminal-wrapped.py --pager      show it in less (the tmux popup uses this)
"""

import argparse
import collections
import datetime
import os
import re
import shutil
import subprocess
import sys
import time

STATE_HOME = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
LOG = os.path.join(STATE_HOME, "zsh", "commands.tsv")
HOME = os.path.expanduser("~")

# Tools whose second word says what was done: `git push`, `gt sync`, `go test`.
TWO_WORDS = {
    "git", "gt", "gh", "go", "npm", "yarn", "pnpm", "bun", "uv", "brew", "docker",
    "tmux", "cargo", "make", "kubectl", "aws", "pip", "pipenv", "stow", "shades",
}
# Runners whose third word is the real command: `uv run inv`, `npm run dev`.
RUNNERS = {("uv", "run"), ("npm", "run"), ("yarn", "run"), ("pnpm", "run"), ("bun", "run"), ("pipenv", "run")}
# Words that only wrap the real command.
WRAPPERS = {"sudo", "time", "noglob", "nocorrect", "command", "builtin", "exec", "nohup"}
# Commands that run until you quit them. They would fill "slowest commands".
INTERACTIVE = {
    "nvim", "vim", "vi", "v", "e", "claude", "agy", "lazygit", "lg", "ssh", "less", "man",
    "top", "btop", "htop", "ts", "notes", "scratch", "serve", "serve_d", "serve_l",
    "serve_job", "debug", "run-env", "watch", "tail", "psql", "python", "python3", "node",
    "tmux", "tas", "fzf", "zsh", "bash", "yazi", "k9s", "npm run dev",
}
TEST_RE = re.compile(r"(^|\s)(test|check|pytest|jest|vitest)(\s|$)|go test|inv (test|integ)|npm run test")
CANCELLED = 130  # Ctrl-C

RESET = "\033[0m"
BOLD, DIM = "1", "2"
RED, GREEN, YELLOW, BLUE, MAGENTA, CYAN, GRAY = "31", "32", "33", "34", "35", "36", "90"
PALETTE = [MAGENTA, BLUE, CYAN, GREEN, YELLOW]

Entry = collections.namedtuple("Entry", "start duration exit cwd cmd")


def paint(text, *codes):
    return f"\033[{';'.join(codes)}m{text}{RESET}"


def visible_len(text):
    return len(re.sub(r"\x1b\[[0-9;]*m", "", text))


def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def human(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds}s"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h"


def bar(value, maximum, width):
    """A horizontal bar with 1/8 steps."""
    if maximum <= 0 or width <= 0:
        return ""
    eighths = round(value / maximum * width * 8)
    whole, rest = divmod(eighths, 8)
    return "█" * whole + ("▏▎▍▌▋▊▉"[rest - 1] if rest else "")


def sparkline(values):
    top = max(values) or 1
    return "".join(" ▁▂▃▄▅▆▇█"[round(v / top * 8)] for v in values)


def short_path(path):
    if path == HOME or path.startswith(HOME + "/"):
        return "~" + path[len(HOME):]
    return path


def clip(text, width):
    return text if len(text) <= width else text[: max(1, width - 1)] + "…"


def read_log(path):
    entries = []
    try:
        with open(path, errors="replace") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t", 4)
                if len(parts) != 5:
                    continue
                start, duration, code = (to_int(p) for p in parts[:3])
                if start is None or duration is None or code is None:
                    continue
                entries.append(Entry(start, duration, code, parts[3], parts[4]))
    except OSError:
        pass
    return entries


def command_key(cmd):
    """What a command line counts as: `gt sync`, `uv run inv`, `nvim`, …"""
    words = cmd.split()
    while words and (words[0] in WRAPPERS or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0])):
        words.pop(0)
    if not words:
        return None
    first = os.path.basename(words[0]) or words[0]
    if len(words) >= 3 and (first, words[1]) in RUNNERS:
        return f"{first} {words[1]} {words[2]}"
    if len(words) >= 2 and first in TWO_WORDS and not words[1].startswith("-"):
        return f"{first} {words[1]}"
    return first


_repo_cache = {}


def repo_root(path):
    """The git checkout (or worktree) a folder is in, else the folder itself."""
    if path not in _repo_cache:
        current = path
        while current and current != "/":
            if os.path.exists(os.path.join(current, ".git")):
                break
            current = os.path.dirname(current)
        else:
            current = path
        _repo_cache[path] = current or path
    return _repo_cache[path]


def is_interactive(key):
    return key in INTERACTIVE or (key or "").split(" ")[0] in INTERACTIVE


class Report:
    def __init__(self, width):
        self.width = width
        self.lines = []

    def add(self, line=""):
        self.lines.append(line)

    def section(self, icon, title):
        self.add()
        self.add(f"  {paint(icon + '  ' + title, BOLD, CYAN)}")

    def ranked(self, rows, color_cycle=True):
        """rows: (label, value, value_text). Labels left, bars scaled to the top value."""
        if not rows:
            self.add(paint("    nothing yet", GRAY))
            return
        label_width = min(max(len(r[0]) for r in rows), 34)
        text_width = max(len(r[2]) for r in rows)
        bar_width = min(48, max(8, self.width - label_width - text_width - 12))
        top = max(r[1] for r in rows)
        for i, (label, value, text) in enumerate(rows):
            color = PALETTE[i % len(PALETTE)] if color_cycle else MAGENTA
            self.add(
                f"    {clip(label, label_width).ljust(label_width)}  "
                f"{paint(text.rjust(text_width), BOLD)}  {paint(bar(value, top, bar_width), color)}"
            )

    def text(self):
        return "\n".join(self.lines) + "\n"


def build(entries, days, everything):
    width = min(shutil.get_terminal_size((100, 40)).columns, 110)
    now = time.time()
    report = Report(width)

    if everything or days is None:
        period = entries
        since = min((e.start for e in entries), default=now)
        title_range = "everything so far"
    else:
        since = now - days * 86400
        period = [e for e in entries if e.start >= since]
        title_range = f"last {days} day{'' if days == 1 else 's'}"
    first_day = datetime.datetime.fromtimestamp(since).strftime("%b %-d")
    today = datetime.datetime.fromtimestamp(now).strftime("%b %-d")

    report.add()
    report.add(f"  {paint(chr(0x1F381) + '  Terminal Wrapped', BOLD, MAGENTA)}")
    report.add(f"  {paint(f'{title_range} · {first_day} – {today}', GRAY)}")
    report.add(f"  {paint('─' * (width - 4), GRAY)}")

    if not period:
        report.add()
        if entries:
            report.add("  No commands in this period. Try `--all`.")
        else:
            report.add("  No commands logged yet.")
            report.add(paint("  The zsh hooks log every command from now on. Open a new shell", GRAY))
            report.add(paint("  (`exec zsh`) and come back after some work.", GRAY))
        return report.text()

    keys = [command_key(e.cmd) for e in period]
    finished = [e for e in period if e.exit != CANCELLED]
    passed = sum(1 for e in finished if e.exit == 0)
    run_time = sum(e.duration for e, k in zip(period, keys) if not is_interactive(k))
    active_days = len({datetime.date.fromtimestamp(e.start) for e in period})

    report.add()
    report.add(
        "  "
        + " · ".join(
            [
                paint(f"{len(period):,}", BOLD, MAGENTA) + " commands",
                paint(human(run_time), BOLD, BLUE) + " of run time",
                paint(f"{passed * 100 // max(1, len(finished))}%", BOLD, GREEN) + " passed",
                paint(str(active_days), BOLD, YELLOW) + f" active day{'' if active_days == 1 else 's'}",
            ]
        )
    )
    if not everything and days:
        before = sum(1 for e in entries if since - days * 86400 <= e.start < since)
        if before:
            change = (len(period) - before) * 100 // before
            arrow = paint("↑", GREEN) if change >= 0 else paint("↓", RED)
            more = "more" if change >= 0 else "fewer"
            report.add(f"  {arrow} " + paint(f"{abs(change)}% {more} commands than the {days} days before", GRAY))

    # Top commands.
    report.section("\U000f0538", "Top commands")
    counts = collections.Counter(k for k in keys if k)
    report.ranked([(k, n, f"{n:,}") for k, n in counts.most_common(10)])

    # Top folders, grouped by repository.
    report.section("\U000f024b", "Top folders")
    folders = collections.Counter(short_path(repo_root(e.cwd)) for e in period)
    report.ranked([(f, n, f"{n:,}") for f, n in folders.most_common(6)], color_cycle=False)

    # When.
    report.section("\U000f0150", "When you work")
    hours = [0] * 24
    weekdays = [0] * 7
    for e in period:
        moment = datetime.datetime.fromtimestamp(e.start)
        hours[moment.hour] += 1
        weekdays[moment.weekday()] += 1
    report.add(f"    {paint('hours', GRAY)}  {paint(sparkline(hours), MAGENTA)}")
    report.add(paint("           0     6     12    18   23", GRAY))
    peak = max(range(24), key=lambda h: hours[h])
    report.add(f"    {paint('peak', GRAY)}   {peak:02d}:00–{(peak + 1) % 24:02d}:00 ({hours[peak]:,} commands)")
    report.add()
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    report.ranked([(names[d], weekdays[d], f"{weekdays[d]:,}") for d in range(7)], color_cycle=False)

    # Slowest commands that end on their own.
    report.section("\U000f051f", "Slowest commands")
    slow = sorted(
        (e for e, k in zip(period, keys) if not is_interactive(k) and e.duration > 0),
        key=lambda e: e.duration,
        reverse=True,
    )[:5]
    if slow:
        for e in slow:
            when = datetime.datetime.fromtimestamp(e.start).strftime("%a %H:%M")
            mark = paint("✓", GREEN) if e.exit == 0 else paint(f"✗ {e.exit}", RED)
            report.add(
                f"    {paint(human(e.duration).rjust(8), BOLD, YELLOW)}  {mark}  "
                f"{clip(e.cmd, width - 34)}  {paint(when, GRAY)}"
            )
    else:
        report.add(paint("    nothing slow yet", GRAY))

    # Failures.
    report.section("\U000f0159", "Most failures")
    failures = collections.Counter(k for e, k in zip(period, keys) if k and e.exit not in (0, CANCELLED))
    rows = []
    for key, failed in failures.most_common(5):
        runs = sum(1 for e, k in zip(period, keys) if k == key and e.exit != CANCELLED)
        rows.append((key, failed, f"{failed}/{runs}"))
    report.ranked(rows, color_cycle=False)

    # Tests.
    report.section("\U000f0668", "Tests")
    tests = [e for e in period if TEST_RE.search(e.cmd)]
    if tests:
        test_finished = [e for e in tests if e.exit != CANCELLED]
        test_passed = sum(1 for e in test_finished if e.exit == 0)
        report.add(
            f"    {len(tests):,} test runs · {paint(human(sum(e.duration for e in tests)), BOLD, BLUE)} waiting"
            f" · {test_passed * 100 // max(1, len(test_finished))}% green"
        )
    else:
        report.add(paint("    no test runs yet", GRAY))

    # Fun facts.
    report.section("✨", "Fun facts")
    facts = []
    late = sum(1 for e in period if datetime.datetime.fromtimestamp(e.start).hour >= 20 or datetime.datetime.fromtimestamp(e.start).hour < 5)
    share = late * 100 // len(period)
    if share >= 15:
        facts.append(f"Night owl: {share}% of your commands ran after 8 pm.")
    else:
        facts.append(f"Day shift: only {share}% of your commands ran after 8 pm.")

    streak_cmd, streak, run_cmd, run = None, 0, None, 0
    for e in period:
        run = run + 1 if e.cmd == run_cmd else 1
        run_cmd = e.cmd
        if run > streak:
            streak_cmd, streak = run_cmd, run
    if streak >= 3:
        facts.append(f"Most stubborn: `{clip(streak_cmd, 50)}` {streak} times in a row.")

    busiest = collections.Counter(datetime.date.fromtimestamp(e.start) for e in period).most_common(1)[0]
    facts.append(f"Busiest day: {busiest[0].strftime('%A %b %-d')}, {busiest[1]:,} commands.")

    earliest = min(period, key=lambda e: datetime.datetime.fromtimestamp(e.start).time())
    early = datetime.datetime.fromtimestamp(earliest.start)
    facts.append(f"Earliest start: {early.strftime('%H:%M')} on {early.strftime('%a %b %-d')}.")

    longest = max(period, key=lambda e: len(e.cmd))
    if len(longest.cmd) > 60:
        facts.append(f"Longest one-liner: {len(longest.cmd)} characters (`{clip(longest.cmd, 40)}`).")

    if counts:
        favorite, uses = counts.most_common(1)[0]
        facts.append(f"Favorite: `{favorite}`, about {uses / max(1, active_days):.0f} times per active day.")
    for fact in facts:
        report.add(f"    {paint('•', MAGENTA)} {fact}")

    report.add()
    report.add(paint(f"  {len(entries):,} commands in the log · {short_path(LOG)}", GRAY))
    return report.text()


def main():
    parser = argparse.ArgumentParser(description="Stats on the commands your shells ran.")
    parser.add_argument("--days", type=int, default=7, help="how many days back (default 7)")
    parser.add_argument("--all", action="store_true", help="everything in the log")
    parser.add_argument("--pager", action="store_true", help="show the report in less")
    args = parser.parse_args()

    text = build(read_log(LOG), max(1, args.days), args.all)
    if args.pager:
        # -+F: stay open even when the report fits, so the tmux popup doesn't flash shut.
        subprocess.run(["less", "-R", "-S", "-+F"], input=text, text=True)
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
