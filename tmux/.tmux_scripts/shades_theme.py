"""Helpers for reading the active shades theme without the shades daemon's own clients.

Shared by apply-theme.py and lazygit-themed.py. shades.yaml is parsed by hand so these
scripts run on the stock python3 with no PyYAML dependency.
"""

import os
import re
import socket

SOCKET_PATH = "/tmp/theme-change.sock"
SHADES_YAML = os.path.expanduser("~/.config/shades/shades.yaml")


def query_current_theme(sock_path=SOCKET_PATH, timeout=1.0):
    """Return the active "theme;variant" from the shades socket, or None."""
    if not os.path.exists(sock_path):
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(sock_path)
            s.sendall(b"get:\n")
            data = s.recv(4096)
    except OSError:
        return None
    text = data.decode(errors="ignore").strip()
    m = re.match(r"^set:(.+)$", text)
    return m.group(1) if m else None


def read_shades_lines(path=SHADES_YAML):
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return f.readlines()


def parse_theme_variant(lines, theme_name, variant_name):
    """Return (colors, is_light) for one variant. colors is {} if the variant isn't found."""
    colors = {}
    is_light = False
    state = "seek-themes"
    for line in lines:
        if state == "seek-themes":
            if line.rstrip("\n") == "themes:":
                state = "seek-theme"
            continue
        if state == "seek-theme":
            if re.match(rf"^  {re.escape(theme_name)}:\s*$", line):
                state = "seek-variants"
            continue
        if state == "seek-variants":
            if re.match(r"^    variants:\s*$", line):
                state = "seek-variant"
            elif re.match(r"^  \S", line) and not re.match(r"^    ", line):
                state = "seek-theme"
            continue
        if state == "seek-variant":
            if re.match(rf"^      {re.escape(variant_name)}:\s*$", line):
                state = "seek-colors"
            elif re.match(r"^    \S", line) and not re.match(r"^      ", line):
                break
            continue
        if state == "seek-colors":
            m = re.match(r"^        light:\s*(\w+)\s*$", line)
            if m:
                is_light = m.group(1).lower() == "true"
            elif re.match(r"^        colors:\s*$", line):
                state = "capture"
            elif re.match(r"^      \S", line) and not re.match(r"^        ", line):
                break
            continue
        if state == "capture":
            m = re.match(r'^          (\w+):\s*"(.*)"\s*$', line)
            if m:
                colors[m.group(1)] = m.group(2)
            elif not re.match(r"^          ", line):
                break
    return colors, is_light


def parse_theme_colors(lines, theme_name, variant_name):
    return parse_theme_variant(lines, theme_name, variant_name)[0]
