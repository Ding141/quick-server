---
name: quick-server
description: 通过 SSH 实际初始化用户指定的 Linux 服务器（包括 AutoDL、GPU 云和普通服务器）的 AI 开发环境，安装 Codex CLI、Claude Code 和用户级 Mihomo，配置安全的订阅管理、代理命令、UTF-8 与按网络情况选择的镜像。适用于“SSH 连接某服务器并按 quick-server 配置环境”等执行请求。
---

# Quick Server

实际连接目标并执行、检查和修复，不只输出教程。服务器地址、SSH 用户、端口和密钥取自本次用户指示或已有 SSH 配置，不在 Skill 中保存。用户请求初始化即授权范围内的常规安装与配置，不重复索要确认。

## 执行

1. 确定 SSH 目标。优先复用用户指定的 SSH alias、ssh-agent 和密钥；连接参数缺失时先检查本地 SSH 配置，仅询问无法推断的必要信息。不把密码、私钥或订阅放入命令参数、聊天输出或历史。保留 SSH 主机密钥校验；未知主机按当前工具的信任流程处理，不使用 `StrictHostKeyChecking=no`。
2. 连接后执行只读检测：`uname -srm`、`id`、`printf '%s\n' "$SHELL"`、`cat /etc/os-release`、`locale charmap`，以及 `command -v bash python3 curl wget git jq unzip codex claude mihomo conda uv npm nvidia-smi`。不要运行完整 `env` 或打印软件配置文件，它们可能含密钥。检查磁盘空间、容器和 systemd 可用性。必要时读取 [运行细节](references/operations.md)。
3. 将本 Skill 的 `scripts/` 上传到目标用户的私有临时目录。使用 SSH 创建 `umask 077; mktemp -d "$HOME/.quick-server.XXXXXXXX"`，保存返回路径；用 `scp`/SFTP 上传后通过 SSH 执行 `bash '<远端临时目录>/scripts/bootstrap.sh'`。所有主机与路径参数正确引用，禁用 xtrace；不要把 Windows 路径直接拼进远端 Shell。可使用现有 SSH 工具，或本机 OpenSSH。若仅支持交互密码，使用安全的交互终端，不安装 sshpass 或将密码放入脚本。
4. `bootstrap.sh` 会按需安装系统基础工具与 Python 3（仅作为脚本运行时），再运行 `setup.py`。它持久化 UTF-8、PATH、Shell 命令，安装官方独立 CLI、官方稳定版 Mihomo，进行镜像探测和验证。退出码 `2` 表示部分失败：查看脱敏报告，修复可处理项并幂等重跑，不把整次任务当作全失败。依赖缺失导致某一步无法运行时，继续独立项目；禁止升级或替换已有 Python、Conda、CUDA、PyTorch、Node 或项目依赖。
5. 没有订阅也完成其余配置。需要导入时由用户在远端终端运行 `~/proxy_import.sh`，隐藏输入粘贴 Clash Verge 常用订阅链接。若用户已经通过安全文件提供订阅，使用 `proxyctl.py import --stdin < 私有文件`，不把链接作为参数。不为方便而要求用户把凭据发到聊天。更新使用文件型 proxy-provider：私有下载、真实核心解析验证、原子替换和失败回滚；不接受订阅中的全局配置。
6. 修复网络失败时，先利用已可用的用户代理或直连重试，再尝试脚本列出的官方替代渠道。当前官方安装接口变化时，查看 [上游资料](references/upstream.md) 并更新适配。不能下载时可在可联网的本机从官方源获取匹配架构的二进制、核对发布摘要后经 SCP 上传；不使用第三方 GitHub 加速站或订阅转换站。不要禁用 TLS 或默认安全权限。
7. 另开 SSH 登录 Shell，并测试 Bash 交互 Shell：编码、`command -v`、`codex --version`、`claude --version`、全部代理函数、`proxy_status`、`quick_server_mirrors check`。若默认 Shell 是 Zsh，同时验证 Zsh。Fish 等 Shell 不要直接 source POSIX 脚本：为其使用原生语法增加等价适配并验证，或明确报告目前 Bash 可用、默认 Shell 适配未完成。有订阅时执行 `proxy_test` 和 `proxy_ip`，分别验证代理环境变量开启/关闭；不要登录 AI 账号或做付费 API 调用。
8. 只清理本次明确创建的远端临时目录。汇报完成项、失败/保留项、服务后端与启动持久性、实际端口、文件位置及常用命令。无订阅明确标注“代理联网测试尚未完成”，不得把本机单元测试或 `--version` 当成远端端到端验收。

## 持久性与边界

- 默认用户级安装。仅在缺少系统基础依赖时使用现有 root 或非交互 sudo；没有权限则记录失败，继续可执行部分。不修改 sudo、SSH、系统路由、防火墙、DNS、TUN 或账号认证配置。
- 受控主配置为 `~/.config/mihomo/quick-server.yaml`，不覆盖用户已有 `config.yaml`。随机 API 密钥、订阅及节点缓存仅用户可读。不会输出原始核心错误、订阅正文或配置；定位问题只能在私有环境查看并脱敏。
- 新 Shell 默认代理关闭。`proxy_on`/`proxy_off` 仅改变当前 Shell，服务启动不等于开启终端代理。`NO_PROXY` 保留用户条目并添加本地、内网及所选镜像域名；Mihomo 同时用 DIRECT 规则保证不支持 CIDR 的客户端也可直连内网。
- 优先保留可用配置。镜像探测不安装包、不改项目锁文件或频道顺序。未知/复杂配置保留并列为待处理；仅官方源故障且可信候选实测可用时写入新用户配置。使用 `quick_server_mirrors official` 只恢复本 Skill 实际管理的配置；不并列添加 `extra-index-url`。
- 无 systemd 的容器使用独立会话的 Python supervisor，提供崩溃重启、PID 身份校验和周期更新。容器销毁或重启后不能承诺自动存活；向用户报告 `proxy_start`，需要随容器启动时将它加入用户已有启动机制。systemd 用户服务未开启 linger 时也不能承诺退出最后会话后常驻，不自行启用 linger。
