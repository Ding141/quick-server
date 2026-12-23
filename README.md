# Quick Server

Quick Server 通过 SSH 配置 AutoDL 等 Linux 服务器的 AI 开发环境。它安装 Codex CLI、Claude Code、Google Antigravity CLI（`agy`）、CC Switch CLI 和用户级 Mihomo，配置 UTF-8，并在每次部署时应用、验证常用软件源。已有可运行的工具会继续使用。

## 安装技能

在 Codex 中发送下面的请求。

~~~text
用 $skill-installer 从 https://github.com/Ding141/quick-server 安装仓库根目录的 quick-server 技能。
~~~

手动安装时，把仓库放到 `~/.agents/skills/quick-server`，保留根目录的 `SKILL.md`、`scripts/` 和 `references/`。 [Codex 技能目录](https://learn.chatgpt.com/docs/build-skills#where-codex-loads-local-skills)

## 配置服务器

在本机用已有 SSH 别名验证公钥登录。

~~~bash
ssh -T -o BatchMode=yes gpu-dev true
~~~

随后在 Codex 里发出配置请求。用你的真实 SSH 别名替换 `gpu-dev`。

~~~text
$quick-server 通过 SSH 连接 gpu-dev，配置并验证 Linux AI 开发环境。
~~~

仓库已经在服务器上时，可在仓库根目录运行 `bash scripts/bootstrap.sh`。重跑会重新应用并检查软件源。退出码 `2` 表示有项目待处理，结果记录在服务器的 `~/.config/quick-server/report.json`。

软件优先由目标服务器通过官方源、可信镜像或已有代理下载。远端可用渠道都失败后，才由本机中转缺少的文件。中转优先使用 SSH 二进制流，本机不安装服务器软件，也不保留中转包。[中转与清理](references/upstream.md#中转与清理)

新开远端终端验证以下入口。

~~~bash
codex --version
claude --version
agy --version
cc-switch --version
proxy_status
quick_server_mirrors check
~~~

Google Antigravity CLI 使用 [Google 官方安装器](https://antigravity.google/docs/getting-started/?tab=cli)，通过版本检查后安装到服务器的 `~/.local/bin/agy`。部署不会发起账号登录。若远端安装失败，可按 [agy 下载回退](references/upstream.md#agy-下载回退) 处理。

CC Switch CLI 默认下载适合服务器架构的官方 Linux musl 发布包，核对 SHA-256 后安装到 `~/.local/bin/cc-switch`。运行 `cc-switch` 打开交互界面，账号与供应商设置可在里面管理。 [CC Switch CLI 中文文档](https://github.com/SaladDay/cc-switch-cli/blob/main/README_ZH.md)

## 导入订阅

在 **AutoDL 终端**运行 `bash ~/proxy_import.sh`，按隐藏输入提示粘贴 HTTPS 订阅链接或 Clash 导入链接。

SSH 或编辑器终端提示需要交互终端时，用下面的本机命令连接。

~~~bash
ssh -tt gpu-dev 'bash ~/proxy_import.sh'
~~~

链接已保存在服务器时，可用下面任一入口。`--file` 支持单条链接、Markdown 链接或尖括号自动链接，`--stdin` 读取一行。

~~~bash
bash ~/proxy_import.sh --file ~/sub.md
bash ~/proxy_import.sh --stdin < ~/subscription.txt
~~~

用私有权限保存链接文件。导入优先使用 `mihomo` 客户端标识，旧标识仍可作为兼容回退。成功后，先核对状态和实际出口。

~~~bash
proxy_status
proxy_ip
~~~

## 在新终端使用 Codex

导入成功后，Quick Server 会同步 Codex 自己读取的 `~/.codex/.env`。使用自定义 `CODEX_HOME` 时，配置写入该目录的 `.env`。新启动的 Codex 进程可以直接使用服务器的 Mihomo。

~~~bash
codex
~~~

如果共享后台早已启动，等正在运行的任务结束，再执行 `proxy_codex restart`。这会同步配置并通过 Codex 自带命令重启共享后台。`proxy_on` 控制的是当前 Shell，旧后台继续使用它启动时的环境。 [Codex CLI 文档](https://learn.chatgpt.com/docs/cli/reference)

## 代理与诊断命令

| 命令 | 用途 |
| --- | --- |
| `proxy_help` | 查看远端命令速查。 |
| `proxy_status` | 查看服务、实际端口、当前终端、订阅与节点。 |
| `proxy_sub` | 查看脱敏的订阅来源、更新时间和套餐提示。 |
| `proxy_update` | 重新下载现有订阅。下载或校验失败时保留有效配置。 |
| `proxy_clear --yes` | 清理受管订阅、节点文件、备份和更新记录，并重置代理组。 |
| `proxy_nodes` | 按订阅顺序显示节点编号和原名。 |
| `proxy_select` | 打开菜单，输入编号切换，`0` 恢复自动选择，回车取消。 |
| `proxy_select '日本01'` 或 `proxy_select 3` | 按节点原名或当前列表编号选择。 |
| `proxy_auto` | 按节点健康检查结果自动选择。 |
| `proxy_current` | 查看自动或手动模式下的实际节点。 |
| `proxy_test` | 在隔离的 Mihomo 实例测速，按延迟排序。 |
| `proxy_ip` | 通过当前代理路径请求出口地址。 |
| `proxy_on` / `proxy_off` | 打开或关闭当前终端的代理环境变量。 |
| `proxy_on --relay 17890` | 当前终端使用已建立的 SSH 反向转发。 |
| `proxy_start` / `proxy_stop` / `proxy_restart` | 管理服务器上的 Mihomo 后台。 |
| `proxy_codex` 或 `proxy_codex apply` | 同步 Codex 专用代理配置。 |
| `proxy_codex restart` | 同步配置并重启 Codex 共享后台，适用于后台空闲时。 |

节点列表直接显示中文和原名。识别到的「剩余流量」「重置时间」「套餐到期」条目归入订阅状态。新终端的普通 Shell 默认直连，通过 `proxy_on` 为当前终端的其他工具启用代理。

## 软件源

每次用技能配置或维护服务器，都会在目标机应用并验证 **pip、uv、Conda、npm、APT、Hugging Face**。已可用的现有源和自定义配置优先保留，必要时从已验证的替代源中选择。Hugging Face 公开镜像用于单次匿名下载。

| 命令 | 用途 |
| --- | --- |
| `quick_server_mirrors check` | 探测并报告现有软件源。 |
| `quick_server_mirrors apply` | 应用并验证镜像配置。 |
| `quick_server_mirrors official` | 撤销 quick-server 创建且未被用户修改的镜像配置。 |
| `quick_server_hf_download openai-community/gpt2 config.json` | 用当前环境的 `hf` 下载公开文件。 |

## 脚本如何配合

| 入口 | 职责 |
| --- | --- |
| `scripts/bootstrap.sh` / `scripts/setup.py` | 选择目标机 Python，安装缺少的工具，生成 Shell 入口和部署报告。 |
| `scripts/proxy.sh` | 提供用户直接输入的终端命令。 |
| `scripts/proxyctl.py` | 管理 Mihomo、导入与清理订阅、选择节点、测速和验证出口。 |
| `scripts/codex_proxy.py` | 管理 Codex 专用代理配置块，保留其他设置。 |
| `scripts/mirrors.py` | 探测并应用软件源。 |

Mihomo 用文件型 provider 读取订阅节点。导入时先在隔离核心校验，再提交配置并重载。运行时采用 quick-server 管理的规则和 DNS 设置。回环、内网和已验证的镜像走直连，其余流量进入代理组。Mihomo 与管理 API 监听 `127.0.0.1`，首选端口分别为 `7890` 和 `9090`。实际端口以 `proxy_status` 为准。

可用 systemd 用户服务时由它管理 Mihomo，否则由独立 supervisor 管理。AutoDL 实例重启后运行 `proxy_start`。订阅和运行状态在 `~/.config/mihomo/quick-server/`，Shell 入口、报告及镜像记录在 `~/.config/quick-server/`。

## 常见问题

- **导入时 HTTP 403。** 如果报错来自订阅下载，先查看返回的 HTTP 状态和是否换用兼容标识。`proxy_update` 成功表示订阅站可达，再用 `proxy_ip` 单独检验节点。
- **订阅已载入，节点仍全部超时。** 优先确认目标服务器到节点入口的 TCP 连接。同一订阅可能让多个出口共用同一个入口域名，只靠地区名字换节点无法检验另一条入口路径。详见 [代理出口排查](references/operations.md#代理出口排查)。
- **Codex 返回 403。** 检查实际使用的登录请求、代理出口和共享后台的启动环境。详见 [Codex 后台排查](references/operations.md#codex-后台排查)。
- **VS Code 一直下载服务器或打开远程。** 用 Remote-SSH 输出区分下载、上传和扩展安装，按实际阶段处理。详见 [VS Code 排查](references/operations.md#vs-code-remote-ssh-排查)。
- **依赖或 CLI 下载失败。** 参考 [发布渠道与回退](references/upstream.md)，按失败项复跑。维护者可按 [验证步骤](references/operations.md#验证) 运行测试。
