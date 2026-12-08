#!/usr/bin/env bash
# Greps the repo's files, tracked and untracked but not ignored, for names that
# must stay out of it. The patterns are extended regexes, one per line, matched
# without case: from `-f <file>`, or else from $LEAK_PATTERNS.
#
# Prints `file:line` for each hit, never the line or the match. A line with the
# marker `leakcheck: ok` is skipped only in the files .github/leakcheck-allow
# lists, one path per line. LICENSE is skipped: it names the copyright holder.
# Exits 0 when clean, 1 on a hit, 2 with no patterns.
set +x
set -uo pipefail

patterns=$(mktemp)
trap 'rm -f "$patterns"' EXIT
if [ "${1:-}" = "-f" ]; then
    if [ ! -r "${2:-}" ]; then
        echo "leakcheck: can't read the pattern file" >&2
        exit 2
    fi
    grep -v '^[[:space:]]*$' "$2" >"$patterns"
else
    printf '%s\n' "${LEAK_PATTERNS:-}" | grep -v '^[[:space:]]*$' >"$patterns"
fi
if [ ! -s "$patterns" ]; then
    echo "leakcheck: no patterns" >&2
    exit 2
fi

cd "$(git rev-parse --show-toplevel)" || exit 2
allow=.github/leakcheck-allow
[ -f "$allow" ] || allow=/dev/null

hits=$(
    git ls-files -z --cached --others --exclude-standard |
        xargs -0 grep -s -I -H -n -i -E -f "$patterns" -- |
        awk -F: -v allow="$allow" '
            BEGIN {
                while ((getline path < allow) > 0)
                    if (path != "" && path !~ /^#/) ok[path] = 1
            }
            {
                file = $1
                line = $2
                rest = substr($0, length(file) + length(line) + 3)
                if (file == "LICENSE") next
                if ((file in ok) && index(rest, "leakcheck: ok")) next
                print file ":" line
            }
        '
)

if [ -n "$hits" ]; then
    printf '%s\n' "$hits"
    echo "leakcheck: $(printf '%s\n' "$hits" | wc -l | tr -d ' ') hit(s)" >&2
    exit 1
fi
echo "leakcheck: ok" >&2
