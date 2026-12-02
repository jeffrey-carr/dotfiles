#!/usr/bin/env python3
"""Live Tmux Command Center — Modular 3x2 Dashboard with Auto-Discovered Plugins.

Bound to prefix + Space in ~/.tmux.conf (lives in its own persistent `command-center`
tmux session), and launchable outside tmux via `tcc`.

Drop new plugins into ~/.tmux_scripts/cc_plugins/<name>.py subclassing Plugin.

  command-center.py          launch the interactive dashboard
  command-center.py --dump   print collected session state as JSON and exit
"""

import curses
import json
import locale
import os
import re
import subprocess
import sys
import time

sys.dont_write_bytecode = True

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

os.environ["PATH"] = f"/opt/homebrew/bin:/usr/local/bin:{os.environ.get('PATH', '')}"

from cc_plugins import load_plugins
from cc_plugins.base import (
    ANSI_RE,
    HOME,
    capture_pane_lines,
    clip,
    draw_segments,
    safe_addstr,
    short_path,
    tmux,
    to_int,
    wrap_ansi_lines,
)

REFRESH_MS = 1000
DETACHED_SLEEP_MS = 1500
GIT_CACHE_TTL = 4.0

HIDDEN_SESSIONS = {
    "scratch",
    "tetris",
    "command-center",
    "command-center-btop",
}
HIDDEN_PREFIXES = ("arcade_",)
SHELLS = {"zsh", "bash", "fish", "sh"}
VERSION_NAME = re.compile(r"^\d+\.\d+\.\d+$")

ICONS = {
    "shell": "",
    "nvim": "",
    "vim": "",
    "claude": "\U000f06a9",
    "agy": "\U000f06a9",
    "lazygit": "",
    "git": "",
    "go": "",
    "python": "",
    "python3": "",
    "node": "",
    "bun": "",
    "ssh": "\U000f048b",
    "btop": "",
    "htop": "",
    "less": "",
    "man": "",
    "docker": "\U000f0868",
    "psql": "\U000f01bc",
}
DEFAULT_ICON = "\U000f018d"
BELL_ICON = "\U000f009e"
BRANCH_ICON = ""

PANE_FIELDS = [
    "session_name",
    "session_windows",
    "session_attached",
    "session_last_attached",
    "session_activity",
    "session_alerts",
    "window_id",
    "window_index",
    "window_name",
    "window_active",
    "window_bell_flag",
    "window_activity",
    "window_panes",
    "pane_id",
    "pane_index",
    "pane_active",
    "pane_current_command",
    "pane_current_path",
]


def tmux_rows(args, fields):
    fmt = "\t".join("#{" + f + "}" for f in fields)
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


def short_ago(ts, now):
    if ts is None:
        return ""
    return "now" if now - ts < 60 else span(now - ts)


def command_name(cmd):
    cmd = (cmd or "").lstrip("-")
    if VERSION_NAME.match(cmd):
        return "claude"
    return cmd or "?"


def is_agent_cmd(cmd_name):
    return cmd_name in {"claude", "agy"}


def command_icon(name):
    if name in SHELLS:
        return ICONS["shell"]
    return ICONS.get(name, DEFAULT_ICON)


def hidden(session_name):
    return session_name in HIDDEN_SESSIONS or session_name.startswith(HIDDEN_PREFIXES)


def current_tmux_session():
    if not os.environ.get("TMUX"):
        return ""
    return tmux("display-message", "-p", "#S").strip()


class GitSummaryCache:
    def __init__(self, ttl=GIT_CACHE_TTL):
        self.ttl = ttl
        self._cache = {}

    def get(self, path, now):
        entry = self._cache.get(path)
        if entry and now - entry[0] < self.ttl:
            return entry[1]
        info = self._fetch(path)
        self._cache[path] = (now, info)
        return info

    @staticmethod
    def _fetch(path):
        if not path or not os.path.isdir(path):
            return ""
        try:
            res = subprocess.run(
                ["git", "-C", path, "status", "--porcelain=v2", "--branch"],
                capture_output=True,
                text=True,
                timeout=0.5,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        if res.returncode != 0:
            return ""
        branch, ahead, behind, changed = "", 0, 0, 0
        for line in res.stdout.splitlines():
            if line.startswith("# branch.head "):
                branch = line[len("# branch.head ") :]
            elif line.startswith("# branch.ab "):
                parts = line.split()
                if len(parts) >= 4:
                    ahead = abs(to_int(parts[2]) or 0)
                    behind = abs(to_int(parts[3]) or 0)
            elif line and not line.startswith("#"):
                changed += 1
        if not branch:
            return ""
        parts = [f"{BRANCH_ICON} {clip(branch, 18)}"]
        if ahead:
            parts.append(f"↑{ahead}")
        if behind:
            parts.append(f"↓{behind}")
        if changed:
            parts.append(f"±{changed}")
        return " ".join(parts)


def collect_sessions(git_cache, now, self_pane_id=""):
    rows = tmux_rows(["list-panes", "-a"], PANE_FIELDS)
    by_session = {}
    for r in rows:
        sname = r["session_name"]
        if hidden(sname):
            continue
        if self_pane_id and r["pane_id"] == self_pane_id:
            continue
        if r["window_name"] == "command-center":
            continue
        by_session.setdefault(sname, []).append(r)

    sessions = []
    for sname, panes in by_session.items():
        windows = sorted(
            (p for p in panes if p["pane_active"] == "1"),
            key=lambda p: to_int(p["window_index"]) or 0,
        )
        if not windows:
            windows = [panes[0]]

        win_infos = [
            {
                "pane": wp,
                "needs_you": wp["window_bell_flag"] == "1",
                "cmd": command_name(wp["pane_current_command"]),
            }
            for wp in windows
        ]

        needs_you = bool(panes[0]["session_alerts"]) or any(w["needs_you"] for w in win_infos)
        has_agent = any(is_agent_cmd(w["cmd"]) for w in win_infos)
        alert_win = next((w for w in win_infos if w["needs_you"]), None)
        active_win = next((w for w in win_infos if w["pane"]["window_active"] == "1"), win_infos[0])
        focus_win = alert_win or active_win

        first = panes[0]
        sessions.append(
            {
                "name": sname,
                "needs_you": needs_you,
                "has_agent": has_agent,
                "windows_count": to_int(first["session_windows"]) or len(win_infos),
                "attached": (to_int(first["session_attached"]) or 0) > 0,
                "last_attached": to_int(first["session_last_attached"]) or 0,
                "activity": to_int(first["session_activity"]) or 0,
                "windows": win_infos,
                "focus_win": focus_win,
                "git": git_cache.get(focus_win["pane"]["pane_current_path"], now),
                "path": focus_win["pane"]["pane_current_path"],
            }
        )

    sessions.sort(
        key=lambda s: (
            not s["needs_you"],
            -(s["last_attached"] or s["activity"]),
            -s["activity"],
            s["name"],
        )
    )
    return sessions


class ColorManager:
    def __init__(self):
        curses.start_color()
        try:
            curses.use_default_colors()
            self.default_bg = -1
        except curses.error:
            self.default_bg = 0
        self._pairs = {}
        self._next_pair = 1

    def pair(self, fg=-1, bg=-1):
        if fg < -1 or fg >= curses.COLORS:
            fg = -1
        if bg < -1 or bg >= curses.COLORS:
            bg = -1
        key = (fg, bg)
        if key in self._pairs:
            return curses.color_pair(self._pairs[key])
        if self._next_pair >= curses.COLOR_PAIRS:
            return 0
        pid = self._next_pair
        self._next_pair += 1
        try:
            curses.init_pair(pid, fg, bg)
            self._pairs[key] = pid
            return curses.color_pair(pid)
        except curses.error:
            return 0


def draw_box(win, y, x, h, w, title="", border_attr=0, title_attr=0):
    if h < 2 or w < 2:
        return
    safe_addstr(win, y, x, "╭" + "─" * (w - 2) + "╮", border_attr)
    for row in range(y + 1, y + h - 1):
        safe_addstr(win, row, x, "│", border_attr)
        safe_addstr(win, row, x + w - 1, "│", border_attr)
    safe_addstr(win, y + h - 1, x, "╰" + "─" * (w - 2) + "╯", border_attr)
    if title and w > 6:
        t = clip(title, w - 4)
        safe_addstr(win, y, x + 2, f" {t} ", title_attr or border_attr)


class PluginContext:
    """Shared context passed to plugins on update/render/input."""

    def __init__(self, cc):
        self._cc = cc

    @property
    def selected_session(self):
        return self._cc.selected_session()

    @property
    def sessions(self):
        return self._cc.sessions


class CommandCenter:
    def __init__(self, stdscr):
        self.stdscr = stdscr
        self.cm = ColorManager()
        self.git_cache = GitSummaryCache()
        self.self_pane_id = os.environ.get("TMUX_PANE", "")
        self.current_session = current_tmux_session()

        self.plugins = load_plugins()
        # Two right-column slots: slot 0 (top-right) & slot 1 (bottom-right)
        clock_idx = next((i for i, p in enumerate(self.plugins) if p.id == "clock"), 0)
        spot_idx = next((i for i, p in enumerate(self.plugins) if p.id == "spotify"), min(1, len(self.plugins) - 1))
        self.slot_plugin_idx = [clock_idx, spot_idx]
        self.plugin_slot = 1  # focused slot in right column (0=top, 1=bottom)
        self.show_plugins = True
        self.ctx = PluginContext(self)

        self.agents_only = False
        self.filter_text = ""
        self.prompt_mode = None  # None | "filter" | "new" | "rename" | "kill"
        self.prompt_buf = ""

        self.focus_kind = "session"  # "session" | "plugin"
        self.selected_idx = 0
        self.sessions = []
        self.visible = []
        self.hit_rects = []
        self.last_click = (0.0, None)
        self._plugin_dims = (60, 30)

    def active_plugin(self, slot=None):
        if not self.show_plugins or not self.plugins:
            return None
        s = self.plugin_slot if slot is None else slot
        return self.plugins[self.slot_plugin_idx[s]]

    def visible_plugins(self):
        """Return list of (slot, plugin) currently displayed in the right column."""
        if not self.show_plugins or not self.plugins:
            return []
        focused_p = self.active_plugin(self.plugin_slot)
        if focused_p.height == 2:
            return [(self.plugin_slot, focused_p)]
        return [(0, self.active_plugin(0)), (1, self.active_plugin(1))]

    def page_size(self):
        return 6 if not self.show_plugins or not self.plugins else 4

    def refresh_data(self):
        now = time.time()
        self.sessions = collect_sessions(self.git_cache, now, self_pane_id=self.self_pane_id)
        q = self.filter_text.lower().strip()
        vis = []
        for s in self.sessions:
            if self.agents_only and not (s["has_agent"] or s["needs_you"]):
                continue
            if q:
                hay = f"{s['name']} {s['path']} {s['focus_win']['cmd']} {s['git']}".lower()
                if q not in hay:
                    continue
            vis.append(s)
        self.visible = vis
        if self.selected_idx >= len(self.visible):
            self.selected_idx = max(0, len(self.visible) - 1)

        shown = {p for _, p in self.visible_plugins()}
        pw, ph = self._plugin_dims
        for p in self.plugins:
            if p not in shown and not p.run_in_background:
                continue
            if (now - p.last_update) >= p.refresh_interval:
                p.last_update = now
                p.update(self.ctx, now, pw, ph)

    def selected_session(self):
        if 0 <= self.selected_idx < len(self.visible):
            return self.visible[self.selected_idx]
        return None

    def draw_header(self, w, now):
        needs = sum(1 for s in self.sessions if s["needs_you"])
        agents = sum(1 for s in self.sessions if s["has_agent"])

        safe_addstr(
            self.stdscr,
            0,
            1,
            "󰇄 COMMAND CENTER",
            self.cm.pair(curses.COLOR_MAGENTA, -1) | curses.A_BOLD,
        )
        x = 20
        if needs:
            txt = f" {BELL_ICON} {needs} NEED YOU "
            safe_addstr(
                self.stdscr,
                0,
                x,
                txt,
                self.cm.pair(curses.COLOR_BLACK, curses.COLOR_RED) | curses.A_BOLD,
            )
            x += len(txt) + 1
        if agents:
            txt = f"\U000f06a9 {agents} agent{'' if agents == 1 else 's'}"
            safe_addstr(self.stdscr, 0, x, txt, self.cm.pair(curses.COLOR_CYAN, -1))
            x += len(txt) + 2
        if not self.show_plugins:
            safe_addstr(
                self.stdscr,
                0,
                x,
                "[SESSIONS ONLY]",
                self.cm.pair(curses.COLOR_CYAN, -1) | curses.A_BOLD,
            )
            x += 16
        if self.agents_only:
            safe_addstr(
                self.stdscr,
                0,
                x,
                "[AGENTS ONLY]",
                self.cm.pair(curses.COLOR_GREEN, -1) | curses.A_BOLD,
            )
            x += 14
        if self.filter_text and self.prompt_mode != "filter":
            ft = f"[/{clip(self.filter_text, 16)}]"
            safe_addstr(self.stdscr, 0, x, ft, self.cm.pair(curses.COLOR_YELLOW, -1))

        ps = self.page_size()
        page = self.selected_idx // ps
        pages = max(1, (len(self.visible) + ps - 1) // ps)
        page_str = f"Page {page + 1}/{pages} (PgUp/PgDn) · " if pages > 1 else ""
        clock = time.strftime("%H:%M:%S", time.localtime(now))
        right = f"{page_str}{len(self.visible)}/{len(self.sessions)} sessions · {clock} "
        if w > len(right) + 2:
            safe_addstr(self.stdscr, 0, w - len(right), right, self.cm.pair(8, -1))

    def draw_footer(self, h, w):
        y = h - 1
        if self.prompt_mode == "filter":
            safe_addstr(
                self.stdscr,
                y,
                1,
                f"Filter: {self.prompt_buf}▏  (Enter apply · Esc clear)",
                self.cm.pair(curses.COLOR_YELLOW, -1) | curses.A_BOLD,
            )
        elif self.prompt_mode == "new":
            safe_addstr(
                self.stdscr,
                y,
                1,
                f"New session name: {self.prompt_buf}▏  (Enter create · Esc cancel)",
                self.cm.pair(curses.COLOR_GREEN, -1) | curses.A_BOLD,
            )
        elif self.prompt_mode == "rename":
            s = self.selected_session()
            sname = s["name"] if s else ""
            safe_addstr(
                self.stdscr,
                y,
                1,
                f"Rename '{sname}' to: {self.prompt_buf}▏  (Enter save · Esc cancel)",
                self.cm.pair(curses.COLOR_CYAN, -1) | curses.A_BOLD,
            )
        elif self.prompt_mode == "kill":
            s = self.selected_session()
            sname = s["name"] if s else ""
            safe_addstr(
                self.stdscr,
                y,
                1,
                f"Kill session '{sname}'? [y/N]",
                self.cm.pair(curses.COLOR_RED, -1) | curses.A_BOLD,
            )
        else:
            ps = self.page_size()
            help_txt = (
                f" ⏎/1-{ps} jump · hjkl nav · [/] plugin · v 1/2-cell · w hide plugins · "
                "a agents · / filter · n new · r rename · x kill · q back"
            )
            safe_addstr(self.stdscr, y, 0, clip(help_txt, w - 1), self.cm.pair(8, -1))

    def draw_session_tile(self, idx, hotkey, ty, tx, th, tw, now):
        s = self.visible[idx]
        sel = self.focus_kind == "session" and idx == self.selected_idx
        self.hit_rects.append((ty, tx, ty + th, tx + tw, "session", idx))

        if s["needs_you"]:
            b_attr = self.cm.pair(curses.COLOR_RED, -1) | curses.A_BOLD
            title_attr = b_attr
        elif sel:
            b_attr = self.cm.pair(curses.COLOR_MAGENTA, -1) | curses.A_BOLD
            title_attr = b_attr
        else:
            b_attr = self.cm.pair(8, -1)
            title_attr = self.cm.pair(curses.COLOR_CYAN, -1)

        fw = s["focus_win"]
        age = short_ago(s["activity"], now)
        alert_prefix = f"{BELL_ICON} NEEDS YOU · " if s["needs_you"] else ""
        git_part = f" · {s['git']}" if s["git"] else ""
        title = (
            f"{alert_prefix}[{hotkey}] {s['name']} · "
            f"{command_icon(fw['cmd'])} {fw['cmd']}{git_part} · {age}"
        )
        draw_box(self.stdscr, ty, tx, th, tw, title=title, border_attr=b_attr, title_attr=title_attr)

        body_h = max(0, th - 2)
        body_w = max(1, tw - 4)
        raw_lines = capture_pane_lines(fw["pane"]["pane_id"], max_lines=max(40, body_h * 2))
        wrapped = wrap_ansi_lines(raw_lines, body_w)
        tail = wrapped[-body_h:] if body_h > 0 else []
        for li, segs in enumerate(tail):
            draw_segments(self.stdscr, ty + 1 + li, tx + 2, body_w, segs, self.cm)

    def draw_plugin_tile(self, slot, plugin, ty, tx, th, tw):
        focused = self.focus_kind == "plugin" and self.plugin_slot == slot
        b_attr = (
            self.cm.pair(curses.COLOR_MAGENTA, -1) | curses.A_BOLD
            if focused
            else self.cm.pair(8, -1)
        )
        title_attr = (
            self.cm.pair(curses.COLOR_MAGENTA, -1) | curses.A_BOLD
            if focused
            else self.cm.pair(curses.COLOR_CYAN, -1)
        )
        bg_tag = " · bg" if plugin.run_in_background else ""
        size_tag = f"{plugin.height}c"
        title = f"◀ {plugin.title} ({size_tag}{bg_tag}) ▶"
        draw_box(self.stdscr, ty, tx, th, tw, title=title, border_attr=b_attr, title_attr=title_attr)

        self.hit_rects.append((ty, tx + 1, ty + 1, tx + 6, "w_prev", slot))
        self.hit_rects.append((ty, max(tx + 7, tx + len(title) - 2), ty + 1, tx + tw - 1, "w_next", slot))
        self.hit_rects.append((ty + 1, tx, ty + th, tx + tw, "plugin", slot))

        bx = tx + 2
        by = ty + 1
        bw = max(1, tw - 4)
        bh = max(0, th - 2)
        self._plugin_dims = (bw, bh)
        if bh > 0 and bw > 4:
            plugin.render(self.stdscr, by, bx, bh, bw, self.cm, self.ctx, self.hit_rects)

    def render(self):
        self.stdscr.erase()
        h, w = self.stdscr.getmaxyx()
        if h < 10 or w < 45:
            safe_addstr(self.stdscr, 0, 0, "Terminal too small for 3x2 grid", curses.A_BOLD)
            self.stdscr.refresh()
            return
        now = time.time()
        self.draw_header(w, now)
        self.hit_rects = []

        body_top = 1
        body_h = h - 2
        row_h = body_h // 2

        vis_plugins = self.visible_plugins()
        if vis_plugins and w >= 120:
            ww = max(64, w // 3)
            col_w = (w - ww) // 2
            col_xs = [0, col_w, 2 * col_w]
            col_ws = [col_w, col_w, w - 2 * col_w]
        else:
            col_w = w // 3
            col_xs = [0, col_w, 2 * col_w]
            col_ws = [col_w, col_w, w - 2 * col_w]

        ps = self.page_size()
        page = self.selected_idx // ps
        start = page * ps

        # Left 2 columns (slots 0..3 -> 2x2)
        for slot in range(4):
            idx = start + slot
            r = slot // 2
            c = slot % 2
            ty = body_top + r * row_h
            th = row_h if r == 0 else (body_top + body_h - ty)
            if idx < len(self.visible):
                self.draw_session_tile(idx, slot + 1, ty, col_xs[c], th, col_ws[c], now)
            else:
                draw_box(self.stdscr, ty, col_xs[c], th, col_ws[c], title="(empty)", border_attr=self.cm.pair(8, -1))

        # Right column (col 2)
        rx = col_xs[2]
        rw = col_ws[2]
        if not vis_plugins:
            for r, slot in ((0, 4), (1, 5)):
                idx = start + slot
                ty = body_top + r * row_h
                th = row_h if r == 0 else (body_top + body_h - ty)
                if idx < len(self.visible):
                    self.draw_session_tile(idx, slot + 1, ty, rx, th, rw, now)
                else:
                    draw_box(self.stdscr, ty, rx, th, rw, title="(empty)", border_attr=self.cm.pair(8, -1))
        elif len(vis_plugins) == 1:
            slot, plugin = vis_plugins[0]
            self.draw_plugin_tile(slot, plugin, body_top, rx, body_h, rw)
        else:
            bot_y = body_top + row_h
            bot_h = body_top + body_h - bot_y
            self.draw_plugin_tile(0, vis_plugins[0][1], body_top, rx, row_h, rw)
            self.draw_plugin_tile(1, vis_plugins[1][1], bot_y, rx, bot_h, rw)

        self.draw_footer(h, w)
        self.stdscr.refresh()

    def _scroll_plugin(self, delta, slot=None):
        if not self.plugins:
            return
        s = self.plugin_slot if slot is None else slot
        old = self.plugins[self.slot_plugin_idx[s]]
        if not old.run_in_background:
            old.on_background()
        self.slot_plugin_idx[s] = (self.slot_plugin_idx[s] + delta) % len(self.plugins)
        new_p = self.plugins[self.slot_plugin_idx[s]]
        new_p.on_foreground()
        new_p.last_update = 0.0
        self.refresh_data()

    def _toggle_plugins_visible(self):
        old_ps = self.page_size()
        old_page = self.selected_idx // old_ps
        self.show_plugins = not self.show_plugins
        new_ps = self.page_size()
        if self.visible:
            self.selected_idx = min(self.selected_idx, old_page * new_ps + new_ps - 1, len(self.visible) - 1)
        if not self.show_plugins:
            self.focus_kind = "session"
            for p in self.plugins:
                if not p.run_in_background:
                    p.on_background()
        else:
            for _, p in self.visible_plugins():
                p.on_foreground()
                p.last_update = 0.0
            self.refresh_data()

    def _toggle_plugin_height(self):
        p = self.active_plugin()
        if not p:
            return
        p.toggle_height()
        p.last_update = 0.0
        self.refresh_data()

    def _is_attached(self):
        if self.current_session != "command-center":
            return True
        return tmux("display-message", "-p", "-t", "command-center", "#{session_attached}").strip() != "0"

    def _jump_to_session(self, idx):
        if not (0 <= idx < len(self.visible)):
            return None
        s = self.visible[idx]
        win_id = s["focus_win"]["pane"]["window_id"]
        if self.current_session == "command-center":
            switch_to(s["name"], win_id)
            return None
        return ("jump", s["name"], win_id)

    def _handle_prompt_key(self, ch):
        if self.prompt_mode == "kill":
            if ch in (ord("y"), ord("Y")):
                s = self.selected_session()
                if s:
                    tmux("kill-session", "-t", f"={s['name']}")
                self.prompt_mode = None
                self.refresh_data()
            else:
                self.prompt_mode = None
            return

        if ch == 27:
            if self.prompt_mode == "filter":
                self.filter_text = ""
            self.prompt_mode = None
            self.prompt_buf = ""
            self.refresh_data()
            return

        if ch in (10, 13, curses.KEY_ENTER):
            val = self.prompt_buf.strip()
            if self.prompt_mode == "new" and val:
                clean = re.sub(r"[.:]", "-", val)
                tmux("new-session", "-d", "-s", clean, "-c", HOME)
            elif self.prompt_mode == "rename" and val:
                s = self.selected_session()
                if s:
                    clean = re.sub(r"[.:]", "-", val)
                    tmux("rename-session", "-t", f"={s['name']}", clean)
            elif self.prompt_mode == "filter":
                self.filter_text = val
            self.prompt_mode = None
            self.prompt_buf = ""
            self.refresh_data()
            return

        if ch in (curses.KEY_BACKSPACE, 127, 8):
            self.prompt_buf = self.prompt_buf[:-1]
            if self.prompt_mode == "filter":
                self.filter_text = self.prompt_buf
                self.refresh_data()
            return

        if 32 <= ch <= 126:
            self.prompt_buf += chr(ch)
            if self.prompt_mode == "filter":
                self.filter_text = self.prompt_buf
                self.refresh_data()

    def _handle_mouse(self):
        try:
            _, mx, my, _, bstate = curses.getmouse()
        except curses.error:
            return None
        if bstate & curses.BUTTON4_PRESSED:
            self.move_session(-1)
            return None
        if bstate & getattr(curses, "BUTTON5_PRESSED", 0):
            self.move_session(1)
            return None
        if bstate & (curses.BUTTON1_CLICKED | curses.BUTTON1_DOUBLE_CLICKED | curses.BUTTON1_PRESSED):
            for y1, x1, y2, x2, kind, val in self.hit_rects:
                if y1 <= my < y2 and x1 <= mx < x2:
                    if kind == "w_prev":
                        self.focus_kind = "plugin"
                        self.plugin_slot = val
                        self._scroll_plugin(-1, val)
                        return None
                    if kind == "w_next":
                        self.focus_kind = "plugin"
                        self.plugin_slot = val
                        self._scroll_plugin(1, val)
                        return None
                    if kind == "plugin":
                        self.focus_kind = "plugin"
                        self.plugin_slot = val
                        return None
                    if kind == "session":
                        now = time.time()
                        is_double = (bstate & curses.BUTTON1_DOUBLE_CLICKED) or (
                            val == self.last_click[1] and (now - self.last_click[0]) < 0.45
                        )
                        self.last_click = (now, val)
                        self.focus_kind = "session"
                        self.selected_idx = val
                        if is_double:
                            return self._jump_to_session(val)
                        return None
                    p = self.active_plugin()
                    if p and p.handle_click(kind, self.ctx):
                        return None
        return None

    def _move_grid(self, dr, dc):
        """Move focus by (dr, dc) across the 3x2 grid."""
        ps = self.page_size()
        page = self.selected_idx // ps
        start = page * ps
        vis_plugins = self.visible_plugins()

        if self.focus_kind == "plugin":
            r, c = (self.plugin_slot if len(vis_plugins) == 2 else 0), 2
        else:
            slot = self.selected_idx % ps
            if slot < 4:
                r, c = slot // 2, slot % 2
            else:
                r, c = slot - 4, 2

        if self.focus_kind == "session" and dr != 0:
            if r + dr > 1:
                next_start = start + ps
                if next_start < len(self.visible):
                    self.selected_idx = min(len(self.visible) - 1, next_start + min(c, 1))
                return
            if r + dr < 0 and page > 0:
                prev_start = start - ps
                self.selected_idx = prev_start + 2 + min(c, 1)
                return

        if self.focus_kind == "plugin" and dr != 0 and len(vis_plugins) == 2:
            self.plugin_slot = 1 - self.plugin_slot
            return

        nr, nc = max(0, min(1, r + dr)), max(0, min(2, c + dc))
        if (nr, nc) == (r, c):
            return

        if nc == 2 and vis_plugins:
            self.focus_kind = "plugin"
            if len(vis_plugins) == 2:
                self.plugin_slot = nr
            return

        if nc == 2:
            target = start + 4 + nr
            if target < len(self.visible):
                self.focus_kind = "session"
                self.selected_idx = target
            return

        target = start + nr * 2 + nc
        if target < len(self.visible):
            self.focus_kind = "session"
            self.selected_idx = target
        elif nr == 1 and start + nc < len(self.visible):
            self.focus_kind = "session"
            self.selected_idx = start + nc
        elif c == 2 and self.visible:
            self.focus_kind = "session"
            self.selected_idx = min(len(self.visible) - 1, start + 3)

    def move_session(self, delta):
        if not self.visible:
            return
        self.selected_idx = max(0, min(len(self.visible) - 1, self.selected_idx + delta))

    def run(self):
        curses.curs_set(0)
        self.stdscr.timeout(REFRESH_MS)
        self.stdscr.keypad(True)
        try:
            curses.mousemask(curses.ALL_MOUSE_EVENTS)
        except curses.error:
            pass

        self.refresh_data()
        was_attached = True

        while True:
            attached = self._is_attached()
            if not attached:
                if was_attached:
                    for p in self.plugins:
                        if not p.run_in_background:
                            p.on_background()
                    self.stdscr.timeout(DETACHED_SLEEP_MS)
                    was_attached = False
                ch = self.stdscr.getch()
                if ch == -1:
                    continue
            elif not was_attached:
                self.stdscr.timeout(REFRESH_MS)
                was_attached = True
                p = self.active_plugin()
                if p:
                    p.on_foreground()
                    p.last_update = 0.0
                self.refresh_data()

            self.render()
            ch = self.stdscr.getch()
            if ch == -1:
                self.refresh_data()
                continue

            if ch == curses.KEY_RESIZE:
                continue

            if ch == curses.KEY_MOUSE:
                act = self._handle_mouse()
                if act:
                    return act
                continue

            if self.prompt_mode is not None:
                self._handle_prompt_key(ch)
                continue

            if ch in (ord("q"), 27):
                if self.current_session == "command-center":
                    tmux("switch-client", "-l")
                    continue
                return None

            if ch in (10, 13, curses.KEY_ENTER):
                if self.focus_kind == "plugin" and self.active_plugin():
                    self.active_plugin().handle_key(ch, self.ctx)
                else:
                    act = self._jump_to_session(self.selected_idx)
                    if act:
                        return act
                continue

            ps = self.page_size()
            if ord("1") <= ch <= ord("0") + ps:
                page = self.selected_idx // ps
                target_idx = page * ps + (ch - ord("1"))
                act = self._jump_to_session(target_idx)
                if act:
                    return act
                continue

            if ch == 9:  # Tab
                if self.show_plugins:
                    self.focus_kind = "plugin" if self.focus_kind == "session" else "session"
            elif ch in (ord("l"), curses.KEY_RIGHT):
                if self.focus_kind == "plugin":
                    self._scroll_plugin(1)
                else:
                    self._move_grid(0, 1)
            elif ch in (ord("h"), curses.KEY_LEFT):
                if self.focus_kind == "plugin":
                    self._move_grid(0, -1)
                else:
                    self._move_grid(0, -1)
            elif ch in (ord("j"), curses.KEY_DOWN):
                self._move_grid(1, 0)
            elif ch in (ord("k"), curses.KEY_UP):
                self._move_grid(-1, 0)

            # Plugin controls
            elif ch in (ord("["), ord(",")):
                if self.show_plugins:
                    self._scroll_plugin(-1)
            elif ch in (ord("]"), ord(".")):
                if self.show_plugins:
                    self._scroll_plugin(1)
            elif ch in (ord("{"), ord(";")):
                if self.show_plugins:
                    self._scroll_plugin(-1, 0)
            elif ch in (ord("}"), ord("'")):
                if self.show_plugins:
                    self._scroll_plugin(1, 0)
            elif ch == ord("v"):
                self._toggle_plugin_height()
            elif ch == ord("w"):
                self._toggle_plugins_visible()
            elif ch == curses.KEY_NPAGE:
                if (self.selected_idx // ps + 1) * ps < len(self.visible):
                    self.selected_idx = (self.selected_idx // ps + 1) * ps
                    self.focus_kind = "session"
            elif ch == curses.KEY_PPAGE:
                if self.selected_idx >= ps:
                    self.selected_idx = (self.selected_idx // ps - 1) * ps
                    self.focus_kind = "session"
            elif self.active_plugin() and self.active_plugin().handle_key(ch, self.ctx):
                pass

            # Session management
            elif ch == ord("a"):
                self.agents_only = not self.agents_only
                self.refresh_data()
            elif ch == ord("/"):
                self.prompt_mode = "filter"
                self.prompt_buf = self.filter_text
            elif ch == ord("n"):
                self.prompt_mode = "new"
                self.prompt_buf = ""
            elif ch == ord("r") and self.selected_session():
                self.prompt_mode = "rename"
                self.prompt_buf = ""
            elif ch == ord("x") and self.selected_session():
                self.prompt_mode = "kill"
                self.prompt_buf = ""


def switch_to(name, window_id=""):
    if window_id:
        tmux("select-window", "-t", window_id)
    if not os.environ.get("TMUX"):
        os.execvp("tmux", ["tmux", "attach-session", "-t", f"={name}"])
    tmux("switch-client", "-t", f"={name}")


def dump_state():
    now = time.time()
    sessions = collect_sessions(GitSummaryCache(), now, self_pane_id=os.environ.get("TMUX_PANE", ""))
    plugins = [
        {
            "id": p.id,
            "title": p.title,
            "default_height": p.default_height,
            "run_in_background": p.run_in_background,
            "refresh_interval": p.refresh_interval,
        }
        for p in load_plugins()
    ]
    print(
        json.dumps(
            {
                "plugins": plugins,
                "sessions": [
                    {
                        "name": s["name"],
                        "needs_you": s["needs_you"],
                        "has_agent": s["has_agent"],
                        "windows": s["windows_count"],
                        "cmd": s["focus_win"]["cmd"],
                        "git": s["git"],
                        "path": short_path(s["path"]),
                    }
                    for s in sessions
                ],
            },
            indent=2,
        )
    )


def main():
    if "--dump" in sys.argv[1:]:
        dump_state()
        return
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    result = curses.wrapper(lambda stdscr: CommandCenter(stdscr).run())
    if result and result[0] == "jump":
        _, name, window_id = result
        switch_to(name, window_id)


if __name__ == "__main__":
    main()
