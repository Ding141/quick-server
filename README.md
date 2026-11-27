# Quick Server

Quick Server 是一个 Codex 技能，用于通过 SSH 初始化 AutoDL 等 Linux 服务器的 AI 开发环境。它安装 Codex CLI、Claude Code 和用户级 Mihomo，配置 UTF-8 和 Bash/Zsh 命令，并按服务器的网络情况检查软件源。

## 安装到 Codex

在 Codex 中发送以下请求。

```text
用 $skill-installer 从 https://github.com/Ding141/quick-server 安装仓库根目录的 quick-server 技能。
```

也可以手动把完整仓库放到 `~/.agents/skills/quick-server`。`SKILL.md` 应位于该目录的根部，旁边保留 `scripts/` 和 `references/`。安装后在下一轮对话中调用。 [Codex 技能目录说明](https://developers.openai.com/api/reference/cli#use-the-cli-from-a-coding-agent)

## 配置一台服务器

先在本机配置好 OpenSSH 别名。将示例中的 `gpu-dev` 换成实际别名。

```bash
ssh -T -o BatchMode=yes gpu-dev true
```

在 Codex 中发出配置请求。

```text
$quick-server 通过 SSH 连接 gpu-dev，安装并验证 Linux AI 开发环境。
```

如果仓库已经在目标 Linux 上，也可以在仓库根目录手动运行。

```bash
bash scripts/bootstrap.sh
```

安装结束后，新开一个远端 Bash 或 Zsh 确认 `codex --version`、`claude --version` 和 `proxy_status`。退出码 `2` 表示有项目待修复，详细结果在 `~/.config/quick-server/report.json`。Mihomo 可以在还没有订阅时启动，导入后再验证代理联网。

## 导入订阅

在服务器的交互终端运行。出现隐藏输入提示后，粘贴 HTTPS 订阅链接或 Clash 导入链接并回车。链接只在该提示中输入。

```bash
bash ~/proxy_import.sh
```

若当前会话没有交互终端，从本机为这条 SSH 命令分配一个终端。

```bash
ssh -tt gpu-dev 'bash ~/proxy_import.sh'
```

已有权限为 `0600` 的输入文件时，可以使用 `bash ~/proxy_import.sh --stdin < /path/to/private-subscription.txt`。用完清理输入文件。导入后在要使用代理的远端终端验证。

```bash
proxy_status
proxy_on
proxy_ip
```

## 命令速查

### 节点和订阅

| 命令 | 用法 |
| --- | --- |
| `proxy_help` | 在终端显示命令速查。 |
| `proxy_status` | 查看服务、实际监听端口、当前终端开关、订阅信息和当前节点。 |
| `proxy_sub` | 查看订阅来源、指纹、更新时间和核心当前可见的套餐提示。 |
| `proxy_update` | 立即刷新现有订阅。校验失败时沿用旧订阅。 |
| `proxy_nodes` | 按订阅顺序列出可选节点和编号。 |
| `proxy_select` | 打开编号菜单，输入 `0` 切回自动选择，直接回车取消。 |
| `proxy_select 3` | 按当前 `proxy_nodes` 列表的编号切换节点。订阅刷新后编号可能变化。 |
| `proxy_select '香港01'` | 按节点原名切换。节点名带空格时用引号包住。 |
| `proxy_auto` | 让 Mihomo 按节点健康检查结果自动选择。 |
| `proxy_current` | 查看实际选中的节点及手动或自动模式。 |
| `proxy_test` | 在隔离的 Mihomo 核心中测试可选节点，按延迟排序，不改变当前选中的节点。 |
| `proxy_ip` | 显式通过 Mihomo 访问出口查询服务，验证实际代理出口。 |

带有「剩余流量」「下次重置」「套餐到期」等已识别标签的条目显示在订阅状态里。可选列表、手动选择、自动组和手动测速使用经筛选后的节点。节点名按原始文字显示。

`proxy_current` 显示选择结果。要确认该节点从服务器能联网，请运行 `proxy_test` 或 `proxy_ip`。

### 终端和服务

| 命令 | 用法 |
| --- | --- |
| `proxy_on` | 为当前终端设置代理环境变量。 |
| `proxy_on --relay 17890` | 当前终端改用已建立的 SSH 反向转发。 |
| `proxy_off` | 清除当前终端的代理环境变量，保留 `NO_PROXY`。 |
| `proxy_start` | 启动用户级服务并等待本机 API 就绪。 |
| `proxy_stop` | 停止用户级服务。 |
| `proxy_restart` | 重启用户级服务。 |

新终端默认直连。服务运行后，在想走代理的终端执行 `proxy_on`，程序也需要支持代理环境变量。AutoDL 容器重启后可运行 `proxy_start`。

### 软件源

| 命令 | 用法 |
| --- | --- |
| `quick_server_mirrors` 或 `quick_server_mirrors check` | 探测端点并更新检查结果。 |
| `quick_server_mirrors apply` | 按实测结果应用镜像策略，保留已有自定义配置。 |
| `quick_server_mirrors official` | 撤销 Quick Server 创建且未被修改的镜像配置。 |
| `quick_server_hf_download openai-community/gpt2 config.json` | 从已验证的 Hugging Face 公开端点匿名下载，使用当前环境里的 `hf`。 |

每次配置服务器都会应用并检查 pip、uv、Conda、npm、APT 和 Hugging Face 软件源。pip 和 uv 会用真实包索引探测 PyPI、清华、中科大等已知公共源。Conda 检查现有频道在目标平台和 `noarch` 上的索引。Hugging Face 的公开下载入口使用单次匿名调用，官方登录和私有仓库仍走原有端点。

## 安装与运行原理

1. **SSH 部署**。Codex 复用目标别名和主机密钥校验，在远端创建私有临时目录并上传脚本。`bootstrap.sh` 优先复用兼容的 Python 3，包括非登录 SSH 环境可能找不到的 Miniconda，再按需补齐系统基础工具。
2. **固定入口**。`scripts/setup.py` 配置用户级 Bash/Zsh 入口和工具路径。`scripts/proxy.sh` 提供终端函数，`scripts/proxyctl.py` 管理节点、订阅、配置事务和后台服务。更新时重新运行技能或 `bootstrap.sh`，这些入口会按仓库版本更新。
3. **官方发布物**。Codex、Claude Code 和 Mihomo 使用各自的官方分发渠道。Claude Code 回退可以校验 Anthropic 签名清单及匹配平台的原生二进制，也支持[从可联网的本机准备发布文件](references/upstream.md#claude-code-签名清单回退)。
4. **用户级代理**。Mihomo 将订阅加载为文件型 provider。脚本先用隔离核心检查订阅，再提交配置并重载。管理 API 和代理都只监听 `127.0.0.1`，端口优先选择 `9090` 和 `7890`，占用时另选。容器环境通常由 supervisor 管理，可用的 systemd 用户会话则使用用户服务。
5. **网络探测**。安装器测量官方源和受支持镜像的可达性。现有自定义配置优先保留，配置记录和检查结果写入用户目录。

| 远端位置 | 内容 |
| --- | --- |
| `~/.local/bin/` | Codex、Claude Code 和受管 Mihomo 二进制。 |
| `~/.local/share/quick-server/scripts/` | 固定的 Python 运行时脚本和 Shell 函数源码。 |
| `~/.config/quick-server/` | Shell 环境、安装报告、镜像结果和受管文件记录。 |
| `~/.config/mihomo/quick-server.yaml` | 受管 Mihomo 主配置。 |
| `~/.config/mihomo/quick-server/` | 私有订阅、provider、配置恢复和服务状态。 |

## 常见问题

- **SSH 公钥被拒绝**。核对本机别名实际使用的公钥，再查远端账号的授权文件和权限。AutoDL 可在控制台的「容器实例 → 设置密钥登录」粘贴完整 `.pub` 内容。私钥留在本机。 [SSH 认证排查](references/operations.md#ssh-认证排查) · [AutoDL 官方文档](https://api.autodl.com/docs/ssh/)
- **VS Code 正在下载服务器**。在「输出 → Remote - SSH」确认当前下载的是启动器还是完整服务端，以及实际下载位置。启用 Exec Server 时可能先从本机传启动器，再由远端下载完整包。已安装的同版本包通常可在 `~/.vscode-server` 复用。 [Microsoft Remote-SSH 文档](https://code.visualstudio.com/docs/remote/ssh)
- **SSH 已连接，但 VS Code 一直正在打开远程**。若日志在 `Installing extensions...` 停住，检查 `remote.SSH.defaultExtensions` 中的自动安装清单和远端已安装项。确认设置影响范围后，可暂停该清单并用新连接验证。 [Remote-SSH 排查](references/operations.md#vs-code-remote-ssh-排查)
- **Claude Code 下载失败**。执行阶段仍会继续验证其他工具，可用签名发布文件续装。 [Claude Code 回退](references/upstream.md#claude-code-签名清单回退)
- **Mihomo 在运行，但 `proxy_ip` 失败**。先检查订阅节点能否从服务器建立 TCP 连接。若仅本机 Clash 可用，可以将本机 HTTP 代理转发到远端回环地址。 [代理出口排查](references/operations.md#代理出口排查)

代码验证见 [运行与维护](references/operations.md#验证与限制)。
