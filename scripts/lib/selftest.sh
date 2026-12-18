#!/bin/bash
# Shared result counters for the shell self-tests: ok MSG / bad MSG, ST_PASS and ST_FAIL.
#
# Dev/CI only. ST_STYLE=tap (default) prints "  ok   - MSG" / "  FAIL - MSG"; ST_STYLE=colour prints
# a coloured "  PASS  MSG" / "  FAIL  MSG"; ST_STYLE=plain prints the same uncoloured, and bad adds
# its optional second argument (a detail) on an indented line. The caller prints its own summary from ST_PASS/ST_FAIL.

[[ -n "${_OT_SELFTEST_SH_LOADED:-}" ]] && return 0
_OT_SELFTEST_SH_LOADED=1

ST_PASS=0
ST_FAIL=0

# ok MESSAGE: record a passing check.
ok() {
    if [[ "${ST_STYLE:-tap}" == plain ]]; then
        printf '  PASS  %s\n' "$1"
    elif [[ "${ST_STYLE:-tap}" == colour ]]; then
        echo -e "  \033[0;32mPASS\033[0m  $*"
    else
        echo "  ok   - $1"
    fi
    ST_PASS=$((ST_PASS + 1))
}

# bad MESSAGE: record a failing check.
bad() {
    if [[ "${ST_STYLE:-tap}" == plain ]]; then
        printf '  FAIL  %s\n        %s\n' "$1" "${2:-}"
    elif [[ "${ST_STYLE:-tap}" == colour ]]; then
        echo -e "  \033[0;31mFAIL\033[0m  $*"
    else
        echo "  FAIL - $1"
    fi
    ST_FAIL=$((ST_FAIL + 1))
}
