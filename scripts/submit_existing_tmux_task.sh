#!/usr/bin/env bash
# Explicit opt-in only. Transport uses Slurm; payload uses an existing tmux server.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/common.sh"
PROJECT=""
REGISTERED_CWD=""
RUN_ID=""
PAYLOAD=""
WAIT_MODE=blocking
usage() {
  cat <<'HELP'
Usage: submit_existing_tmux_task.sh --machine ID --project RELPATH_OR_ID [--registered-cwd EXACT_PATH] --script LOCAL.sh [--run-id ID] [--blocking|--non-blocking]
Requires private <machine>.tmux.conf enabling this submission mode.
Creates a new detached session on the EXISTING server, never reuses a pane.
The session disappears on completion; durable logs/status stay in runs_root.
Keeps server exit-empty and exit-unattached OFF, including after completion.
Default --blocking: release control allocation, wait via shared files on login host, return task exit code.
--non-blocking: return after submission; success does not mean task completion.
Interrupting the wait does not stop the task or tmux server.
Does not retry uncertain submissions. Reusing a run-id is rejected.
HELP
}
while (($#)); do
  case "$1" in
    --machine|--project|--registered-cwd|--script|--run-id)
      (($# >= 2)) || die "missing value for $1"
      case "$1" in
        --machine) MACHINE=$2;; --project) PROJECT=$2;;
        --registered-cwd) REGISTERED_CWD=$2;;
        --script) PAYLOAD=$2;; --run-id) RUN_ID=$2;;
      esac
      shift 2;;
    --blocking|--non-blocking)
      [[ "$1" == --blocking ]] && WAIT_MODE=blocking || WAIT_MODE=non-blocking
      shift;;
    --help|-h) usage; exit 0;;
    *) die "unknown argument: $1";;
  esac
done
load_machine_config
require_scheduler slurm
ensure_project_relpath "$PROJECT"
[[ -f "$PAYLOAD" ]] || die 'local payload script not found'
bash -n -- "$PAYLOAD"
[[ -n "$RUN_ID" ]] || RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$-${RANDOM}"
[[ "$RUN_ID" =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ ]] || die 'invalid run-id'
[[ "$MACHINE" =~ ^[A-Za-z0-9_-]+$ ]] || die 'invalid machine id'
if [[ -n $REGISTERED_CWD ]]; then
  [[ $PROJECT =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] || die 'invalid registered project id'
  entry="$MACHINE_CONFIG_DIR/$MACHINE.projects/$PROJECT"
  [[ -f $entry && ! -L $entry && -O $entry && $(stat -c %a "$entry") == 600 ]] || die 'missing or insecure registration'
  mapfile -t binding < "$entry"
  [[ ${#binding[@]} == 2 && ${binding[1]} == "$REGISTERED_CWD" &&
     $REGISTERED_CWD =~ ^/[a-zA-Z0-9_./-]+$ && $REGISTERED_CWD != *..* ]] || die 'unapproved project directory'
fi
TMUX_MODE_ENABLED=no
TMUX_PRESERVE_SERVER=no
TMUX_CONFIG="$MACHINE_CONFIG_DIR/$MACHINE.tmux.conf"
[[ -f "$TMUX_CONFIG" ]] || die "missing explicit tmux config: $TMUX_CONFIG"
# Trusted private configuration contains assignments, not task command strings.
source "$TMUX_CONFIG"
[[ "$TMUX_MODE_ENABLED" == yes && "$TMUX_PRESERVE_SERVER" == yes ]] || die 'tmux mode/keepalive not enabled'
for key in TMUX_NODE TMUX_SOCKET TMUX_OWNER_UID TMUX_ACCOUNT TMUX_PARTITION TMUX_QOS; do
  require_arg "${!key:-}" "$key"
done
[[ "$TMUX_SOCKET" = /* && "$TMUX_OWNER_UID" =~ ^[0-9]+$ ]] || die 'invalid socket/uid configuration'
# No control command is accepted from the user. The only allocation is bounded.
printf -v remote_command '%q ' srun --immediate=30 "--account=$TMUX_ACCOUNT" "--qos=$TMUX_QOS" \
  "--partition=$TMUX_PARTITION" "--nodelist=$TMUX_NODE" --nodes=1 --ntasks=1 \
  --cpus-per-task=1 --mem=1G --time=00:05:00 --job-name=tmux-task-submit bash -s
# Keep the canonical remote run directory for the optional second SSH wait.
submit_output=$(mktemp)
trap 'rm -f "$submit_output"' EXIT
# Stream one quoted script; no remote eval and no task execution on login host.
{
  printf 'set -euo pipefail\numask 077\n'
  printf 'node=%q\nsocket=%q\nowner_uid=%q\nwork_root=%q\nruns_root=%q\nproject=%q\nrun_id=%q\nwait_mode=%q\n' \
    "$TMUX_NODE" "$TMUX_SOCKET" "$TMUX_OWNER_UID" "$REMOTE_WORK_ROOT" "$RUNS_ROOT" "$PROJECT" "$RUN_ID" "$WAIT_MODE"
  printf 'registered_cwd=%q\n' "$REGISTERED_CWD"
  cat <<'REMOTE_SETUP'
[[ "$(hostname -s)" == "$node" ]] || { echo 'wrong execution node' >&2; exit 1; }
[[ "$(id -u)" == "$owner_uid" && -S "$socket" ]] || { echo 'socket/identity check failed' >&2; exit 1; }
[[ "$(stat -c %u "$socket")" == "$owner_uid" ]] || exit 1
# -N prevents tmux from starting a replacement server, including new-session.
tmx() { tmux -N -S "$socket" "$@"; }
server_pid=$(tmx display-message -p '#{pid}')
[[ "$server_pid" =~ ^[0-9]+$ ]] || exit 1
# Check hooks BEFORE any set-option can trigger after-set-option hooks.
session_hooks=$(tmx show-hooks -g)
window_hooks=$(tmx show-hooks -gw)
if printf '%s\n%s\n' "$session_hooks" "$window_hooks" | awk 'NF > 1 { configured=1 } END { exit !configured }'; then
  echo 'configured tmux hooks require review; refusing automatic submission' >&2
  exit 1
fi
# Refuse unsafe inherited lifecycle options, even if transport drops before setup.
[[ "$(tmx show-options -gwv remain-on-exit)" == off ]] || { echo 'global remain-on-exit must be off' >&2; exit 1; }
[[ "$(tmx show-options -gv destroy-unattached)" == off ]] || { echo 'global destroy-unattached must be off' >&2; exit 1; }
# This protective change intentionally survives submission, task completion and errors.
tmx set-option -s exit-empty off
tmx set-option -s exit-unattached off
[[ "$(tmx show-options -sv exit-empty)" == off && "$(tmx show-options -sv exit-unattached)" == off ]] || exit 1
# Canonical confinement rejects symlink escapes as well as ../ traversal.
work_root=$(realpath -e "$work_root")
if [[ -n $registered_cwd ]]; then
  work_dir=$(realpath -e "$registered_cwd")
  [[ $work_dir == "$registered_cwd" && $work_dir != / && -d $work_dir ]] || exit 1
else
  work_dir=$(realpath -e "$work_root/$project")
  [[ "$work_dir/" == "$work_root/"* ]] || exit 1
fi
runs_root=$(realpath -e "$runs_root")
[[ "$runs_root/" == "$work_root/"* ]] || exit 1
mkdir -p "$runs_root/$project"
run_parent=$(realpath -e "$runs_root/$project")
[[ "$run_parent/" == "$runs_root/"* ]] || exit 1
run_dir="$run_parent/$run_id"
# Atomic claim: an existing directory means uncertain/duplicate submission; never retry.
mkdir "$run_dir"
printf 'preparing\n' > "$run_dir/status.txt"
: > "$run_dir/stdout.log"
: > "$run_dir/stderr.log"
REMOTE_SETUP
  printf "base64 -d > \"\$run_dir/payload.sh\" <<'PAYLOAD_BASE64'\n"
  base64 < "$PAYLOAD"
  printf '\nPAYLOAD_BASE64\n'
  printf "base64 -d > \"\$run_dir/runner.sh\" <<'RUNNER_BASE64'\n"
  base64 < "$SCRIPT_DIR/tmux_task_runner.sh"
  printf '\nRUNNER_BASE64\n'
  cat <<'REMOTE_SUBMIT'
bash -n "$run_dir/payload.sh"
bash -n "$run_dir/runner.sh"
session_name="agent-${run_id}"
printf -v command 'exec bash --noprofile --norc %q %q %q %q %q %q' \
  "$run_dir/runner.sh" "$run_dir" "$socket" "$server_pid" "$node" "$work_dir"
printf 'mode=existing_tmux\nrun_dir=%s\nsocket=%s\nserver_pid=%s\nsession_name=%s\ncontrol_job_id=%s\nwait_mode=%s\n' \
  "$run_dir" "$socket" "$server_pid" "$session_name" "${SLURM_JOB_ID:-unknown}" "$wait_mode" > "$run_dir/metadata.txt"
# The gated runner does not exit until setup is complete or its timeout expires.
created=$(tmx new-session -d -s "$session_name" -c "$work_dir" -P -F '#{session_id} #{window_id} #{pane_id}' "$command")
read -r session_id window_id pane_id <<< "$created"
[[ "$session_id" =~ ^\$[0-9]+$ && "$window_id" =~ ^@[0-9]+$ && "$pane_id" =~ ^%[0-9]+$ ]] || exit 1
printf 'session_id=%s\nwindow_id=%s\npane_id=%s\n' "$session_id" "$window_id" "$pane_id" >> "$run_dir/metadata.txt"
# These options are scoped to OUR new session/window only.
tmx set-option -t "$session_id" destroy-unattached off
tmx set-window-option -t "$window_id" remain-on-exit off
[[ "$(tmx display-message -p '#{pid}')" == "$server_pid" ]] || exit 1
printf 'submitted\n' > "$run_dir/status.txt"
touch "$run_dir/launch.ready"
cat "$run_dir/metadata.txt"
printf 'stdout=%s/stdout.log\nstderr=%s/stderr.log\nstatus=%s/status.txt\n' "$run_dir" "$run_dir" "$run_dir"
REMOTE_SUBMIT
} | ssh -o StrictHostKeyChecking=yes -o BatchMode=yes -o ConnectTimeout=15 "$SSH_ALIAS" "$remote_command" | tee "$submit_output"
if [[ "$WAIT_MODE" == blocking ]]; then
  run_dir=$(awk '/^run_dir=/{sub(/^run_dir=/, ""); print; exit}' "$submit_output")
  [[ -n "$run_dir" ]] || die 'missing remote run directory; inspect submission before retrying'
  # The submit allocation has ended. Only a read-only login-host waiter remains.
  # No traps cancel the task on local interruption or loss of the wait connection.
  {
    printf 'run_dir=%q\n' "$run_dir"
    cat "$SCRIPT_DIR/wait_tmux_task.sh"
  } | ssh -o StrictHostKeyChecking=yes -o BatchMode=yes -o ConnectTimeout=15 "$SSH_ALIAS" 'bash -s'
fi
