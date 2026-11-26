#!/usr/bin/env bash
set -euo pipefail

runtime="${DRIVE_CONTRACT_RUNTIME:-$HOME/.cache/drive-contract/6f698b74}"
case "${1:-}" in
  observe) script=observe-original.sh ;;
  verify) script=verify-served-surface.sh ;;
  *) printf '%s\n' 'Usage: browser.sh observe|verify [browser tool arguments]' >&2; exit 2 ;;
esac
shift
if [[ ! -x "$runtime/historical/$script" ]]; then
  printf '%s\n' "Archived browser runtime is missing at $runtime. Use the project's browser runner." >&2
  exit 2
fi
export PLAYWRIGHT_BROWSERS_PATH="$runtime/browsers"
exec "$runtime/historical/$script" "$@"
