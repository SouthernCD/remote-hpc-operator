#!/usr/bin/env bash
# Internal read-only waiter: run on the login host, not inside an allocation.
set -euo pipefail
[[ -n "${run_dir:-}" && -d "$run_dir" ]] || { echo 'run directory unavailable' >&2; exit 125; }
printf 'waiting_for=%s\n' "$run_dir"
# The supervisor publishes this atomically AFTER recording results and checking
# server keepalive. No tmux commands, allocation or cancellation are needed here.
while [[ ! -f "$run_dir/result.ready" ]]; do
  sleep 2
done
rc=$(cat "$run_dir/result.ready")
[[ "$rc" =~ ^[0-9]+$ && ${#rc} -le 3 ]] || { echo 'invalid task result' >&2; exit 125; }
((10#$rc <= 255)) || { echo 'invalid task exit code' >&2; exit 125; }
printf 'task_exit_code=%s\n' "$rc"
exit "$rc"
