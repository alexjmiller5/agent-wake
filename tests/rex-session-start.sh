#!/bin/sh
set -eu

repo=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
fixture=$(mktemp -d)
trap 'find "$fixture" -depth -delete' EXIT
mkdir "$fixture/empty"
cat > "$fixture/rex" <<'REX'
#!/bin/sh
printf '%s\n' "$@" > "$REX_TEST_ARGS"
if [ "${REX_TEST_FAIL:-}" = yes ]; then
  printf 'fake error\n' >&2
  exit 1
fi
cat
REX
chmod +x "$fixture/rex"
cat > "$fixture/rex-close" <<'PYTHON'
#!/bin/sh
cat >/dev/null
test "${REX_TEST_OWNER:-}" = yes || exit 1
printf '%s\n' '00000000-0000-4000-8000-000000000002'
PYTHON
cat > "$fixture/rex-tab-title" <<'TITLE'
#!/bin/sh
printf '%s\n' "$@" > "$REX_TEST_TITLE_ARGS"
printf '%s' "${REX_TEST_TITLE_STATUS:-}"
TITLE
chmod +x "$fixture/rex-close" "$fixture/rex-tab-title"
export REX_TEST_ARGS="$fixture/args"
export REX_TEST_TITLE_ARGS="$fixture/title-args"
hook="$repo/scripts/rex-session-start.sh"

unset REX_BLOCK
output=$(PATH="$fixture:/usr/bin:/bin" /bin/sh "$hook" claude)
test -z "$output"
test ! -e "$REX_TEST_ARGS"

export REX_BLOCK=block:fixture
output=$(printf 'context fixture\n' | PATH="$fixture:/usr/bin:/bin" /bin/sh "$hook" codex)
test "$output" = 'context fixture'
test ! -e "$REX_TEST_TITLE_ARGS"
printf '%s\n' --autostart=false __internal session-start --agent codex --feature-session-naming=false | diff -u - "$REX_TEST_ARGS"

export REX_BLOCK=block:00000000-0000-4000-8000-000000000001
output=$(printf 'context fixture\n' | REX_TEST_OWNER=yes REX_TEST_TITLE_STATUS=unnamed PATH="$fixture:/usr/bin:/bin" /bin/sh "$hook" codex)
printf '%s\n' --block "$REX_BLOCK" --report-unnamed codex 00000000-0000-4000-8000-000000000002 | diff -u - "$REX_TEST_TITLE_ARGS"
printf '%s' "$output" | grep -F 'rex-tab-title --block $REX_BLOCK task' >/dev/null
printf '%s' "$output" | grep -F 'Choose a title once' >/dev/null
output=$(printf 'context fixture\n' | REX_TEST_OWNER=yes REX_TEST_TITLE_STATUS=unnamed PATH="$fixture:/usr/bin:/bin" /bin/sh "$hook" claude)
printf '%s\n' --block "$REX_BLOCK" --report-unnamed agent --resume-id 00000000-0000-4000-8000-000000000002 | diff -u - "$REX_TEST_TITLE_ARGS"
printf '%s' "$output" | grep -F 'rex-tab-title --block $REX_BLOCK task' >/dev/null
for agent in codex claude; do
  output=$(printf 'context fixture\n' | REX_TEST_OWNER=yes PATH="$fixture:/usr/bin:/bin" /bin/sh "$hook" "$agent")
  test -z "$output"
done

output=$(REX_TEST_FAIL=yes PATH="$fixture:/usr/bin:/bin" /bin/sh "$hook" claude 2>&1 </dev/null)
test -z "$output"

output=$(PATH="$fixture/empty" /bin/sh "$hook" claude 2>&1 </dev/null)
test -z "$output"

printf 'Rex hook passes context inside Rex and stays quiet otherwise\n'
