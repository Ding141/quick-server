# 运行与维护

## SSH 认证排查

- 对配置好的别名先执行 `ssh -T -o BatchMode=yes <别名> true`。若握手通过但公钥被拒，用 `ssh -v` 核对实际选择的身份，只报告与该身份相关的脱敏结果。优先核对本机 `.pub` 指纹与目标用户实际生效的 `AuthorizedKeysFile`。检查文件属主和权限，也检查 `authorized_keys2` 或 `sshd -T` 返回的其他路径。
- 只有密码登录可用时，在可见的 OpenSSH 交互终端让用户输入密码。Windows 上 `ControlMaster` 的存活检查通过，也可能在开启新会话时失败。用单条已认证 SSH 连接完成后续操作，或在用户恢复公钥登录后重试。
- 用户另行授权恢复免密登录时，核对其提供的公钥，保留原有授权行，再用禁用密码的新会话验收。AutoDL 用户也可以在控制台的 **容器实例 → 设置密钥登录** 粘贴完整 `.pub` 内容。 [AutoDL SSH 文档](https://api.autodl.com/docs/ssh/)

## VS Code Remote-SSH 排查

- 在本机 VS Code 的 **输出 → Remote - SSH** 查看当前连接的版本、下载位置和进度。启用 Exec Server 时，日志可能先记录 `cli-alpine-x64` 由本机下载并传输，随后由远端 CLI 下载 `vscode-server-linux-x64`。以实际日志和远端进程的代理环境为准。切换下载端前比较完整包的下载和 SCP 时间，保留正在完成或已安装的 `~/.vscode-server` 缓存。 [Microsoft Remote-SSH 文档](https://code.visualstudio.com/docs/remote/ssh) · [Exec Server 排查](https://github.com/microsoft/vscode-remote-release/wiki/Remote-SSH-troubleshooting)
- SSH 耗时短且日志已出现 `Found running server`，随后长时间停在 `Installing extensions...` 时，核对 `remote.SSH.defaultExtensions` 与远端已登记的扩展。该规则会在建立连接时提交安装请求。可先在新连接中暂停该列表并查看管理连接和扩展宿主是否启动。变更用户设置会影响其他 SSH 主机，修改前核对用户意图。 [Microsoft 默认扩展设置](https://code.visualstudio.com/docs/remote/ssh#_always-installed-extensions)

## 代理出口排查

`proxy_status` 显示 Mihomo、本机端口及订阅状态。用 `proxy_ip` 或一次已知 HTTPS 请求确认出口。出口失败时，在目标机器检查已导入节点的 DNS 解析与 TCP 握手，只汇报可达数量和错误阶段。TCP 尚未建立时，检查订阅节点端口、服务商状态和目标机器出口策略。TLS 阶段报错时核对节点配置与证书信任链。

若本机已有可用 HTTP 代理，可用 SSH 临时转发。示例中的 `gpu-dev` 和 `7890` 分别替换为目标别名和本机代理端口。

```bash
ssh -NT -o ExitOnForwardFailure=yes -R 127.0.0.1:17890:127.0.0.1:7890 gpu-dev
```

在需要代理的远端终端启用该连接并测试出口。

```bash
proxy_on --relay 17890
proxy_ip
```

反向转发只绑定远端回环地址，依赖本机代理和 SSH 会话。远端用 `proxy_off` 清除当前终端的设置，本机结束 SSH 进程会关闭转发。

## 文件

| 位置 | 用途 |
|---|---|
| `~/.local/share/quick-server/scripts/` | 持久运行时；Python 标准库，无 pip 包依赖 |
| `~/.local/bin/` | Codex、Claude 的官方安装位置；quick-server-mihomo 受控二进制 |
| `~/.config/quick-server/env.sh`、`proxy.sh` | UTF-8、PATH、Shell 函数 |
| `~/.config/quick-server/mirrors.json` | 镜像探测结果与受控文件摘要 |
| `~/.config/quick-server/report.json` | 不含凭据的结果报告 |
| `~/.config/mihomo/quick-server.yaml` | 受控 YAML 主配置（JSON 是 YAML 子集） |
| `~/.config/mihomo/quick-server/` | 0600 状态、订阅 URL、provider、事务恢复记录与 PID |
| `~/proxy_import.sh` | 隐藏输入导入订阅，或用 `--stdin` 读取私有文件 |
| `~/.config/systemd/user/quick-server-proxy.service` | 可用时创建的用户服务 |

文件修改前创建带时间戳的 `.bak.*`，权限 0600；含订阅的备份同样保密，不上传 Git。只管理有所有权标记的文件；用户修改受控主配置后停止自动覆盖并报告。可以审阅和合并差异后重跑。

## 命令

`bash ~/proxy_import.sh` 从控制终端读取 HTTPS 订阅，输入不回显。使用 `ssh -tt <别名> 'bash ~/proxy_import.sh'` 可为非交互 SSH 分配终端。已有权限为 `0600` 的输入文件时，用 `bash ~/proxy_import.sh --stdin < 私有文件`，用完清理该文件。

`proxy_on` / `proxy_off` 修改当前终端的大小写 HTTP、HTTPS、ALL、FTP 代理变量，保留并合并大小写 NO_PROXY。重新 source 不会自动启用代理。新 Bash/Zsh 会话清除继承的代理变量。

`proxy_start` / `proxy_stop` / `proxy_restart` 管理当前用户的服务；重复启动不产生重复实例。核心异常退出后由 supervisor 重试。连续启动失败有次数限制；失败原因只以类别报告，不输出可能携带凭据的核心日志。

`proxy_status` 显示服务、端口、当前 Shell 开关、脱敏订阅和选择链；`proxy_sub` 仅显示订阅主机和指纹；`proxy_update` 立即刷新。后台每 6 小时更新，失败保留旧节点，后续周期重试。`proxy_select '节点名'` 手动选择；不带参数交互选择；`proxy_auto` 选择自动组。`proxy_nodes` 查看名称；`proxy_current` 递归显示选择组到实际节点的链，DIRECT/REJECT 也明确显示。

`proxy_test` 在隔离临时核心中最多 8 个并发测试节点，按延迟排序，超时/失败置底，不写生产服务的延迟历史或选择器。`proxy_ip` 明确通过本地代理访问出口查询服务，有官方/公开服务回退；无订阅时拒绝把 DIRECT 出口当作代理验收。

`quick_server_mirrors apply` 用 HTTPS 实测常用软件源。修复已知公共索引后，用 `quick_server_mirrors check` 和相应包管理器确认实际设置。`quick_server_mirrors official` 仅撤销 Quick Server 创建且未被用户改动的镜像文件。`quick_server_hf_download` 为单次公开下载选用已验证端点，并清除该进程的 Hugging Face 令牌输入。私有仓库使用用户的正常官方认证流程。

## 验证与限制

在 Linux 上运行 `python3 -m unittest discover -s tests -v` 和 `bash tests/test_proxy_shell.sh`。分别用 `bash -n` 检查 `scripts/bootstrap.sh` 与 `scripts/proxy.sh`。设置 `MIHOMO_TEST_BINARY` 为本地官方核心路径可启用真实 provider 解析、端口、订阅回滚与 API 集成测试。systemd、`/proc`、权限、控制终端和 Shell 登录行为应在 Linux 环境验证。

端口从 7890/9090 向上搜索空闲端口。若启动时发生竞争则重试选端口并更新受控配置；用户改过主配置时停止。代理和 API 仅监听 localhost，不开放 LAN 或 TUN。API 请求由 Python 内部带 Authorization，不把密钥交给 curl 参数或环境变量。

首次安装应在家目录有足够空间（建议 1 GiB）时进行。官方 CLI 安装脚本下载后执行，固定使用稳定通道；下载/安装错误输出不自动公开。架构不受官方支持时记录并继续，不安装来源不明的兼容包。
