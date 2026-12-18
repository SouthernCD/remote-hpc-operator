#!/usr/bin/env bash
# Internal payload supervisor; called only by submit_existing_tmux_task.sh.
set -euo pipefail
umask 077
run_dir=$1
socket=$2
server_pid=$3
expected_node=$4
work_dir=$5
cd "$run_dir"
exec >>supervisor.log 2>&1

# If external configuration changes, preserve the server before this pane exits.
# No destructive tmux command is available in this supervisor.
preserve_server() {
  local current
  current=$(tmux -N -S "$socket" display-message -p '#{pid}') || return 1
  [[ "$current" == "$server_pid" ]] || return 1
  tmux -N -S "$socket" set-option -s exit-empty off || return 1
  tmux -N -S "$socket" set-option -s exit-unattached off || return 1
  [[ "$(tmux -N -S "$socket" show-options -sv exit-empty)" == off ]] || return 1
  [[ "$(tmux -N -S "$socket" show-options -sv exit-unattached)" == off ]] || return 1
}
finish() {
  local rc=$?
  trap - EXIT
  printf '%s\n' "$rc" > "$run_dir/exit_code.txt"
  date -u +%Y-%m-%dT%H:%M:%SZ > "$run_dir/finished_at.txt"
  if [[ -f "$run_dir/started_at.txt" ]]; then
    if [[ "$rc" == 0 ]]; then printf 'completed\n' > "$run_dir/status.txt"; else printf 'failed\n' > "$run_dir/status.txt"; fi
  else
    printf 'not_started\n' > "$run_dir/status.txt"
  fi
  # Refuse to let our last pane disappear if keepalive cannot be confirmed.
  # Exceptional safety hold is visible in files and requires human diagnosis.
  until preserve_server; do
    printf 'server_identity_or_keepalive_check_failed\n' > "$run_dir/cleanup_error.txt"
    sleep 30
  done
  rm -f "$run_dir/cleanup_error.txt"
  # Publish completion only after logs/status and server protection are settled.
  printf '%s\n' "$rc" > "$run_dir/result.ready.tmp"
  mv "$run_dir/result.ready.tmp" "$run_dir/result.ready"
  exit "$rc"
}
trap finish EXIT
# The submitter must finish ownership/option setup before any payload runs.
for ((attempt=0; attempt<30; attempt++)); do
  [[ -f launch.ready ]] && break
  sleep 1
done
[[ -f launch.ready ]] || exit 125
[[ "$(hostname -s)" == "$expected_node" ]] || exit 125
preserve_server
cd "$work_dir"
printf '%s\n' "$$" > "$run_dir/supervisor_pid.txt"
hostname > "$run_dir/hostname.txt"
date -u +%Y-%m-%dT%H:%M:%SZ > "$run_dir/started_at.txt"
printf 'running\n' > "$run_dir/status.txt"
# Run a separate bash so a payload's `exit` cannot skip status/keepalive handling.
# stdin is closed: task submission must be noninteractive.
set +e
bash --noprofile --norc "$run_dir/payload.sh" > "$run_dir/stdout.log" 2> "$run_dir/stderr.log" < /dev/null &
payload_pid=$!
printf '%s\n' "$payload_pid" > "$run_dir/pid.txt"
wait "$payload_pid"
rc=$?
set -e
exit "$rc"
