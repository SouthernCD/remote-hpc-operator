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
