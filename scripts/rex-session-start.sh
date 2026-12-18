#!/bin/sh

[ -n "${REX_BLOCK:-}" ] || exit 0
command -v rex >/dev/null 2>&1 || exit 0

payload=$(cat)
agent=$1
if session=$(printf '%s' "$payload" | rex-close \
  register --agent "$agent" 2>/dev/null); then
  case "$agent" in
    codex) set -- codex "$session" ;;
    claude) set -- agent --resume-id "$session" ;;
  esac
  if [ "$(rex-tab-title --block "$REX_BLOCK" --report-unnamed "$@" 2>/dev/null)" = unnamed ]; then
    printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"This is your verified Rex tab. Choose a title once, as soon as the conversation gives you enough context to describe its original task. Use rex-tab-title --block $REX_BLOCK task '\''Short Title'\'' --resume-id %s. Use two Title Case words of at most 24 characters. Keep the chosen title for the rest of the session, including resumes and follow-ups. Preserve manual names. A resume can move this conversation to another tab, so always pass the live $REX_BLOCK, never a block ID copied from earlier in the transcript."}}\n' "$session"
  fi
  [ "$agent" = codex ] && exit 0
  exec >/dev/null
fi
printf '%s' "$payload" | rex --autostart=false __internal session-start --agent "$agent" \
  --feature-session-naming=false 2>/dev/null || true
