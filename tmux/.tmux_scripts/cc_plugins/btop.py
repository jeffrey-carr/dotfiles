"""Persistent btop system monitor plugin for Command Center."""

import os
import subprocess

from cc_plugins.base import Plugin, capture_pane_lines, draw_segments, parse_ansi_segments, tmux


class BtopPlugin(Plugin):
    id = "btop"
    title = " btop"
    order = 30
    default_height = 2
    run_in_background = True  # keeps rolling CPU/mem history alive!
    refresh_interval = 1.0

    SESSION = "command-center-btop"

    def __init__(self):
        super().__init__()
        self._lines = []

    def update(self, ctx, now, width, height):
        tw = max(60, width)
        th = max(20, height)
        conf_path = f"/tmp/cc-btop-{os.getuid()}.conf"
        if not os.path.exists(conf_path):
            with open(conf_path, "w") as f:
                f.write('shown_boxes = "cpu mem"\ncpu_single_graph = True\nupdate_ms = 1000\n')
        chk = subprocess.run(["tmux", "has-session", "-t", f"={self.SESSION}"], capture_output=True)
        if chk.returncode != 0:
            btop_bin = "/opt/homebrew/bin/btop" if os.path.exists("/opt/homebrew/bin/btop") else "btop"
            tmux(
                "new-session",
                "-d",
                "-s",
                self.SESSION,
                "-x",
                str(tw),
                "-y",
                str(th),
                f"exec {btop_bin} -c {conf_path}",
            )
            tmux("set-option", "-t", self.SESSION, "status", "off")
        else:
            tmux("resize-window", "-t", self.SESSION, "-x", str(tw), "-y", str(th))
        self._lines = capture_pane_lines(self.SESSION, max_lines=height)

    def render(self, win, by, bx, bh, bw, cm, ctx, hit_rects):
        if not self._lines:
            self.update(ctx, 0.0, bw, bh)
        for li, raw in enumerate(self._lines[:bh]):
            draw_segments(win, by + li, bx, bw, list(parse_ansi_segments(raw)), cm)
