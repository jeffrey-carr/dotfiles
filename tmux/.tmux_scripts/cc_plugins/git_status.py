"""Git status, diffstat, diff preview, and commit graph plugin."""

import curses
import os
import subprocess

from cc_plugins.base import Plugin, clip, short_path, safe_addstr


class GitStatusPlugin(Plugin):
    id = "git"
    title = "󰊢 Git Status"
    order = 20
    default_height = 2
    run_in_background = False
    refresh_interval = 4.0

    def __init__(self):
        super().__init__()
        self._cache = {}  # path -> (ts, detail)

    def _fetch_detail(self, path):
        if not path or not os.path.isdir(path):
            return None
        try:
            st = subprocess.run(
                ["git", "-C", path, "status", "--porcelain=v1", "--branch"],
                capture_output=True,
                text=True,
                timeout=0.6,
            )
            numstat = subprocess.run(
                ["git", "-C", path, "diff", "--numstat", "HEAD"],
                capture_output=True,
                text=True,
                timeout=0.6,
            )
            diff_preview = subprocess.run(
                ["git", "-C", path, "diff", "--no-color", "-U1", "HEAD"],
                capture_output=True,
                text=True,
                timeout=0.6,
            )
            log = subprocess.run(
                ["git", "-C", path, "log", "-n", "6", "--graph", "--oneline", "--no-color"],
                capture_output=True,
                text=True,
                timeout=0.6,
            )
            stash = subprocess.run(
                ["git", "-C", path, "stash", "list"],
                capture_output=True,
                text=True,
                timeout=0.4,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if st.returncode != 0:
            return None

        lines = st.stdout.splitlines()
        branch_line = lines[0][3:] if lines and lines[0].startswith("## ") else "?"
        changes = [l for l in lines[1:] if l.strip()]

        stats = {}
        if numstat.returncode == 0:
            for nl in numstat.stdout.splitlines():
                parts = nl.split("\t", 2)
                if len(parts) == 3:
                    stats[parts[2]] = (parts[0], parts[1])

        diff_lines = []
        if diff_preview.returncode == 0:
            for dl in diff_preview.stdout.splitlines():
                if dl.startswith(("diff --git ", "index ", "--- ", "+++ ")):
                    if dl.startswith("diff --git "):
                        fname = dl.split(" b/")[-1]
                        diff_lines.append(("hdr", f"── {fname} ──"))
                elif dl.startswith("@@"):
                    diff_lines.append(("hunk", dl))
                elif dl.startswith("+"):
                    diff_lines.append(("add", dl))
                elif dl.startswith("-"):
                    diff_lines.append(("del", dl))
                else:
                    diff_lines.append(("ctx", dl))

        commits = log.stdout.splitlines() if log.returncode == 0 else []
        stashes = len(stash.stdout.splitlines()) if stash.returncode == 0 else 0
        return {
            "repo": os.path.basename(path.rstrip("/")) or path,
            "branch": branch_line,
            "changes": changes,
            "stats": stats,
            "diff": diff_lines,
            "commits": commits,
            "stashes": stashes,
        }

    def update(self, ctx, now, width, height):
        s = ctx.selected_session
        if not s:
            return
        path = s["path"]
        entry = self._cache.get(path)
        if not entry or (now - entry[0]) >= self.refresh_interval:
            self._cache[path] = (now, self._fetch_detail(path))

    def render(self, win, by, bx, bh, bw, cm, ctx, hit_rects):
        s = ctx.selected_session
        if not s:
            safe_addstr(win, by, bx, "No session selected.", cm.pair(8, -1))
            return
        path = s["path"]
        entry = self._cache.get(path)
        if not entry:
            entry = (0.0, self._fetch_detail(path))
            self._cache[path] = entry
        detail = entry[1]
        if not detail:
            safe_addstr(win, by, bx, f"{s['name']}: not a git repo", cm.pair(8, -1))
            safe_addstr(win, by + 1, bx, clip(short_path(path), bw), cm.pair(8, -1))
            return

        row = 0
        stash_str = f" · 󰆓 {detail['stashes']}" if detail["stashes"] else ""
        safe_addstr(
            win,
            by + row,
            bx,
            clip(f"{detail['repo']} ·  {detail['branch']}{stash_str}", bw),
            cm.pair(curses.COLOR_MAGENTA, -1) | curses.A_BOLD,
        )
        row += 1

        compact = bh < 20
        changes = detail["changes"]
        stats = detail["stats"]
        if not changes:
            safe_addstr(win, by + row, bx, "✓ working tree clean", cm.pair(curses.COLOR_GREEN, -1))
            row += 1
        else:
            safe_addstr(
                win,
                by + row,
                bx,
                f"Changed ({len(changes)}):",
                cm.pair(curses.COLOR_YELLOW, -1) | curses.A_BOLD,
            )
            row += 1
            reserve_commits = 4 if compact else 0
            max_files = max(2, min(len(changes), (bh - row - reserve_commits) if compact else (bh // 3)))
            for ch in changes[:max_files]:
                if row >= bh:
                    break
                code = ch[:2]
                fname = ch[3:]
                st_tup = stats.get(fname)
                stat_txt = f" +{st_tup[0]} -{st_tup[1]}" if st_tup else ""
                color = (
                    curses.COLOR_RED
                    if "D" in code
                    else (curses.COLOR_GREEN if "A" in code or "?" in code else curses.COLOR_YELLOW)
                )
                line_txt = f"{code} {clip(fname, max(8, bw - len(stat_txt) - 4))}"
                safe_addstr(win, by + row, bx, line_txt, cm.pair(color, -1))
                if stat_txt:
                    safe_addstr(win, by + row, bx + bw - len(stat_txt), stat_txt, cm.pair(8, -1))
                row += 1

        if not compact and detail["diff"] and row + 3 < bh:
            row += 1
            safe_addstr(win, by + row, bx, "Diff preview:", cm.pair(curses.COLOR_CYAN, -1) | curses.A_BOLD)
            row += 1
            diff_budget = max(2, bh - row - min(len(detail["commits"]) + 2, 8))
            for kind, dline in detail["diff"][:diff_budget]:
                if row >= bh:
                    break
                attr = (
                    cm.pair(curses.COLOR_GREEN, -1)
                    if kind == "add"
                    else (
                        cm.pair(curses.COLOR_RED, -1)
                        if kind == "del"
                        else (
                            cm.pair(curses.COLOR_CYAN, -1)
                            if kind == "hunk"
                            else (curses.A_BOLD | cm.pair(curses.COLOR_YELLOW, -1) if kind == "hdr" else cm.pair(8, -1))
                        )
                    )
                )
                safe_addstr(win, by + row, bx, clip(dline, bw), attr)
                row += 1

        if row + 1 < bh and detail["commits"]:
            row += 1
            safe_addstr(win, by + row, bx, "Commit graph:", cm.pair(curses.COLOR_CYAN, -1) | curses.A_BOLD)
            row += 1
            max_commits = 3 if compact else len(detail["commits"])
            for cm_line in detail["commits"][:max_commits]:
                if row >= bh:
                    break
                safe_addstr(win, by + row, bx, clip(cm_line, bw), cm.pair(8, -1))
                row += 1
