"""Base class and shared UI/tmux helpers for Command Center plugins.

To create a new plugin, drop a .py file into ~/.tmux_scripts/cc_plugins/
defining a subclass of `Plugin`. It will be auto-discovered on startup.
"""

import curses
import os
import re
import subprocess

HOME = os.path.expanduser("~")

SGR_OR_ESC_RE = re.compile(
    r"(\x1b\[[0-9;]*m)"
    r"|\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
)
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def clip(text, width):
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    return text[: max(1, width - 1)] + "…" if width > 1 else text[:1]


def short_path(path):
    if path == HOME or path.startswith(HOME + "/"):
        return "~" + path[len(HOME) :]
    return path


def tmux(*args):
    try:
        return subprocess.run(["tmux", *args], capture_output=True, text=True, cwd=HOME).stdout
    except OSError:
        return ""


def capture_pane_lines(target, max_lines=80):
    raw = tmux("capture-pane", "-e", "-p", "-S", f"-{max_lines}", "-t", target)
    lines = raw.rstrip("\n").split("\n")
    while lines and not ANSI_RE.sub("", lines[-1]).strip():
        lines.pop()
    return lines


def _xterm_256_to_16(idx):
    if idx < 16:
        return idx
    if idx >= 232:
        return 8 if idx < 244 else 7
    idx -= 16
    r, g, b = (idx // 36) % 6, (idx // 6) % 6, idx % 6
    bright = 8 if max(r, g, b) >= 4 else 0
    return ((1 if r >= 2 else 0) | (2 if g >= 2 else 0) | (4 if b >= 2 else 0)) | bright


def _rgb_to_16(r, g, b):
    bright = 8 if max(r, g, b) >= 170 else 0
    return ((1 if r >= 96 else 0) | (2 if g >= 96 else 0) | (4 if b >= 96 else 0)) | bright


def rgb_to_xterm256(r, g, b):
    ri = min(5, max(0, round(r / 255 * 5)))
    gi = min(5, max(0, round(g / 255 * 5)))
    bi = min(5, max(0, round(b / 255 * 5)))
    return 16 + 36 * ri + 6 * gi + bi


def parse_ansi_segments(line):
    line = line.replace("\t", "    ").replace("\r", "")
    fg, bg = -1, -1
    bold = dim = rev = False
    pos = 0

    for m in SGR_OR_ESC_RE.finditer(line):
        if m.start() > pos:
            yield (line[pos : m.start()], fg, bg, bold, dim, rev)
        pos = m.end()
        sgr = m.group(1)
        if not sgr:
            continue
        codes_str = sgr[2:-1]
        if not codes_str:
            fg, bg, bold, dim, rev = -1, -1, False, False, False
            continue
        codes = [to_int(c) or 0 for c in codes_str.split(";")]
        i = 0
        while i < len(codes):
            c = codes[i]
            if c == 0:
                fg, bg, bold, dim, rev = -1, -1, False, False, False
            elif c == 1:
                bold = True
            elif c == 2:
                dim = True
            elif c == 7:
                rev = True
            elif c == 22:
                bold = dim = False
            elif c == 27:
                rev = False
            elif 30 <= c <= 37:
                fg = c - 30
            elif c == 39:
                fg = -1
            elif 40 <= c <= 47:
                bg = c - 40
            elif 49:
                bg = -1
            elif 90 <= c <= 97:
                fg = (c - 90) + 8
            elif 100 <= c <= 107:
                bg = (c - 100) + 8
            elif c in (38, 48) and i + 1 < len(codes):
                is_fg = c == 38
                mode = codes[i + 1]
                mapped = -1
                if mode == 5 and i + 2 < len(codes):
                    mapped = _xterm_256_to_16(codes[i + 2])
                    i += 2
                elif mode == 2 and i + 4 < len(codes):
                    mapped = _rgb_to_16(codes[i + 2], codes[i + 3], codes[i + 4])
                    i += 4
                if is_fg:
                    fg = mapped
                else:
                    bg = mapped
            i += 1
    if pos < len(line):
        yield (line[pos:], fg, bg, bold, dim, rev)


def wrap_ansi_lines(raw_lines, width):
    """Shrink & wrap ANSI lines to fit `width`, collapsing wide spacer gaps."""
    if width <= 4:
        return []
    wrapped = []
    for raw in raw_lines:
        segs = list(parse_ansi_segments(raw))
        condensed = []
        for text, fg, bg, bold, dim, rev in segs:
            t = re.sub(r" {6,}", "  ", text)
            if t:
                condensed.append((t, fg, bg, bold, dim, rev))

        if not condensed:
            wrapped.append([])
            continue

        cur_line = []
        cur_len = 0
        for text, fg, bg, bold, dim, rev in condensed:
            idx = 0
            while idx < len(text):
                space = width - cur_len
                if space <= 0:
                    wrapped.append(cur_line)
                    cur_line = []
                    cur_len = 0
                    space = width
                chunk = text[idx : idx + space]
                cur_line.append((chunk, fg, bg, bold, dim, rev))
                cur_len += len(chunk)
                idx += len(chunk)
        if cur_line:
            wrapped.append(cur_line)
    return wrapped


def safe_addstr(win, y, x, text, attr=0):
    max_y, max_x = win.getmaxyx()
    if y < 0 or y >= max_y or x >= max_x:
        return
    if x < 0:
        text = text[-x:]
        x = 0
    avail = max_x - x
    if avail <= 0 or not text:
        return
    if y == max_y - 1 and avail > 1:
        avail -= 1
    try:
        win.addnstr(y, x, text, avail, attr)
    except curses.error:
        pass


def draw_segments(win, y, x, max_w, segments, cm):
    col = 0
    for text, fg, bg, bold, dim, rev in segments:
        if col >= max_w:
            break
        chunk = text[: max_w - col]
        attr = cm.pair(fg, bg)
        if bold:
            attr |= curses.A_BOLD
        if dim:
            attr |= curses.A_DIM
        if rev:
            attr |= curses.A_REVERSE
        safe_addstr(win, y, x + col, chunk, attr)
        col += len(chunk)


class Plugin:
    """Base class for Command Center right-column plugins."""

    id = "plugin"
    title = "Plugin"
    order = 100
    default_height = 2       # 1 (bottom-right cell) or 2 (full right column)
    run_in_background = False
    refresh_interval = 1.0   # seconds between update() calls

    def __init__(self):
        self.height = self.default_height
        self.last_update = 0.0

    def toggle_height(self):
        self.height = 1 if self.height == 2 else 2
        return self.height

    def update(self, ctx, now, width, height):
        """Fetch/refresh plugin data. Called according to `refresh_interval`."""

    def render(self, win, by, bx, bh, bw, cm, ctx, hit_rects):
        """Render plugin content into the given curses rectangle."""

    def handle_key(self, ch, ctx):
        """Optional key handler when plugin is focused. Return True if handled."""
        return False

    def handle_click(self, action, ctx):
        """Optional click handler for hit_rects registered by this plugin."""
        return False

    def on_background(self):
        """Called when plugin is hidden or dashboard detaches (if not run_in_background)."""

    def on_foreground(self):
        """Called when plugin becomes visible again."""
