# Keep Codex lifecycle hooks inside this terminal when launched with cdx.
_agent_codex() {
  if [[ -z ${REX_BLOCK:-} ]]; then
    command codex "$@"
    return
  fi
  local arg
  for arg in "$@"; do
    case "$arg" in
      --no-daemon|--remote|--remote=*) command codex "$@"; return ;;
      --) break ;;
    esac
  done
  command codex --no-daemon "$@"
}

[[ -n ${REX_BLOCK:-} ]] || return 0
autoload -Uz add-zsh-hook

_rex_command_precmd() {
  printf '%s' "${_rex_last_shell_command:-}" | rex-tab-title shell
}

_rex_command_preexec() {
  local -a words
  words=(${(z)1})
  case ${words[1]:t} in
    codex|cdx)
      _rex_last_shell_command=${words[1]:t}
      local resume_id=
      if [[ ${words[2]:-} == resume ]]; then
        resume_id=${words[3]:-}
      fi
      rex-tab-title codex "$resume_id"
      ;;
    claude|pi|cc|cc-[0-9]*)
      _rex_last_shell_command=${words[1]:t}
      rex-tab-title agent
      ;;
    *)
      _rex_last_shell_command=$1
      printf '%s' "$_rex_last_shell_command" | rex-tab-title shell
      ;;
  esac
}

add-zsh-hook preexec _rex_command_preexec
add-zsh-hook precmd _rex_command_precmd
