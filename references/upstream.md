# 发布渠道与回退

实施时核对当前官方版本与接口，不将创建时版本硬编码为“最新版”。

- Codex：[官方仓库与独立安装](https://github.com/openai/codex)、[官方安装脚本](https://github.com/openai/codex/blob/main/scripts/install/install.sh)。首选 `https://chatgpt.com/codex/install.sh`，备用同一仓库 raw 脚本；官方安装器提供 OpenAI releases 与 GitHub Releases 回退。
- Claude Code 先使用官方安装器的稳定通道。安装入口不可达时使用稳定版清单和官方二进制。若二进制 CDN 不可达，可从官方 npm 平台包提取同版本的原生二进制，校验 npm 包的 SHA-512 和签名清单中的二进制 SHA-256。该路径无需安装 Node.js。签名密钥轮换时核对 [Anthropic 签名文档](https://code.claude.com/docs/en/setup#verify-the-manifest-signature) 与 [官方 npm 安装说明](https://code.claude.com/docs/en/setup#install-with-npm)。
- CC Switch CLI 通过项目 GitHub 稳定发布获取 x64 或 arm64 的静态 musl 包。校验 GitHub 发布元数据中的 SHA-256，缺失时读取同版本的 `checksums.txt`。解出单个常规文件并通过版本检查后安装。远端下载失败时，可在可用代理准备好后重新运行部署。 [CC Switch CLI 安装说明](https://github.com/SaladDay/cc-switch-cli/blob/main/README_ZH.md#安装) · [官方发布](https://github.com/SaladDay/cc-switch-cli/releases)
- Mihomo：[官方 Releases](https://github.com/MetaCubeX/mihomo/releases)、[架构命名说明](https://github.com/MetaCubeX/mihomo/wiki/FAQ)、[provider 配置](https://wiki.metacubex.one/en/config/proxy-providers/)、[YAML/URI/Base64 内容](https://wiki.metacubex.one/en/config/proxy-providers/content/)、[REST API](https://wiki.metacubex.one/en/api/)。x86_64 优先 v1/compatible 构建以兼容较老 GPU 主机 CPU。
- 国内镜像：[TUNA PyPI](https://mirrors.tuna.tsinghua.edu.cn/help/pypi/)、[TUNA Conda](https://mirrors.tuna.tsinghua.edu.cn/help/anaconda/)、[USTC Ubuntu](https://mirrors.ustc.edu.cn/help/ubuntu.html)、[USTC Debian](https://mirrors.ustc.edu.cn/help/debian.html)、[npmmirror 维护方 cnpm](https://github.com/cnpm/binary-mirror-config)。具体仓库/架构/发行版必须实测；不把不存在的 Conda channel 替换为其他 channel。
- Hugging Face 公开下载可使用 AutoDL 文档列出的公开镜像。Quick Server 将该端点限制在单次匿名 `hf download` 进程。 [AutoDL 学术资源加速](https://www.autodl.com/docs/network_turbo/) · [Hugging Face 令牌环境变量](https://huggingface.co/docs/huggingface_hub/package_reference/environment_variables)
- 配置优先级：[uv](https://docs.astral.sh/uv/concepts/configuration-files/)、[pip](https://pip.pypa.io/en/stable/topics/configuration/)、[npm](https://docs.npmjs.com/cli/configuring-npm/npmrc)、[Hugging Face](https://huggingface.co/docs/huggingface_hub/package_reference/environment_variables)。

## 中转与清理

1. 逐个文件判断。优先复用服务器上已校验的文件，在服务器尝试官方源、适用的可信镜像和已有可用代理。单个地址失败或本机网速更快都不足以改用本机。校验失败时停止使用该文件并核对来源。
2. 远端渠道都失败或超时后，只中转缺少的文件。若仅缺清单或签名，补齐后继续让服务器下载大包。按服务器架构选包，在远端私有临时目录校验官方摘要或签名后再安装。
3. 本机优先用下载进程的二进制标准输出直接接入 `ssh -T` 的标准输入，检查两个进程的退出码。在 Windows 上可用 Python `subprocess` 的字节管道，避免 PowerShell 文本管道转换二进制内容。远端先写临时文件，传输不完整时不可执行。
4. 确实需要 SCP 时，在本机使用本次专用的私有临时目录。用 `finally` 或等效机制处理成功、失败和取消，清理本次创建的安装包、脚本、清单、缓存和半成品，核实两端临时目录已清除。异常中断后先核对遗留路径，不清空共享缓存或删除已有文件。若清理失败，明确报告残留路径。

## agy 下载回退

优先使用 [Google Antigravity CLI 官方安装脚本](https://antigravity.google/cli/install.sh)。脚本按 Linux 架构选择版本，要求 glibc。Quick Server 对每条网络路径的安装过程限时 180 秒。失败时查看报告的 `agy` 项，其他 CLI 的安装结果会保留。

若安装器超时，先在服务器按清单重试，可用时尝试断点续传、可信镜像或已有代理。仍无法取得文件时按[中转与清理](#中转与清理)处理。

1. 从当前官方脚本读取 `DOWNLOAD_BASE_URL`。在服务器获取该地址下的 `/manifests/linux_amd64.json`（x86_64）或 `/manifests/linux_arm64.json`（aarch64），保留清单中的 `version`、`url`、`sha512`。
2. 在服务器用清单的 HTTPS 地址下载原始包。无论通过哪个渠道取得，都在远端用 `sha512sum` 与官方清单比对。校验不符时停止，重新核对发布版本。
3. 对 `.tar.gz` 包仅解出 `antigravity` 普通文件，单文件发布则直接使用已校验的二进制。加执行权限，核对 `--version` 和清单版本。目标不存在时将其安装为 `~/.local/bin/agy`，运行 `agy install --dir "$HOME/.local/bin"`，跳过登录。
4. 重跑 `bootstrap.sh` 复用已安装的版本并刷新报告。在新 SSH 终端运行 `agy --version`，清理本次中转文件。

## Claude Code 签名清单回退

在远端私有临时目录准备以下文件。先取稳定版号，再按版本获取元数据。使用完整 HTTPS URL，保持签名清单和签名文件的原始字节。服务器无法取得的文件按[中转与清理](#中转与清理)处理。

| 远端文件名 | 官方来源 |
| --- | --- |
| `version.txt` | `https://downloads.claude.ai/claude-code-releases/stable` |
| `manifest.json` | `https://downloads.claude.ai/claude-code-releases/<版本>/manifest.json` |
| `manifest.json.sig` | `https://downloads.claude.ai/claude-code-releases/<版本>/manifest.json.sig` |
| `claude-code.asc` | `https://downloads.claude.ai/keys/claude-code.asc` |
| `claude`（可选） | `https://downloads.claude.ai/claude-code-releases/<版本>/<目标平台>/claude` |

目标平台按远端确定，包括 `linux-x64`、`linux-arm64` 及其 `-musl` 变体。先用前四个文件运行下方命令，让服务器从官方 CDN、npm 或 npmmirror 获取对应版本。远端下载渠道都失败后，才中转可选的 `claude` 二进制并重跑。安装器在临时 GPG keyring 中校验 Anthropic 签名，再用清单校验二进制。安装后验证 `claude --version`。

在远端运行以下命令。

```bash
bash /path/to/staging/scripts/bootstrap.sh --claude-release-dir /path/to/staging/claude-release
```

回退安装将已验证的稳定版放入 `~/.local/share/claude/versions/`，并在 `~/.local/bin/claude` 建立启动链接。后续更新沿用 Claude Code 的更新设置。
