#!/bin/sh
set -eu
repo=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
fixture=$(mktemp -d)
trap 'find "$fixture" -depth -delete' EXIT
cat > "$fixture/rex-tab-title" <<'TITLE'
#!/bin/sh
printf '%s\n' "$@" > "$REX_TEST_TITLE_ARGS"
printf '%s' "${REX_TEST_TITLE_STATUS:-}"
TITLE
chmod +x "$fixture/rex-tab-title"
export REX_TEST_TITLE_ARGS="$fixture/title-args" PATH="$fixture:$PATH"
hook="$repo/scripts/rex-title-stop.sh"
id=00000000-0000-4000-8000-000000000002
payload="{\"session_id\":\"$id\",\"stop_hook_active\":false}"

unset REX_BLOCK
test -z "$(printf '%s' "$payload" | /bin/sh "$hook")"

export REX_BLOCK=block:00000000-0000-4000-8000-000000000001
test -z "$(printf '%s' "$payload" | /bin/sh "$hook")"
printf '%s\n' --block "$REX_BLOCK" --report-unnamed agent --resume-id "$id" | diff -u - "$REX_TEST_TITLE_ARGS"

output=$(printf '%s' "$payload" | REX_TEST_TITLE_STATUS=unnamed /bin/sh "$hook")
printf '%s' "$output" | grep -F '"decision": "block"' >/dev/null
printf '%s' "$output" | grep -F "rex-tab-title --block $REX_BLOCK task" >/dev/null

test -z "$(printf '{"session_id":"%s","stop_hook_active":true}' "$id" | REX_TEST_TITLE_STATUS=unnamed /bin/sh "$hook")"

# On a prompt, an unnamed tab gets a plain-text reminder; a named tab gets nothing.
output=$(printf '%s' "$payload" | REX_TEST_TITLE_STATUS=unnamed /bin/sh "$hook" prompt)
printf '%s' "$output" | grep -F "Before anything else" >/dev/null
printf '%s' "$output" | grep -F "rex-tab-title --block $REX_BLOCK task" >/dev/null
if printf '%s' "$output" | grep -F decision >/dev/null; then exit 1; fi
test -z "$(printf '%s' "$payload" | /bin/sh "$hook" prompt)"
echo ok
