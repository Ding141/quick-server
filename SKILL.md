---
name: quick-server
description: 通过 SSH 配置和维护用户指定的 AutoDL 或 Linux AI 开发服务器。安装 Codex、Claude Code、Google Antigravity CLI（agy）、CC Switch CLI 和 Mihomo，处理订阅与 Codex 代理，应用并验证常用软件源。
---

# Quick Server

通过已授权的 SSH 会话完成实际部署或维护，并核对指定服务器上的结果。所有 CLI 都在远端安装，默认只检查版本，不发起账号登录。

**下载顺序。** 先让目标服务器从官方源、可信镜像或已有可用代理自行下载。只有这些可用路径都失败或超时后，才按[中转与清理](references/upstream.md#中转与清理)传输缺少的文件。Windows、macOS 和 Linux 本机都不安装、解包或运行服务器软件。优先通过 SSH 流式传输，成功、失败或取消时都要清理并核对本次产生的临时文件。

1. **连接。** 用用户给出的 SSH 别名或连接参数，以 `ssh -T -o BatchMode=yes <别名> true` 核对公钥登录和目标。需要输密码、修复公钥、排查 VS Code 时，读 [运行与排查](references/operations.md)。账号认证的修改需由用户授权。
2. **部署。** 上传 `scripts/` 到远端用户的私有临时目录，运行 `bash <临时目录>/scripts/bootstrap.sh`。脚本复用兼容的 Python 和已安装工具，依次配置 Shell、Mihomo、软件源及 CLI。每次部署都应用并验证 pip、uv、Conda、npm、APT 和 Hugging Face。退出码 `2` 时读 `~/.config/quick-server/report.json`，重试失败项。官方下载安装失败时查 [发布渠道与回退](references/upstream.md)。
3. **订阅与代理。** 在已部署服务器上使用 [README 的命令](README.md#代理与诊断命令)。用户提供私有文件时运行 `bash ~/proxy_import.sh --file <文件>`。需要粘贴时给已认证 SSH 分配 TTY。订阅 URL、下载内容、令牌和原始核心日志留在私有环境。只有用户明确要求清空时才运行 `proxy_clear --yes`。
4. **验收。** 仅维护现有环境时也运行 `quick_server_mirrors apply`。从新 SSH Shell 检查本次配置或修复的入口。Mihomo 就绪以 `proxy_status` 为准，代理联网用 `proxy_ip` 或目标站点加以确认。已启用代理但 Codex 登录或请求仍返回 403 时，按 [Codex 后台排查](references/operations.md#codex-后台排查) 检查真实进程与请求。按请求范围报告实际可用项；订阅缺失时标明代理出口待验证。只清理本次创建的临时目录。

代理普通开关按终端生效。导入成功时，运行时另外为 Codex 写入它自己读取的代理配置。共享后台重启会影响现有会话，先确认后台空闲，再使用 `proxy_codex restart`。Mihomo 和管理 API 绑定回环地址；AutoDL 容器重启后通过 `proxy_start` 恢复服务。
