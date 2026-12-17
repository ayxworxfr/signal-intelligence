#!/bin/sh
# Apply pending migrations for DB-backed commands, then exec the CLI so PID 1
# remains tini and signals reach `sie` directly.
set -eu

if [ "$#" -eq 0 ]; then
  set -- worker --poll 30
fi

auto_migrate="${SIE_AUTO_MIGRATE:-1}"
for arg in "$@"; do
  case "$arg" in
    --dry-run|--help|-h|--version) auto_migrate=0 ;;
  esac
done

case "${1:-}" in
  worker|source|collect|import|process|build|analyze|bundle|opportunity|report|backup|health)
    if [ "$auto_migrate" = "1" ]; then
      result="$(sie db migrate)"
      if [ "$result" != "applied: none" ]; then
        printf '%s\n' "$result" >&2
      fi
    fi
    ;;
esac

exec sie "$@"
