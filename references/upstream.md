# 上游依据

实施时核对当前官方版本与接口，不将创建时版本硬编码为“最新版”。

- Codex：[官方仓库与独立安装](https://github.com/openai/codex)、[官方安装脚本](https://github.com/openai/codex/blob/main/scripts/install/install.sh)。首选 `https://chatgpt.com/codex/install.sh`，备用同一仓库 raw 脚本；官方安装器提供 OpenAI releases 与 GitHub Releases 回退。
- Claude Code：[官方 Linux / Alpine 安装与系统要求、签名清单](https://code.claude.com/docs/en/setup)。使用 `https://claude.ai/install.sh`，稳定通道；入口不可达时回退到官方 `https://downloads.claude.ai/claude-code-releases` 的 stable 版本和 manifest，校验二进制摘要；有 GPG 时隔离 keyring 校验官方签名，清单要求签名而缺少 GPG 时明确失败，不跳过校验。签名密钥轮换时先核对上述官方文档。
- Mihomo：[官方 Releases](https://github.com/MetaCubeX/mihomo/releases)、[架构命名说明](https://github.com/MetaCubeX/mihomo/wiki/FAQ)、[provider 配置](https://wiki.metacubex.one/en/config/proxy-providers/)、[YAML/URI/Base64 内容](https://wiki.metacubex.one/en/config/proxy-providers/content/)、[REST API](https://wiki.metacubex.one/en/api/)。x86_64 优先 v1/compatible 构建以兼容较老 GPU 主机 CPU。
- 国内镜像：[TUNA PyPI](https://mirrors.tuna.tsinghua.edu.cn/help/pypi/)、[TUNA Conda](https://mirrors.tuna.tsinghua.edu.cn/help/anaconda/)、[USTC Ubuntu](https://mirrors.ustc.edu.cn/help/ubuntu.html)、[USTC Debian](https://mirrors.ustc.edu.cn/help/debian.html)、[npmmirror 维护方 cnpm](https://github.com/cnpm/binary-mirror-config)。具体仓库/架构/发行版必须实测；不把不存在的 Conda channel 替换为其他 channel。
- 配置优先级：[uv](https://docs.astral.sh/uv/concepts/configuration-files/)、[pip](https://pip.pypa.io/en/stable/topics/configuration/)、[npm](https://docs.npmjs.com/cli/configuring-npm/npmrc)、[Hugging Face](https://huggingface.co/docs/huggingface_hub/package_reference/environment_variables)。
