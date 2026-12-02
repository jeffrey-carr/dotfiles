# ~/.zshrc

# -----------------------------------------------------------------------------
# ⚡ CORE UTILITIES & CACHING SYSTEM (For instant startup)
# -----------------------------------------------------------------------------
# Function to load a cached command or generate it if missing/outdated
cache_eval() {
  local cache_name="$1"
  local gen_cmd="$2"
  local binary="$3"
  local cache_dir="${XDG_CACHE_HOME:-$HOME/.cache}/zsh"
  local cache_file="${cache_dir}/${cache_name}.zsh"
  local binary_path
  binary_path=$(whence -p "$binary")

  if [[ ! -f "$cache_file" || ( -n "$binary_path" && "$binary_path" -nt "$cache_file" ) ]]; then
    mkdir -p "$cache_dir"
    eval "$gen_cmd" > "$cache_file" 2>/dev/null
  fi
  source "$cache_file"
}

# -----------------------------------------------------------------------------
# 🍺 1. HOMEBREW (Must be first to set up base PATH and $HOMEBREW_PREFIX)
# -----------------------------------------------------------------------------
if [[ -x "/opt/homebrew/bin/brew" ]]; then
  cache_eval "brew_env" "/opt/homebrew/bin/brew shellenv" "/opt/homebrew/bin/brew"
elif [[ -x "/usr/local/bin/brew" ]]; then
  cache_eval "brew_env" "/usr/local/bin/brew shellenv" "/usr/local/bin/brew"
fi

# -----------------------------------------------------------------------------
# 🛣️ 2. EXPORTS & PATH
# -----------------------------------------------------------------------------
export GOPATH=~/go
export CUSTOMGOPATH=~/go/bin
# Hardcoded Node path for instant startup
export NODEPATH=$HOME/.nvm/versions/node/v20.19.6/bin
export LOCALINSTALLS=$HOME/.local/bin
export CARGO=$HOME/.cargo/bin
export THEME_SWITCHER=$HOME/.config/theme

# BREWPATH is removed because Homebrew shellenv already handles it automatically
export PATH=$NODEPATH:$GOPATH:$CUSTOMGOPATH:$LOCALINSTALLS:$CARGO:$THEME_SWITCHER:$PATH

export EDITOR="nvim"
export VISUAL="nvim"
KEYTIMEOUT=1  # 10ms — eliminates Esc lag without breaking arrow/function key sequences
bindkey -v  # vi mode: Esc = normal, i/a/A/I = insert, hjkl = move (normal), 0/$ = line start/end
            # In normal mode: w/b = word forward/back, d$/D = delete to end, cc = change line
            # History: Up/Down arrow works in both modes; Ctrl+R for fuzzy history search

# Cursor shape: beam in insert mode, block in normal mode
function zle-keymap-select {
  case $KEYMAP in
    vicmd)      echo -ne '\e[2 q' ;;  # steady block
    viins|main) echo -ne '\e[6 q' ;;  # steady bar
  esac
}
zle -N zle-keymap-select

function zle-line-init { echo -ne '\e[6 q' }  # start each prompt in insert mode (bar cursor)
zle -N zle-line-init

bindkey '^?' backward-delete-char  # fix backspace in vi mode

function vi-yank-to-clipboard {
    CUTBUFFER=$BUFFER
    if command -v pbcopy >/dev/null 2>&1; then
        echo -n "$BUFFER" | pbcopy
    elif command -v xclip >/dev/null 2>&1; then
        echo -n "$BUFFER" | xclip -selection clipboard
    fi
}
zle -N vi-yank-to-clipboard
bindkey -M viopp 'y' vi-yank-to-clipboard
export PAGER="less"
export LG_CONFIG_FILE="$HOME/.config/lazygit/config.yml"
export LANG="en_US.UTF-8"

# -----------------------------------------------------------------------------
# 🚀 3. LAZY LOAD NVM (Only loads the script when you actually type 'nvm')
# -----------------------------------------------------------------------------
nvm() {
  unset -f nvm
  export NVM_DIR="$HOME/.nvm"
  [ -s "$NVM_DIR/nvm.sh" ] && \. "$NVM_DIR/nvm.sh"
  [ -s "$NVM_DIR/bash_completion" ] && \. "$NVM_DIR/bash_completion"
  nvm "$@"
}

# -----------------------------------------------------------------------------
# 🛠️ 4. PLUGINS & TOOLS
# -----------------------------------------------------------------------------
[[ -r "$HOME/.config/zsh/aliases" ]] && source "$HOME/.config/zsh/aliases"

# Machine-specific additions: any *.zsh file in conf.d/ (none ship with this repo).
for conf_file in "$HOME"/.config/zsh/conf.d/*.zsh(N); do
  source "$conf_file"
done
unset conf_file

# Fast directory switching & fuzzy finding
cache_eval "zoxide_init" "zoxide init zsh" "zoxide"
cache_eval "fzf_init" "fzf --zsh" "fzf"

# Starship Prompt
cache_eval "starship_init" "starship init zsh" "starship"

# Zsh Auto-suggestions (Sourced before syntax highlighting)
if [[ -f "$HOMEBREW_PREFIX/share/zsh-autosuggestions/zsh-autosuggestions.zsh" ]]; then
  source "$HOMEBREW_PREFIX/share/zsh-autosuggestions/zsh-autosuggestions.zsh"
  bindkey '^@' autosuggest-accept
fi

# -----------------------------------------------------------------------------
# 📜 5. HISTORY & ALIASES
# -----------------------------------------------------------------------------
HISTFILE=~/.zsh_history
HISTSIZE=100000
SAVEHIST=100000
# SHARE_HISTORY writes each command to HISTFILE when it runs and reads in the other
# panes' commands, so Ctrl-R finds a command from any pane. EXTENDED_HISTORY keeps
# the time of each command.
setopt SHARE_HISTORY EXTENDED_HISTORY HIST_IGNORE_ALL_DUPS HIST_REDUCE_BLANKS
setopt histignorespace

# Up/Down (and k/j in vi normal mode) walk only this shell's own commands, so the
# shared history from other panes doesn't get in the way. Ctrl-R still searches all.
_local_history_up() {
  zle set-local-history -n 1
  zle up-line-or-history
  zle set-local-history -n 0
}
_local_history_down() {
  zle set-local-history -n 1
  zle down-line-or-history
  zle set-local-history -n 0
}
zle -N _local_history_up
zle -N _local_history_down
for _keymap in viins vicmd; do
  bindkey -M $_keymap '^[[A' _local_history_up
  bindkey -M $_keymap '^[OA' _local_history_up
  bindkey -M $_keymap '^[[B' _local_history_down
  bindkey -M $_keymap '^[OB' _local_history_down
done
unset _keymap
bindkey -M vicmd 'k' _local_history_up
bindkey -M vicmd 'j' _local_history_down

alias v="nvim"
alias vi="nvim"
alias vim="nvim"
alias c="clear"
alias ls="ls -G"
alias ll="ls -lG"
alias la="ls -laG"

# tmux keeps the working directory it was started in, and once that directory is
# deleted (e.g. a removed worktree) tmux 3.7b starts every new pane in the deleted
# directory instead of the one requested, which leaves zsh with PWD="." and hangs
# zsh-syntax-highlighting. Start the server from $HOME so it can't be deleted.
tmux() {
  if (( $# == 0 )) && ! command tmux list-sessions &>/dev/null; then
    local dir=$PWD
    (cd ~ && command tmux new-session -c "$dir")
  else
    command tmux "$@"
  fi
}

# The prefix + s session switcher as a command, mainly for a terminal that is not in
# tmux yet: Enter attaches to the picked session (or creates it). Inside tmux it
# switches the client, the same as prefix + s.
ts() {
  ~/.tmux_scripts/session-switcher.py "$@"
}

# The prefix + Space Command Center as a command, for launching outside tmux too.
tcc() {
  ~/.tmux_scripts/command-center.py "$@"
}

# Stats on the commands logged below (the same as prefix + W). `wrapped --days 30`,
# `wrapped --all`.
wrapped() {
  ~/.tmux_scripts/terminal-wrapped.py "$@"
}

# Command hooks. Every command that doesn't start with a space (the same rule as
# histignorespace) is:
# - logged to $_cmd_log as start, duration, exit status, folder and command, for
#   Terminal Wrapped.
# - stored in tmux pane options (@last_cmd, @last_cmd_start, @last_exit,
#   @last_cmd_end) when the shell runs in tmux, so the session switcher (prefix + s)
#   can show what a session last ran. @last_exit stays empty while it runs.
zmodload zsh/datetime  # $EPOCHSECONDS
autoload -Uz add-zsh-hook
typeset -g _cmd_log=${XDG_STATE_HOME:-$HOME/.local/state}/zsh/commands.tsv
[[ -d ${_cmd_log:h} ]] || mkdir -p -m 700 ${_cmd_log:h}

_cmd_hook_preexec() {
  _cmd_line=
  [[ "$1" == ' '* ]] && return
  local cmd=${1//$'\n'/ ⏎ }
  _cmd_line=${cmd//$'\t'/ }
  _cmd_start=$EPOCHSECONDS
  _cmd_pwd=$PWD
  [[ -n "$TMUX_PANE" ]] || return 0
  command tmux set-option -pq -t "$TMUX_PANE" @last_cmd "${_cmd_line[1,200]}" \; \
    set-option -pq -t "$TMUX_PANE" @last_cmd_start "$_cmd_start" \; \
    set-option -pqu -t "$TMUX_PANE" @last_exit \; \
    set-option -pqu -t "$TMUX_PANE" @last_cmd_end
}

_cmd_hook_precmd() {
  local exit_status=$?
  [[ -n "$_cmd_line" ]] || return 0
  print -r -- "$_cmd_start"$'\t'"$(( EPOCHSECONDS - _cmd_start ))"$'\t'"$exit_status"$'\t'"$_cmd_pwd"$'\t'"${_cmd_line[1,500]}" >> "$_cmd_log"
  _cmd_line=
  [[ -n "$TMUX_PANE" ]] || return 0
  command tmux set-option -pq -t "$TMUX_PANE" @last_exit "$exit_status" \; \
    set-option -pq -t "$TMUX_PANE" @last_cmd_end "$EPOCHSECONDS"
}

add-zsh-hook preexec _cmd_hook_preexec
# Run first, so $? is still the exit status of the command (starship's hook is
# already in the list at this point).
precmd_functions=(_cmd_hook_precmd ${precmd_functions:#_cmd_hook_precmd})

# -----------------------------------------------------------------------------
# 🎈 6. COMPLETION SYSTEM (Optimized for speed)
# -----------------------------------------------------------------------------
[[ -d ~/.config/zsh ]] || mkdir -p ~/.config/zsh
autoload -Uz compinit

# Check compdump once a day to save massive startup time
# We use extended glob to find if the file is older than 24 hours.
setopt EXTENDED_GLOB
local -a compdump_files
compdump_files=( ~/.config/zsh/.zcompdump(#qN.mh+24) )

if [[ ! -f ~/.config/zsh/.zcompdump ]] || (( ${#compdump_files} )); then
  compinit -i -d ~/.config/zsh/.zcompdump
else
  compinit -C -d ~/.config/zsh/.zcompdump
fi

zstyle ':completion:*' matcher-list 'm:{a-z}={A-Z}' 'r:|[._-]=* r:|=*' 'l:|=* r:|=*'
zstyle ':completion:*:default' list-colors ''

setopt NO_CASE_GLOB
setopt NO_CASE_MATCH
setopt AUTO_CD
setopt AUTO_LIST
setopt AUTO_MENU
unsetopt MENU_COMPLETE
setopt GLOB_DOTS
setopt EXTENDED_GLOB

# -----------------------------------------------------------------------------
# 🔐 7. SECRETS
# -----------------------------------------------------------------------------
if [ -d ~/.config/zsh/secrets ]; then
  for secret_file in ~/.config/zsh/secrets/*(N.); do
    if [[ "$(basename "$secret_file")" != .* ]]; then
      source "$secret_file"
    fi
  done
fi

# -----------------------------------------------------------------------------
# 🎨 8. SYNTAX HIGHLIGHTING (MUST BE AT THE VERY END)
# -----------------------------------------------------------------------------
if [[ -f "$HOMEBREW_PREFIX/share/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh" ]]; then
  source "$HOMEBREW_PREFIX/share/zsh-syntax-highlighting/zsh-syntax-highlighting.zsh"
fi

# bun completions
[ -s "/Users/jeff/.bun/_bun" ] && source "/Users/jeff/.bun/_bun"

# bun
export BUN_INSTALL="$HOME/.bun"
export PATH="$BUN_INSTALL/bin:$PATH"


# Antigravity CLI
export PATH="/Users/jeff/.local/bin:$PATH"
