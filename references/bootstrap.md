# OCI 首次安装与灾后恢复 · First installation and disaster recovery

本页适用于 Ubuntu 24.04 的普通用户，假定没有原 OCI 磁盘。先恢复超算入口，再恢复笔记客户端。命令中大写变量由可信恢复清单赋值。两套技能按 managed-v1 接口配对。静态检查不能证明恢复演练成功。

Use a fresh Ubuntu 24.04 account with an independent SSH or console recovery path. Supply the upper-case variables from your trusted recovery record. Restore the HPC transport before the notebook client. This is a runbook, not evidence of a clean-host drill.

## 0. 故障前保管 · Recovery inventory

- 在 OCI 以外由用户保管加密备份，解锁资料分开保存。记录两个完整提交 SHA、锁文件摘要、架构、软件版本、SSH 主机指纹可信来源、私有机器索引和档案、SSH 配置、调度参数、软件激活入口、项目映射、挂载卷与目录、Codex 主机规则、重授权联系人和 MFA 步骤。定期核对备份可读。私钥只走获准的凭据保管或重签渠道。
- Keep an encrypted off-host inventory with a separate recovery key. Include both full revisions, client lock digest, architecture, tool versions, trusted host fingerprints, private profiles, SSH configuration, scheduler and environment rules, project mappings, Drive identity, mount configuration, host instructions and MFA recovery contacts. Check readability. Reissue lost keys through the administrator. Do not copy stale tokens, locks, service state, sockets, cache trees or old process IDs. Unflushed changes may require separate recovery.
- GitHub 无法还原个人权限、Drive 文件、失效内核的变量或未上传的修改。Do not print credentials, store them in Git or Drive, or restore an old control process.

## 1. 系统层 · Host owner

核对发行版、磁盘、架构、时间和备用登录，再由管理员在 root 终端执行需要的命令。现有主机跳过已具备的部分。只在需要尾网时安装 Tailscale。保留已有访问策略，不开放 Jupyter 入站端口。

Check the OS, CPU, storage, clock and backup access first. Only the host administrator runs the root block. Skip existing components. Use the Tailscale block only for a private-network route. Confirm the device and access policy in the admin console.

```bash
cat /etc/os-release
uname -m
df -h / /home
timedatectl status
# root, Ubuntu 24.04
apt-get update
apt-get install -y git openssh-client curl ca-certificates python3.12 python3.12-venv pipx util-linux fuse3 rclone jq tmux nodejs npm
# optional, root
curl -fsSLo /usr/share/keyrings/tailscale-archive-keyring.gpg https://pkgs.tailscale.com/stable/ubuntu/noble.noarmor.gpg
curl -fsSLo /etc/apt/sources.list.d/tailscale.list https://pkgs.tailscale.com/stable/ubuntu/noble.tailscale-keyring.list
apt-get update
apt-get install -y tailscale
systemctl enable --now tailscaled
tailscale up
```

Use the [official package instructions](https://pkgs.tailscale.com/stable/) for other releases. Confirm a new device manually. Revoke lost-host access separately when authorized. Do not enable public sharing.

## 2. 账户与存储 · Ordinary user only

先还原用户级操作制度。按恢复清单安装已核验版本。无浏览器时使用产品提供的设备登录或由用户完成 OAuth。只在本人终端操作，登录输出不要粘贴给 Agent。先核验挂载指向正确云盘和已知文件，失败就停写。已有挂载不得重复启动。

Restore the account's host policy. Install the approved versions from the inventory. Complete authentication interactively in a private terminal. Never post login output. Only one mount may own a given cache. Confirm the expected Drive file before project writes.

```bash
set -eu
umask 077
export PATH="$HOME/.local/bin:$PATH"
install -d -m 700 "$HOME/.local/bin" "$HOME/.agents/skills" "$HOME/.ssh"
pipx install "uv==$UV_VERSION"
npm install --prefix "$HOME/.local" -g "@openai/codex@$CODEX_VERSION"
uv --version
codex --version
codex login
codex login status
# Recreate a Drive remote named research or restore its protected configuration.
rclone config
mkdir -p "$HOME/GoogleDrive"
# Only if the mount point is empty and no existing mount service is running.
test -z "$(ls -A "$HOME/GoogleDrive")"
systemd-run --user --unit=research-drive "$(command -v rclone)" mount research: "$HOME/GoogleDrive" --vfs-cache-mode writes --vfs-cache-max-size 2G
for i in $(seq 1 30); do
  mountpoint -q "$HOME/GoogleDrive" && break
  sleep 1
done
mountpoint "$HOME/GoogleDrive"
findmnt -T "$HOME/GoogleDrive" -o SOURCE,FSTYPE
test -r "$HOME/GoogleDrive/$KNOWN_FILE"
```

This transient mount needs restarting after reboot. Restore a reviewed user unit for persistence if authorized. Preserve outstanding uploads when diagnosing a mount. Check [rclone mount](https://rclone.org/commands/rclone_mount/), [uv installation](https://docs.astral.sh/uv/getting-started/installation/) and [Codex CLI](https://developers.openai.com/codex/cli/). If a version or matching binary is unavailable, verify an alternative before changing the inventory.

## 3. 固定两库版本 · Pin the pair

清单提供 H_REV、R_REV 和 LOCK_SHA256。这里只针对空目录。已有安装先保留原本和私有差异，在另一版本目录准备候选。禁止覆盖未知改动。若机器尚无恢复清单，先由用户确认可信发布版本与配置，不能拿示例连接真实机器。

For an empty install, set H_REV, R_REV and LOCK_SHA256 from an independently trusted inventory. Stage upgrades separately. Never replace an existing private tree or silently select latest main.

```bash
set -eu
base="$HOME/.agents/skills"
H="$base/remote-hpc-operator"
R="$base/research-notebook-analysis"
test ! -e "$H"
test ! -e "$R"
git clone https://github.com/SouthernCD/remote-hpc-operator.git "$H"
git clone https://github.com/SouthernCD/research-notebook-analysis.git "$R"
git -C "$H" checkout --detach "$H_REV"
git -C "$R" checkout --detach "$R_REV"
test "$(git -C "$H" rev-parse HEAD)" = "$H_REV"
test "$(git -C "$R" rev-parse HEAD)" = "$R_REV"
test "$(cat "$R/references/hpc-revision.txt")" = "$H_REV"
printf '%s  %s\n' "$LOCK_SHA256" "$R/scripts/client.lock" | sha256sum -c -
```

## 4. 超算入口 · Restore one approved target

恢复可信 SSH 配置与已验证指纹。不要用未验证扫描结果替代。缺私钥走管理员流程。多因素环境先按私有档案检查已有主连接，只有用户准备好时才走一次授权流程。以下直连检查仅适用于支持标准非交互 SSH 的档案。核对机器身份、存储、软件索引、调度器和队列。安装软件需另有授权和安装节点。

Restore trusted SSH configuration and verified known hosts. Reissue missing credentials. For MFA use the private check and login procedure, with one user-confirmed attempt. The following commands assume a verified standard batch SSH route, a restored secure directory PRIVATE_SOURCE and one selected MACHINE. Inspect scripts before trusting them. Reject unknown hosts, wrong identities, unapproved paths and unsupported routes.

```bash
set -eu
D="$H/references/machines/local"
install -d -m 700 "$D"
for f in index.md config.tsv "$MACHINE.md" "$MACHINE.jupyter.json"; do
  install -m 600 "$PRIVATE_SOURCE/$f" "$D/$f"
done
if test -f "$PRIVATE_SOURCE/$MACHINE.tmux.conf"; then
  install -m 600 "$PRIVATE_SOURCE/$MACHINE.tmux.conf" "$D/"
fi
alias_name=$(awk -F '\t' -v m="$MACHINE" '$1==m{print $2}' "$D/config.tsv")
test -n "$alias_name"
ssh -o StrictHostKeyChecking=yes -o BatchMode=yes "$alias_name" 'hostname; id -un; pwd'
# Select just the approved scheduler, when applicable
# ssh "$alias_name" 'squeue -u "$USER"'
# ssh "$alias_name" 'qstat -u "$USER"'
```

缺配置时参照 HPC 技能 references/machines 下的示例，从管理员与项目记录重建。机器资料不全时只能继续编辑。Read the HPC skill's `references/managed.md` for field definitions, authorized node selection and safe discovery. Rebuild missing profiles from verified facts.

## 5. 客户端 · Restore the client

```bash
"$R/scripts/install-client"
client="$HOME/.local/share/jupyter-mcp/current"
uv pip check --python "$client/bin/python"
"$client/bin/python" -I -c 'from mcp.server.mcpserver import MCPServer; import jupyter_server, jupyter_collaboration'
mountpoint -q "$HOME/GoogleDrive" || exit 1
cd "$HOME/GoogleDrive/$PROJECT"
"$R/scripts/notebookctl" validate "$PWD" "$NOTEBOOK"
"$R/scripts/notebookctl" status "$PWD" "$NOTEBOOK"
```

预期依赖检查通过，status 只读。实际项目配置按科研技能 `references/managed.md` 复核。未请求执行时到此停止。任务已授权时，先用 check 复核远端存活状态，准确核对原内核、环境、源码和输入。旧服务消失时，先确定原任务结束再建新服务，按笔记重放约定恢复。不要重启原有密钥服务或复用旧端口。

Expect a consistent environment and a read-only status. Stop here for edit-only work. For an authorized execution, follow the research skill's `references/managed.md`. Check the actual host, kernel, workspace, sources and inputs before reuse. If the service is gone, establish terminal evidence before starting a new one. Never infer live variables from Git or stored output.

## 6. 回滚、卸载与验收 · Rollback, removal and acceptance

保留上一对技能目录、私有配置和共享客户端版本。停用新入口，待本次调用退出后切回原入口。保留远端作业、工作目录和未同步文件。卸载只移走已核实归属且无人使用的版本，先保留可逆备份。用户级工具无需改动系统服务。

Record the previous verified pair, private configuration and client target. Use versioned directories or the previous launcher to roll back both skills together after client calls finish. Preserve unrelated services and unsynced files. For a previously recorded client directory OLD_TARGET under versions, switch the symlink atomically.

```bash
cd "$HOME/.local/share/jupyter-mcp"
test -f "$OLD_TARGET/.complete"
test -x "$OLD_TARGET/bin/python"
ln -s "$OLD_TARGET" ".rollback-$$"
mv -Tf ".rollback-$$" current
```

For removal, disable only this integration, archive the two unused version directories and keep the private inventory encrypted. Never stop a remote job as a side effect. A full drill requires separate authorization. Record static checks separately from a clean-host restore, including login prompts, elapsed time, a new tiny cell and a reconnect that reads the original value without replay.

卸载不附带取消作业。独立重建演练需另行授权，记录版本、人工认证、用时、新单元和重连读值。仅核对命令、模板、依赖和引用时，明确标为静态检查。
