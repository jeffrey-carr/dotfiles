#!/usr/bin/env bash
# Tmux Arcade Launcher & Overlay Manager
# Usage:
#   arcade.sh menu [cwd]   — Open fzf game picker (or pause & hide if already inside an arcade session)
#   arcade.sh toggle [cwd] — Toggle the last-played game (or open picker if none yet)

export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

ACTION="${1:-menu}"
CWD="${2:-$HOME}"
current_session=$(tmux display-message -p '#S' 2>/dev/null)

pause_and_freeze() {
  local sess="$1"
  local pane_pid
  pane_pid=$(tmux list-panes -t "$sess" -F '#{pane_pid}' 2>/dev/null | head -n 1)
  [[ -z "$pane_pid" ]] && return

  case "$sess" in
    arcade_tetris)
      if tmux capture-pane -p -t "$sess" 2>/dev/null | grep -q "Score" && \
         ! tmux capture-pane -p -t "$sess" 2>/dev/null | grep -qE "PAUSE|PRESS KEY|GAME OVER"; then
        tmux send-keys -t "$sess" p
        sleep 0.05
      fi
      ;;
  esac

  # Freeze the process tree with SIGSTOP so any real-time game loop pauses cleanly
  pkill -STOP -P "$pane_pid" 2>/dev/null || true
  kill -STOP "$pane_pid" 2>/dev/null || true
}

resume_process() {
  local sess="$1"
  local pane_pid
  pane_pid=$(tmux list-panes -t "$sess" -F '#{pane_pid}' 2>/dev/null | head -n 1)
  [[ -z "$pane_pid" ]] && return

  kill -CONT "$pane_pid" 2>/dev/null || true
  pkill -CONT -P "$pane_pid" 2>/dev/null || true
}

GAMES=(
  "tetris|🧱 Vitetris      | Classic terminal block-stacking puzzle (auto-pauses)"
  "gittype|󰌌 GitType       | Code-typing speed challenge from your current repo"
  "nsnake|🐍 nSnake        | Classic terminal Snake with borders & speed levels"
  "moon-buggy|🚀 Moon Buggy    | Jump craters and shoot boulders across the moon"
  "ninvaders|👾 nInvaders     | Retro ASCII Space Invaders arcade cabinet"
  "myman|󰮯 MyMan         | Classic text-mode Pac-Man maze chase"
)

build_list() {
  for entry in "${GAMES[@]}"; do
    IFS='|' read -r id title desc <<< "$entry"
    sess="arcade_${id}"
    if tmux has-session -t "=$sess" 2>/dev/null; then
      status="\033[1;32m[paused]\033[0m"
    else
      status="        "
    fi
    printf "%s\t\033[1;36m%s\033[0m %b \033[0;37m%s\033[0m\n" "$id" "$title" "$status" "$desc"
  done
}

if [[ "$ACTION" == "__list" ]]; then
  build_list
  exit 0
fi

# If invoked while inside an arcade popup session, auto-pause and close the popup!
if [[ "$current_session" == arcade_* ]]; then
  pause_and_freeze "$current_session"
  tmux detach-client
  exit 0
fi

launch_game() {
  local game="$1"
  local sess="arcade_${game}"
  local w="80%"
  local h="80%"
  local cmd=""

  case "$game" in
    tetris)
      w=64; h=26
      cmd="/opt/homebrew/bin/tetris -w 58"
      ;;
    gittype)
      w="85%"; h="85%"
      cmd="/opt/homebrew/bin/gittype"
      ;;
    nsnake)
      w=84; h=28
      cmd="/opt/homebrew/bin/nsnake"
      ;;
    moon-buggy)
      w=84; h=26
      cmd="/opt/homebrew/bin/moon-buggy"
      ;;
    ninvaders)
      w=84; h=28
      cmd="/opt/homebrew/bin/ninvaders"
      ;;
    myman)
      w=86; h=32
      cmd="/opt/homebrew/bin/myman -q"
      ;;
    *)
      exit 1
      ;;
  esac

  tmux set-option -g @last_arcade_game "$game"

  # Resume process before attaching if session already exists
  if tmux has-session -t "=$sess" 2>/dev/null; then
    resume_process "$sess"
  fi

  # Create or attach directly inside display-popup so initial PTY dimensions
  # match the popup window (and disable the top pane border line inside it).
  tmux display-popup -E -b rounded -w "$w" -h "$h" -d "$CWD" \
    "tmux new-session -A -s '$sess' -c '$CWD' '$cmd' \\; set-option -t '$sess' status off \\; set-window-option -t '$sess' pane-border-status off"

  # When the popup closes (whether via prefix+T, prefix+G, or Esc/detach),
  # ensure the background session is paused & frozen if still alive.
  if tmux has-session -t "=$sess" 2>/dev/null; then
    pause_and_freeze "$sess"
  fi
}

if [[ "$ACTION" == "toggle" ]]; then
  last_game=$(tmux show-option -gv @last_arcade_game 2>/dev/null)
  if [[ -z "$last_game" ]]; then
    last_game="tetris"
  fi
  launch_game "$last_game"
  exit 0
fi

preview_cmd='
  id={1}
  sess="arcade_${id}"
  if tmux has-session -t "=$sess" 2>/dev/null; then
    echo -e "\033[1;32m=== Active Session ($sess) — Ready to Resume ===\033[0m\n"
    tmux capture-pane -ep -t "$sess" 2>/dev/null
  else
    echo -e "\033[1;35m=== Controls & Info ===\033[0m\n"
    case "$id" in
      tetris)
        echo "  Move:       Arrow keys (or configure h/j/k/l in Options)"
        echo "  Rotate:     Up / X / Z"
        echo "  Soft/Hard:  Down / Space"
        echo "  Pause:      p (also auto-pauses when hiding popup)"
        echo "  Hide popup: Ctrl-a T (or Ctrl-a G)"
        ;;
      gittype)
        echo "  Type the highlighted source code from your current git repo!"
        echo "  Repo path:  '"$CWD"'"
        echo "  Menu/Nav:   Arrow keys / Enter / Esc"
        echo "  Hide popup: Ctrl-a T (or Ctrl-a G)"
        ;;
      nsnake)
        echo "  Move:       Arrow keys / h j k l"
        echo "  Pause:      p (also auto-freezes when hiding popup)"
        echo "  Quit:       q"
        echo "  Hide popup: Ctrl-a T (or Ctrl-a G)"
        ;;
      moon-buggy)
        echo "  Jump:       Space or j"
        echo "  Fire laser: a or l"
        echo "  Quit:       q"
        echo "  Hide popup: Ctrl-a T (or Ctrl-a G) — auto-freezes mid-jump!"
        ;;
      ninvaders)
        echo "  Move:       Left / Right arrow keys"
        echo "  Fire:       Space"
        echo "  Pause:      p (also auto-freezes when hiding popup)"
        echo "  Quit:       q"
        echo "  Hide popup: Ctrl-a T (or Ctrl-a G)"
        ;;
      myman)
        echo "  Move:       Arrow keys or h / j / k / l"
        echo "  Pause:      p or Esc"
        echo "  Quit:       q"
        echo "  Hide popup: Ctrl-a T (or Ctrl-a G)"
        ;;
    esac
  fi
'

selected=$(
  build_list | fzf \
    --ansi \
    --reverse \
    --delimiter=$'\t' \
    --with-nth=2 \
    --header="🕹️  Tmux Arcade (Enter: Play/Resume | Ctrl-x: Kill saved game | Esc: Close)" \
    --prompt="🎮 Game > " \
    --preview="$preview_cmd" \
    --preview-window="right:52%:wrap" \
    --bind="ctrl-x:execute-silent(tmux kill-session -t '=arcade_{1}' 2>/dev/null)+reload($0 __list)"
)

[[ -z "$selected" ]] && exit 0
game_id="${selected%%$'\t'*}"
launch_game "$game_id"
