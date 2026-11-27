---
name: quick-server
description: 通过 SSH 实际初始化用户指定的 Linux 服务器（包括 AutoDL、GPU 云和普通服务器）的 AI 开发环境，安装 Codex CLI、Claude Code 和用户级 Mihomo，配置安全的订阅管理、代理命令、UTF-8 与按网络情况选择的镜像。适用于“SSH 连接某服务器并按 quick-server 配置环境”等执行请求。
---

# Quick Server

实际连接目标并执行、检查和修复，不只输出教程。服务器地址、SSH 用户、端口和密钥取自本次用户指示或已有 SSH 配置，不在 Skill 中保存。用户请求初始化即授权范围内的常规安装与配置，不重复索要确认。

## 执行

1. 确定 SSH 目标。复用用户指定的 SSH 别名、ssh-agent 和密钥，用批处理模式验证登录，保留主机密钥校验。遇到公钥被拒、仅支持密码或 Windows 会话复用失败时，按 [SSH 认证排查](references/operations.md#ssh-认证排查) 继续。密码、私钥和订阅通过交互终端或私有文件处理。
2. 连接后执行只读检测：`uname -srm`、`id`、`printf '%s\n' "$SHELL"`、`cat /etc/os-release`、`locale charmap`，以及 `command -v bash python3 curl wget git jq unzip codex claude mihomo conda uv npm nvidia-smi`。不要运行完整 `env` 或打印软件配置文件，它们可能含密钥。检查磁盘空间、容器和 systemd 可用性。必要时读取 [运行细节](references/operations.md)。
3. 将本 Skill 的 `scripts/` 上传到目标用户的私有临时目录。使用 SSH 创建 `umask 077; mktemp -d "$HOME/.quick-server.XXXXXXXX"`，记录返回路径，经 SCP、SFTP 或已认证的 SSH 会话上传并运行 `bash '<远端临时目录>/scripts/bootstrap.sh'`。分别引用本机与远端路径，关闭 xtrace。
4. `bootstrap.sh` 优先复用兼容的 Python 3，包括非登录 SSH 的 PATH 中可能找不到的 Miniconda，再按需安装缺少的基础工具。`setup.py` 配置 UTF-8、PATH、代理函数和镜像，安装官方 CLI 与 Mihomo。退出码 `2` 时按脱敏报告修复失败项并幂等重跑。继续验证其余项目，保留已有 Python、Conda、CUDA、PyTorch、Node 和项目依赖。
5. 没有订阅也完成其余配置。交互导入使用 `bash ~/proxy_import.sh`，由用户在隐藏提示中粘贴 HTTPS 订阅链接。远端会话没有控制终端时，用 `ssh -tt <别名> 'bash ~/proxy_import.sh'`。已有私有输入文件时用 `bash ~/proxy_import.sh --stdin < 私有文件`。Mihomo 通过文件型 provider 更新订阅，并在核心校验通过后提交变更。
6. 官方入口失败时，先测试可用直连或用户已有代理。Claude Code 的 CDN 元数据在远端不可达时，可在本机准备签名清单，经 SSH 传输并用 `--claude-release-dir` 续装。需要核对签名、适配架构或使用其他官方渠道时，读 [上游资料](references/upstream.md)。已接通 SSH 但 VS Code 仍卡顿时，按 [Remote-SSH 排查](references/operations.md#vs-code-remote-ssh-排查) 确认下载或扩展安装阶段。
7. 另开 SSH 登录 Shell，并测试 Bash 交互 Shell：编码、`command -v`、`codex --version`、`claude --version`、全部代理函数、`proxy_status`、`quick_server_mirrors check`。若默认 Shell 是 Zsh，同时验证 Zsh。Fish 等 Shell 不要直接 source POSIX 脚本：为其使用原生语法增加等价适配并验证，或明确报告目前 Bash 可用、默认 Shell 适配未完成。有订阅时执行 `proxy_test` 和 `proxy_ip`，分别验证代理环境变量开启/关闭；不要登录 AI 账号或做付费 API 调用。
8. 只清理本次创建的本机下载和远端临时目录。汇报完成项、失败项、服务后端与启动持久性、实际端口、文件位置和常用命令。无订阅时标明代理联网测试待完成，并报告实际做过的远端验证。

## 持久性与边界

- 默认用户级安装。仅在缺少系统基础依赖时使用现有 root 或非交互 sudo。基础配置的授权范围是目标用户的开发环境。变更 SSH 或账号认证需要用户另行授权。
- 受控主配置为 `~/.config/mihomo/quick-server.yaml`，不覆盖用户已有 `config.yaml`。随机 API 密钥、订阅及节点缓存仅用户可读。不会输出原始核心错误、订阅正文或配置；定位问题只能在私有环境查看并脱敏。
- 新 Shell 默认代理关闭。`proxy_on`/`proxy_off` 仅改变当前 Shell，服务启动不等于开启终端代理。`NO_PROXY` 保留用户条目并添加本地、内网及所选镜像域名；Mihomo 同时用 DIRECT 规则保证不支持 CIDR 的客户端也可直连内网。
- 优先保留可用配置。镜像探测不安装包、不改项目锁文件或频道顺序。未知/复杂配置保留并列为待处理；仅官方源故障且可信候选实测可用时写入新用户配置。使用 `quick_server_mirrors official` 只恢复本 Skill 实际管理的配置；不并列添加 `extra-index-url`。
- 无 systemd 的容器使用独立会话的 Python supervisor，提供崩溃重启、PID 身份校验和周期更新。容器销毁或重启后不能承诺自动存活；向用户报告 `proxy_start`，需要随容器启动时将它加入用户已有启动机制。systemd 用户服务未开启 linger 时也不能承诺退出最后会话后常驻，不自行启用 linger。
