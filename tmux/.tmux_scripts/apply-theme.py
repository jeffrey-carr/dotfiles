#!/usr/bin/env python3
"""Pull the currently-active shades theme and push it into the running tmux server.

Mirrors the synchronous "get:" pull nvim/.config/nvim/lua/plugins/themes.lua does over
the same socket, so a brand-new tmux server doesn't have to wait for the next
`shades set <theme>` broadcast to get its pill styling.
"""

import re
import subprocess
import sys

# Importing shades_theme would otherwise write a __pycache__/ next to it, which stow
# would then link into ~/.tmux_scripts.
sys.dont_write_bytecode = True
from shades_theme import SOCKET_PATH, parse_theme_colors, query_current_theme, read_shades_lines


def parse_tmux_client_block(lines):
    templates = {}
    in_tmux = False
    for line in lines:
        if re.match(r"^  tmux:\s*$", line):
            in_tmux = True
            continue
        if not in_tmux:
            continue
        m = re.match(r'^    ([\w-]+):\s*"(.*)"\s*$', line)
        if m:
            templates[m.group(1)] = m.group(2)
            continue
        if re.match(r"^  \S", line) or re.match(r"^\S", line):
            break
    return templates


def substitute(template, colors):
    for name, value in colors.items():
        template = template.replace("{" + name + "}", value)
    return template


def main():
    theme_full = query_current_theme(SOCKET_PATH)
    if not theme_full or ";" not in theme_full:
        return
    theme_name, variant_name = theme_full.split(";", 1)

    lines = read_shades_lines()
    if lines is None:
        return

    templates = parse_tmux_client_block(lines)
    colors = parse_theme_colors(lines, theme_name, variant_name)
    if not templates or not colors:
        return

    status_bg = substitute(templates.get("status-bg", "default"), colors)
    status_fg = substitute(templates.get("status-fg", "white"), colors)

    options = {
        "status-style": f"bg={status_bg},fg={status_fg}",
    }
    for opt in ("window-status-format", "window-status-current-format", "status-left", "status-right", "pane-border-format"):
        if opt in templates:
            options[opt] = substitute(templates[opt], colors)

    for name, value in options.items():
        subprocess.run(["tmux", "set-option", "-g", name, value], check=False)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
