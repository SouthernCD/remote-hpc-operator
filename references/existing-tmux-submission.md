# Existing tmux Server Submission

Read only when the target profile explicitly allows this mode AND the user selects it. This does not change default scheduler submission or user-only manual submission.

## Required entry point

Use the tested `scripts/submit_existing_tmux_task.sh` wrapper. Do not reimplement submission with ad hoc SSH, `send-keys`, `new-window` or cleanup commands. It creates a separate detached session per task on the configured existing server. Task completion/failure removes its own session/window naturally; no idle shell is left behind. No existing session or pane is reused.

```bash
scripts/submit_existing_tmux_task.sh \
  --machine <machine_id> \
  --project <relative_project_path> \
  --run-id <unique_run_id> \
  --script <local_payload.sh>
```

## Blocking and nonblocking modes

- **Default: `--blocking`** (the flag is optional). After submission, release the control allocation and wait for the supervisor's atomic `result.ready` marker through a separate read-only SSH session on the login host. Return the payload exit code, including nonzero failures. Waiting does not hold the 1-CPU allocation. The marker is published after output/status are saved and server keepalive is verified.
- **`--non-blocking`**: return after submission/launch-gate setup. Exit code 0 means submitted, not completed; inspect run files later. Use this explicitly for long jobs when handing progress back to the user, parallel submissions, or workflows that should continue without waiting. Do not interpret its return as task success.
- Agent must choose the mode deliberately: use the default when the next step needs the result; use `--non-blocking` when the task should continue in the background. Tell the user which mode was used. Keep lengthy blocking tool calls resumable and remain available for progress updates.
- There is no implicit task timeout. A lost worker or an unverifiable cleanup may leave no completion marker; inspect logs/status and report uncertainty instead of resubmitting. Interrupting/disconnecting the wait does not cancel the payload or close its tmux session/server. A transport error is not a payload result.

```bash
# Wait for completion and return the task exit code (also the default).
scripts/submit_existing_tmux_task.sh --machine <machine_id> --project <project> --script <local_payload.sh> --blocking

# Submit and hand off immediately after submission.
scripts/submit_existing_tmux_task.sh --machine <machine_id> --project <project> --script <local_payload.sh> --non-blocking
```

The project directory must already exist within the machine's work root. The local Bash payload must activate its environment explicitly, use foreground commands, set its working directory/thread limits, and avoid interactive prompts. Do not put tmux lifecycle commands in the payload. Quote local paths normally. A run ID is single-use; if submission is interrupted or returns an ambiguous error, inspect that run's logs/metadata before doing anything else. Do not rerun under a new ID to bypass a duplicate refusal.

The wrapper reads `config.tsv` via the existing machine helpers plus trusted private `<machine_id>.tmux.conf`. Required assignments:

```bash
TMUX_MODE_ENABLED=yes
TMUX_PRESERVE_SERVER=yes
TMUX_NODE=<node>
TMUX_SOCKET=<absolute_existing_socket>
TMUX_OWNER_UID=<uid>
TMUX_ACCOUNT=<account>
TMUX_PARTITION=<partition>
TMUX_QOS=<qos>
```

Keep real endpoints in the private directory only. The extra config does not relax `scheduler_only` or direct-SSH enforcement. The wrapper invokes a bounded 1-CPU, 1-GiB, 5-minute Slurm control allocation via `srun ... bash -s`; this runs the control script without needing a terminal. Only payload work runs under the existing tmux server. Do not present the control allocation's job ID/resources as belonging to the payload.

## Server preservation and cleanup

- Every tmux invocation uses `-N -S <configured_socket>`. Missing socket/server means failure, never replacement-server creation. Node, UID, socket ownership and server identity are checked.
- The wrapper explicitly keeps server options `exit-empty=off` and `exit-unattached=off`. These protections remain in force after completion/errors; **do not restore `exit-empty=on`**. This allows the server to survive even when the last task session disappears.
- The only new session belongs to this run. Its `destroy-unattached` is disabled and its own window's `remain-on-exit` is disabled. A startup gate lets these settings and metadata finish before payload execution. Configured global session/window hooks cause a refusal pending review. Unsafe inherited `remain-on-exit` or `destroy-unattached` values are refused before creating a session.
- Neither wrapper nor supervisor contains a server/session/window/pane kill operation. The supervisor runs the payload, records its exit code, verifies server keepalive, then exits naturally. It never manipulates existing business panes or sessions.
- If the supervisor cannot verify server identity/keepalive at cleanup, it records `cleanup_error.txt` and stays in a safety hold rather than risk the server exiting. Report this exceptional residual session and diagnose; do not force cleanup. Abrupt machine/server termination or external option changes cannot be made safe by assuming cleanup succeeded.

## Progress and handoff

In blocking mode, wrapper return reports the final payload exit code after server protection verification. In nonblocking mode, success means submission and launch-gate setup succeeded, not task completion. Return the actual run directory printed by the wrapper. It contains:

- `metadata.txt`: socket/server PID, unique session name and session/window/pane IDs, control job ID and selected wait mode.
- `payload.sh`, `runner.sh`: exact task and supervisor submitted.
- `stdout.log`, `stderr.log`, `supervisor.log`: task output and supervisor diagnostics.
- `status.txt`: `preparing`, `submitted`, `running`, `completed`, `failed` or `not_started`.
- `result.ready`: atomic final exit code, published after the supervisor verifies keepalive; used by blocking mode.
- `pid.txt`, `supervisor_pid.txt`, `hostname.txt`, `started_at.txt`, `finished_at.txt`, `exit_code.txt`: populated as execution proceeds.

Prefer reading shared files through the login host for subsequent progress requests. If logs are insufficient, request a fresh small Slurm allocation and inspect only the recorded socket/session/PIDs. Session absence alone is not a failure: completed and failed tasks both clean up. Stale `running` status alone does not prove liveness; verify PID identity before reporting. Never restart from a status request. Persistent audit/log files belong in the run directory; do not erase them to hide task history.
