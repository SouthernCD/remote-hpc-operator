# Managed notebook transport v1 · 超算端运行规范

[First installation and recovery · 首装与灾后恢复](bootstrap.md)

Read the private index, machine profile and software index for each task. The research skill calls `scripts/notebook_host.py`. This is an opt-in transport for independent-agent work on Linux with SSH and a trusted private shared POSIX filesystem. Login nodes only manage files and jobs. Each authorized remote service owns one authenticated loopback Jupyter Server. Its local broker uses HTTP and WebSocket, and exchanges small requests and responses over SSH and private atomic files. No inbound port, reverse SSH, compute-node SSH on scheduled routes or login-node Python service is required. This adapter does not provide a browser or VS Code tunnel.

每次先读私有索引、机器档案和软件索引。仅支持已核验的 Linux 共享文件系统、标准批处理 SSH 和同环境 Python 内核。登录节点只负责小文件、查询和提交。远端代理与同节点 Jupyter 通过回环 HTTP 和 WebSocket 通信，OCI 只通过 SSH 投递小请求、取回小结果。无需新增对外端口。交互浏览器、非共享存储、专用 MFA 接收器和跨环境内核沿用独立核验的原流程，不静默切换。

## Configuration · 私有配置

Use `REMOTE_HPC_OPERATOR_CONFIG_DIR` or `references/machines/local` with permissions 0700. Keep the index, one tab-delimited machine row, machine profile and configuration files at 0600. The directory must be owned by the account. Do not import project-provided shell settings as a machine profile. Compare with [index](machines/index.example.md), [machine](machines/profile.example.md), [table](machines/config.example.tsv), [rules](machines/machine.jupyter.example.json) and [existing socket](machines/machine.tmux.conf.example).

```bash
umask 077
D=${REMOTE_HPC_OPERATOR_CONFIG_DIR:-"$H/references/machines/local"}
install -d -m 700 "$D"
# New profile only. Fill verified values before use.
cp -n "$H/references/machines/machine.jupyter.example.json" "$D/$MACHINE.jupyter.json"
jq -e 'type == "object"' "$D/$MACHINE.jupyter.json"
```

Delete every unapproved strategy from the private copy. Use one resource rule per mode with a list of approved environment names. Record the short OS hostnames in nodes, including scheduler-to-OS aliases in the profile. Specify absolute activation and environment prefix, registered kernelspec, maximum seconds and exact scheduler argument vector. Include CPUs, memory, account, queue and time where required. Leave shutdown margin between service and queue limits. Install software only on the designated installation node with explicit authorization. Check for Jupyter Server, ipykernel, Tornado and a functioning registered Python kernelspec first. Use the project's documented activation and package lock. Incompatible versions require a separate reviewed profile.

私有 JSON 只留获准策略。同一机器按模式保存节点和资源限制，每个模式可以允许多套已核验环境。无需添加别名。配置实际短主机名、激活脚本、软件环境、内核名、最大秒数和调度参数，预留退出余量。安装节点和计算节点分别记录。软件缺失时先报告，按授权在安装节点复用或安装。

### Multiple environments · 多环境白名单

Keep the top-level environments catalog private. Each entry contains exactly prefix, activation and spec. Reference its key in allowed_environments on each approved strategy. Select the key with jupyter.environment in the project. A project cannot inject a script, node or scheduler option. Use distinct project IDs and roots for separate servers. Servers and kernels still use the same environment within one project.

旧版每个模式直接写 prefix、activation 和 spec 的配置仍可用。迁移时把这三项原值移至 environments 中的一个命名条目，模式保留原节点、资源和时限，用 allowed_environments 引用该条目。不要混用两种格式。未写环境名的旧托管项目必须能用 prefix 和 kernelspec 唯一匹配。运行摘要只计算实际选中的规则，新增无关环境不会导致旧记录失效。核对软件索引、激活脚本、解释器、Jupyter Server 和 kernelspec 后再加入对应模式，不能只凭名称猜路径。

The broker reserves each candidate with a Linux abstract Unix socket scoped to the user and network namespace, then checks TCP binding and the authenticated child listener. A competing managed startup skips a reserved port. No stale lease file remains on exit. On exhaustion or an external bind race, inspect the run without killing a listener or automatically resubmitting.

| Mode | Admission and evidence · 选择与证据 |
|---|---|
| slurm | Require slurm in the private table. Submit with sbatch, inspect squeue and sacct. Check job, partition, execution node, remaining time and exit. 只在 allocation 内运行，禁止绕过排队。 |
| sge | Require sge in the table. Use qsub and qstat, then qacct where available. Check queue, actual host, exit file and output. 记账不可用时单独说明，不凭队列消失判成功。 |
| direct | Only a profile_controlled machine and one explicitly selected dedicated node. The login hop must already trust the node with batch SSH. No scheduler. 私有节点直连，软件安装角色不自动获得执行权。 |
| tmux | Require explicit selection each time and a verified Slurm profile with the [existing server wrapper](existing-tmux-submission.md). Copy the example to MACHINE.tmux.conf privately, set the exact socket, owner, account, partition and QoS. Enable only after verification. The short control allocation uses one CPU, 1 GiB and five minutes. 启动为非阻塞，新建独立会话，不新建 server。控制作业结束不代表服务结束。保留原会话与 server 保活设置。 |

## Discovery and termination · 发现与停止

- Run the research skill's status first. The stable project ID and canonical project directory select `.notebook-ID/current`. A version digest covers the mode, resource policy and execution settings. Atomic mkdir claims a new service. A second submission never replaces a running, queued or uncertain one. Configuration drift stops discovery. Recover the prior mapping from the private inventory.
- Find settings, version, job, log, ready, heartbeat, binding files and exit under the exact run ID. For tmux also check `runs_root/relative-project/run-id/metadata.txt`, supervisor.log, status.txt and exit_code.txt. Keep all such paths private and exclude `.notebook-*/` from code synchronization. No recursive deployment with delete.
- A ready heartbeat is provisional. Recheck the authenticated API, job identity, kernel ID, environment, cwd and process generation before sending a cell. Changes to the source tree and input versions require a human or agent review. Each kernel belongs to one normalized notebook path. The service serializes all requests, including cross-host attempts. A client may be refused while another request is active.
- When SSH fails, first restore that approved SSH route. Compare current, run ID, claim/id, matching request, active, reply, uncertain, heartbeat, job and exit. An in-flight request may complete despite a lost client. Do not repeat a cell or manually remove an ambiguous claim. A job without an exit record requires independent diagnosis. Use the approved scheduler or profile read-only procedure. Never signal a process based solely on PID.
- Stop only an authorized idle run with its exact ID. The service observes its stop marker, closes its own Jupyter and publishes its exit. Confirm terminal evidence separately. Do not cancel a queue entry, kill a server, touch other panes or remove old results. Expiration does not renew on reconnect.

先核对运行目录、版本、心跳、作业与内核。重复启动复用原记录。失联先修原 SSH 通道，再按请求 ID 查完成证据。状态不明禁止删锁、重提或重算。只允许对已核实归属的空闲运行发停止标记，并检查调度器及退出文件。没有终态证据时停在诊断阶段。特殊节点不得自动回退到其他策略。

## Checks · 检查

Run offline wrapper tests on an authorized test node with Python 3.11+ and Bash from the skill root. Fixtures use fake SSH and tmux. They do not demonstrate cluster permission. 上线仍需按目标机器逐项实测。

```bash
python3 -B -m unittest discover -s tests
```

## Three levels of limits · 三级配置

Use notebookctl validate before launching. The skill provides defaults, the private machine strategy can override them in defaults and bound them in ceilings, then the project's jupyter block can set individual values. The machine field limit is the absolute ceiling on seconds. Values must be positive integers. Omitted defaults are constrained by the current ceilings. Explicit invalid or excessive project values are rejected. Changing a project does not reconfigure an existing service.

先查 validate。技能提供基础值，机器私有策略用 defaults 和 ceilings 指定默认值与上限，项目在 jupyter 下按需覆盖。秒数上限沿用机器 limit 字段。使用整数字节，1 MiB 为 1048576 字节。原项目显式的 1200 秒和 90 秒继续生效，删除相应键才继承新默认值。旧配置的机器 limit 仍然有效。仅为匹配升级前的运行摘要，可把原 limit 记在 previous_limit。旧服务保留查询、检查和精确停止入口；要使用新执行保护，先核实旧任务已结束并按正常流程启动新版本。禁止擅自重启。

| jupyter key | Default · 默认值 |
|---|---|
| seconds | direct/tmux 604800 (7 days), Slurm/SGE 14400 (4 hours) |
| idle_timeout | direct/tmux 86400 (24 hours), Slurm/SGE 3600 (1 hour) |
| cell_timeout | 1800 (30 minutes) |
| output_bytes | 5242880 (5 MiB) |
| request_bytes | 1048576 (1 MiB of serialized request) |
| notebook_bytes | 52428800 (50 MiB, both load and save) |
| archive_bytes | 134217728 (128 MiB per overflow archive) |

For a scheduler strategy, set scale_walltime to true only with a verified --time= or h_rt= argument and an allocation policy allowing the maximum service lifetime plus 120 seconds. Without it the existing fixed request is unchanged. Check scheduler limits, remaining allocation and costs before launch. Keep the cell timeout at least 10 seconds and more than 10 seconds below the lifetime, with enough time remaining. The MCP process has a separate nonrenewable one-hour ceiling. A new call is refused when the remaining MCP budget is too short. Native tool registration should allow at least cell_timeout plus 300 seconds for dispatch and return, within the client lifetime. Long jobs belong in the scheduler.

超算端按最后一次请求完成时间计算空闲期，普通 status 不续期。空闲到期时先占用该服务的请求锁，再确认所有内核都空闲且没有客户端连接。执行中、状态不明或无法查询时不会因空闲关闭。服务总时限和队列时限始终独立生效，忙碌不会无限延长。调度器模式启用 scale_walltime 后申请时长为本次服务时长加两分钟。OCI MCP 的一小时上限不随这些设置改变。

Output is measured as serialized output records. If an execution exceeds its inline or remaining notebook budget, continue draining the Jupyter channel through the reply and idle notifications. Return a small notice and optional text preview, plus truncated, archive and archive_complete. The private run directory holds JSONL records, including display MIME bundles. Record the real execution status separately. A missing or incomplete archive means some output could not be retained. Never replay solely because the preview was shortened. A write exceeding the notebook limit preserves the original and returns a private staged conflict. The archive ceiling is per cell execution, not a disk quota. Unsupported binary frames, interactive widgets, transport failures, individual messages above 128 MiB and genuine timeouts still need investigation.

输出超限时只写简短提示与可用的文本预览，归档保留在超算运行目录。图片以原始 MIME 数据保存，不批量下载。归档达到上限或写入失败时明确标记不完整，继续接收执行结果。不要把截断当作计算失败或自动重跑依据。归档可能含敏感数据，按项目留存政策管理。

## 项目路径登记

用户指定目录优先，其次是已有项目配置，未指定时才在机器默认工作根目录下选择项目子目录。启动前将实际目录写入私有 remote.project_root。保留其他项目原有的机器配置和会话。
默认根目录下的项目沿用原校验。对于已授权的其他目录，在 HPC 私有配置目录内使用 `<machine>.projects/<project.id>`（目录 0700，文件 0600）。两行分别为本机项目的规范绝对路径与超算项目的规范绝对路径。由操作者核实授权、目录所有权、路径及独立性后登记，勿从未核实的项目文件自动导入。备份私有登记，不提交到仓库。
用 notebookctl validate 和 status 核对目录与状态。tmux 由 Host 传入 --project 项目 ID 和 --registered-cwd 登记路径，包装脚本再次检查路径，调度记录保留在 runs_root。节点选择、资源及软件授权不变。

## Per-cell budgets and recovery · 单次超时与重连

Run `validate` before launch. `start_window` is the upper bound in seconds for starting a default cell, before service startup costs. A window under 25% of the lifetime produces a warning. Review explicit short lifetimes in existing projects. Keep active settings unchanged. Only a longer direct/tmux lifetime can be staged for the next launch while idle. Status exposes active_seconds and next_seconds after verifying the original settings and policy digest. The current deadline stays fixed. For dedicated and existing tmux sessions, omit an unnecessarily short `seconds` to inherit the approved machine default. Do not increase a scheduler request without approval.

直连或 tmux 服务空闲时可单独调长下次启动时限。原策略与其余设置须完全匹配，status 中 active_seconds 仍为原时长，next_seconds 仅供下次启动。其他配置变更须等旧服务结束。启动前检查 `start_window` 和 `warnings`。先确认服务为 ready。检查单元的输入、预计时长和运行授权，选择足以包含内核准备和输出收尾的整数秒数。轻量检查可选 30–60 秒。未指定时仍使用项目上限，不会自动压缩执行时间。下例只适用于已获准的短单元。

```bash
"$tools/call-mcp" "$PWD" "$NOTEBOOK" check --timeout 60
# Inspect the result and use its exact run, sha256 and kernel_id.
"$tools/call-mcp" "$PWD" "$NOTEBOOK" execute "$CELL_ID" "$SHA256" "$KERNEL_ID" --timeout 60 --run "$RUN_ID"
```

- `check` reports `remaining`, `max_service_timeout`, `service_ok`, `mcp_remaining`, `mcp_ok` and the requested `timeout`. Native MCP takes optional `timeout` on both tools and `run_id` on execute. A direct non-MCP connect has no MCP clock. Use 10 through the resolved `cell_timeout`, inclusive. Require more than timeout + 10 seconds on the service and timeout + 150 seconds on the MCP clock. Allow for probe and SSH latency. Check the scheduler allocation separately.
- Use `call-mcp` for automatic recovery. It starts a supervised client per invocation. A Python caller may instead reuse `with mcp_client.Client(project, notebook) as client` and call `client.invoke(tool, arguments)`. An expired client, a broken pipe or EOF during initialization/check, or an explicit pre-dispatch MCP budget refusal permits one fresh connection. Recheck the run, hash and kernel before sending. Close the old client first. Never extend the independent 3585 + 15 second supervisor. Native tools cannot replace their host process. On an explicit `mcp_budget` refusal with `dispatched=false`, use the launcher and the same checked identifiers.
- `service_budget` means the remote time is too short. Recheck with a shorter timeout only if justified. `old_service` means a running broker predates per-call limits. Omit the override if the full budget fits, or wait for an authorized new run. Do not automatically restart a kernel, submit another job or change project limits.
- `execution_unknown`, an execution timeout, missing reply, conflict or connection loss after dispatch requires inspection of the original run and saved notebook. Never resubmit automatically.

在 OCI 优先使用 `call-mcp`。每次执行前核对服务与 MCP 预算。仅检查阶段断线或明确尚未发送且 MCP 预算不足时，客户端自动新建一次连接，复核运行 ID、文件摘要和内核 ID。重连不会延长原 MCP 的一小时上限，也不会延长超算服务。原生 MCP 工具由宿主管理，明确未发送时可改用上述入口。旧服务不支持缩短超时，须沿用原值或待授权开启新服务。服务时间不足、实际执行超时和传输中断须分开处理。已经发出或状态不明的单元禁止自动重放。
