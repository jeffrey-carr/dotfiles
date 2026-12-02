"""Spotify plugin for Command Center."""

import curses
import os
import struct
import subprocess
import threading
import time
import urllib.request

from cc_plugins.base import Plugin, _rgb_to_16, clip, rgb_to_xterm256, safe_addstr


def _parse_bmp_halfblocks(path):
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 54 or data[:2] != b"BM":
        return None
    offset = struct.unpack_from("<I", data, 10)[0]
    w, h = struct.unpack_from("<ii", data, 18)
    bpp = struct.unpack_from("<H", data, 28)[0]
    if bpp not in (24, 32) or w <= 0 or h == 0:
        return None
    top_down = h < 0
    h = abs(h)
    bpp_bytes = bpp // 8
    row_stride = ((w * bpp_bytes + 3) // 4) * 4
    pixels = []
    for y in range(h):
        src_y = y if top_down else (h - 1 - y)
        base = offset + src_y * row_stride
        row = []
        for x in range(w):
            px = base + x * bpp_bytes
            if px + 3 > len(data):
                row.append((0, 0, 0))
            else:
                b, g, r = data[px], data[px + 1], data[px + 2]
                row.append((r, g, b))
        pixels.append(row)
    return [list(zip(pixels[y], pixels[y + 1])) for y in range(0, h - 1, 2)]


class SpotifyPlugin(Plugin):
    id = "spotify"
    title = "♫ Spotify"
    order = 10
    default_height = 1
    run_in_background = False
    refresh_interval = 5.0

    QUERY = """
    if application "Spotify" is running then
      tell application "Spotify"
        if player state is playing then
          return "playing\\t" & (artist of current track) & "\\t" & (name of current track) & "\\t" & (album of current track) & "\\t" & (player position as string) & "\\t" & (duration of current track as string) & "\\t" & (artwork url of current track) & "\\t" & (shuffling as string) & "\\t" & (repeating as string)
        else if player state is paused then
          return "paused\\t" & (artist of current track) & "\\t" & (name of current track) & "\\t" & (album of current track) & "\\t" & (player position as string) & "\\t" & (duration of current track as string) & "\\t" & (artwork url of current track) & "\\t" & (shuffling as string) & "\\t" & (repeating as string)
        end if
      end tell
    end if
    """

    def __init__(self):
        super().__init__()
        self._data = None
        self._fetched_ts = 0.0
        self._art_url = ""
        self._art_grid = None
        self._art_fetching = False

    def update(self, ctx, now, width, height):
        self._fetched_ts = now
        try:
            out = subprocess.check_output(
                ["osascript", "-e", self.QUERY],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=0.8,
            ).strip()
        except Exception:
            self._data = None
            return
        if not out or "\t" not in out:
            self._data = None
            return
        parts = out.split("\t")
        if len(parts) < 9:
            self._data = None
            return
        try:
            pos = int(float(parts[4].strip()))
        except ValueError:
            pos = 0
        try:
            dur = max(1, int(float(parts[5].strip()) / 1000.0))
        except ValueError:
            dur = 1
        art_url = parts[6].strip()
        self._data = {
            "state": parts[0].strip(),
            "artist": parts[1].strip(),
            "track": parts[2].strip(),
            "album": parts[3].strip(),
            "pos": pos,
            "dur": dur,
            "shuffling": parts[7].strip().lower() == "true",
            "repeating": parts[8].strip().lower() == "true",
        }
        if art_url and art_url != self._art_url and not self._art_fetching:
            self._art_fetching = True
            threading.Thread(target=self._fetch_art, args=(art_url,), daemon=True).start()

    def _fetch_art(self, url):
        uid = os.getuid()
        jpg = f"/tmp/cc-art-{uid}.jpg"
        bmp = f"/tmp/cc-art-{uid}.bmp"
        try:
            urllib.request.urlretrieve(url, jpg)
            subprocess.run(
                ["/usr/bin/sips", "-z", "24", "28", "-s", "format", "bmp", jpg, "--out", bmp],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
                check=True,
            )
            grid = _parse_bmp_halfblocks(bmp)
            if grid:
                self._art_url = url
                self._art_grid = grid
        except Exception:
            pass
        finally:
            self._art_fetching = False

    def _run_action(self, cmd):
        allowed = (
            "playpause",
            "next track",
            "previous track",
            "set shuffling to not shuffling",
            "set repeating to not repeating",
        )
        if cmd not in allowed:
            return
        try:
            subprocess.run(
                ["osascript", "-e", f'tell application "Spotify" to {cmd}'],
                stderr=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                timeout=0.8,
            )
        except Exception:
            pass
        self.last_update = 0.0

    def handle_key(self, ch, ctx):
        if ch in (10, 13, curses.KEY_ENTER, ord("P")):
            self._run_action("playpause")
            return True
        if ch == ord("N"):
            self._run_action("next track")
            return True
        if ch == ord("B"):
            self._run_action("previous track")
            return True
        if ch == ord("S"):
            self._run_action("set shuffling to not shuffling")
            return True
        if ch == ord("R"):
            self._run_action("set repeating to not repeating")
            return True
        return False

    def handle_click(self, action, ctx):
        mapping = {
            "sp_prev": "previous track",
            "sp_play": "playpause",
            "sp_next": "next track",
            "sp_shuf": "set shuffling to not shuffling",
            "sp_rep": "set repeating to not repeating",
        }
        if action in mapping:
            self._run_action(mapping[action])
            return True
        return False

    def render(self, win, by, bx, bh, bw, cm, ctx, hit_rects):
        data = self._data
        if not data:
            safe_addstr(win, by + 1, bx, "Spotify not running / nothing playing.", cm.pair(8, -1))
            safe_addstr(win, by + 3, bx, "Controls: [⏮ B]  [⏯ P]  [⏭ N]", cm.pair(curses.COLOR_CYAN, -1))
            return

        is_play = data["state"] == "playing"
        compact = bh < 20
        row = 0

        # Show full album art in 2-cell mode; compact card in 1-cell mode
        grid = self._art_grid
        if not compact and grid and bh >= len(grid) + 8 and bw >= 28:
            art_w = len(grid[0])
            ax = bx + max(0, (bw - art_w) // 2)
            use_256 = curses.COLORS >= 256
            for gy, grow in enumerate(grid):
                for gx, ((r1, g1, b1), (r2, g2, b2)) in enumerate(grow):
                    fg = rgb_to_xterm256(r1, g1, b1) if use_256 else _rgb_to_16(r1, g1, b1)
                    bg = rgb_to_xterm256(r2, g2, b2) if use_256 else _rgb_to_16(r2, g2, b2)
                    safe_addstr(win, by + row + gy, ax + gx, "▀", cm.pair(fg, bg))
            row += len(grid) + 1

        st_txt = "♫ PLAYING" if is_play else "󰏤 PAUSED"
        st_attr = cm.pair(curses.COLOR_GREEN if is_play else curses.COLOR_YELLOW, -1) | curses.A_BOLD
        safe_addstr(win, by + row, bx, st_txt, st_attr)

        shuf_attr = cm.pair(curses.COLOR_GREEN, -1) | curses.A_BOLD if data["shuffling"] else cm.pair(8, -1)
        rep_attr = cm.pair(curses.COLOR_GREEN, -1) | curses.A_BOLD if data["repeating"] else cm.pair(8, -1)
        if bw > 24:
            safe_addstr(win, by + row, bx + bw - 5, "🔀", shuf_attr)
            safe_addstr(win, by + row, bx + bw - 2, "🔁", rep_attr)
        row += 1 if compact else 2

        if row < bh - 3:
            safe_addstr(win, by + row, bx, clip(data["track"], bw), curses.A_BOLD)
            row += 1
        if row < bh - 3:
            safe_addstr(win, by + row, bx, clip(data["artist"], bw), cm.pair(curses.COLOR_CYAN, -1))
            row += 1
        if row < bh - 3:
            safe_addstr(win, by + row, bx, clip(data["album"], bw), cm.pair(8, -1))
            row += 1 if compact else 2

        pos = data["pos"]
        if is_play:
            pos = min(data["dur"], pos + int(max(0.0, time.time() - self._fetched_ts)))
        dur = data["dur"]
        time_lbl = f" {pos // 60}:{pos % 60:02d}/{dur // 60}:{dur % 60:02d}"
        bar_w = max(6, bw - len(time_lbl))
        fill = int(bar_w * min(1.0, pos / dur))
        bar = "━" * fill + "─" * max(0, bar_w - fill)
        py = min(by + row + (1 if compact and by + row + 2 < by + bh - 1 else 0), by + bh - 2)
        safe_addstr(win, py, bx, bar, cm.pair(curses.COLOR_GREEN, -1))
        safe_addstr(win, py, bx + bar_w, time_lbl, cm.pair(8, -1))

        cy = by + bh - 1
        controls = [
            ("[⏮ Prev (B)]", "sp_prev", cm.pair(curses.COLOR_MAGENTA, -1) | curses.A_BOLD),
            ("[⏯ Play (P)]", "sp_play", cm.pair(curses.COLOR_MAGENTA, -1) | curses.A_BOLD),
            ("[⏭ Next (N)]", "sp_next", cm.pair(curses.COLOR_MAGENTA, -1) | curses.A_BOLD),
            ("[🔀 (S)]", "sp_shuf", shuf_attr),
            ("[🔁 (R)]", "sp_rep", rep_attr),
        ]
        cx = bx
        for label, act, attr in controls:
            if cx + len(label) <= bx + bw:
                safe_addstr(win, cy, cx, label, attr)
                hit_rects.append((cy, cx, cy + 1, cx + len(label), act, None))
                cx += len(label) + 1
