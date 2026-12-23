# 运行与排查

## SSH 认证排查

- 用 `ssh -T -o BatchMode=yes <别名> true` 验证免密登录。公钥被拒时，用 `ssh -v` 看实际选中的身份，核对 `.pub` 指纹、远端 `AuthorizedKeysFile` 的属主和权限。
- 仅有密码时，使用可见的 OpenSSH 交互终端让用户输入。Windows 会话复用不可用时，复用一条已认证会话或恢复公钥登录后继续。
- 得到公钥配置授权后追加用户提供的公钥，并从禁用密码的新会话验收。AutoDL 也可在控制台设置密钥登录。 [AutoDL SSH](https://api.autodl.com/docs/ssh/)

## VS Code Remote-SSH 排查

查看本机 **输出 → Remote - SSH**，记录版本提交号、目标架构和日志所在阶段。优先复用服务器上该提交的已安装版本。缺少组件时先让服务器下载，远端可用渠道都失败后才考虑 `remote.SSH.localServerDownload`，并按[中转与清理](upstream.md#中转与清理)核对本次临时包。 [Remote-SSH 官方文档](https://code.visualstudio.com/docs/remote/ssh) · [Exec Server 排查](https://github.com/microsoft/vscode-remote-release/wiki/Remote-SSH-troubleshooting)

日志出现 `Found running server` 后停在 `Installing extensions...` 时，检查 `remote.SSH.defaultExtensions`、远端扩展宿主及目标机能否下载扩展。修改范围以当前主机为准。 [自动安装扩展](https://code.visualstudio.com/docs/remote/ssh#_always-installed-extensions)

## 代理出口排查

按请求路径找失败阶段。

1. **导入**。文件可用 `--file` 或 `--stdin`，手动输入用 `ssh -tt`。HTTP 状态是订阅网站的响应。HTTP 成功之后，核心校验失败需要检查响应是否真的包含受支持的节点。
2. **核心和节点**。读 `proxy_status` 和 `proxy_current`，再从目标机运行 `proxy_test`、`proxy_ip`。测速走 provider 的逐节点健康检查接口。订阅信息标签在两组选择器和测速里排除。
3. **入口网络**。发生 TCP 连接超时时，比较目标机和本机到同一入口地址和端口的结果，再用已知可达的同端口服务作对照。仅凭超时无法区分目的端丢包、中间路由和回程问题。有必要时记录本机接口的 SYN、重试和回包，报告实际观测，保留凭据和原始订阅内容在目标机。
4. **临时本机转发**。本机 HTTP 代理可用时，下面的例子把本机 `7980` 转发到服务器回环端口 `17890`。这种方式依赖本机代理和 SSH 会话。

~~~bash
# 本机执行，端口和别名按实际情况替换
ssh -NT -o ExitOnForwardFailure=yes -R 127.0.0.1:17890:127.0.0.1:7980 gpu-dev

# 远端执行
proxy_on --relay 17890
proxy_ip
~~~

只需访问 GitHub 或 Hugging Face 时，可以按平台说明实测 `source /etc/network_turbo` 的独立下载路径。 [AutoDL 学术资源加速](https://api.autodl.com/docs/network_turbo/)

## Codex 后台排查

1. 查看 `codex login status`。如有失败，读取 `codex-login.log` 或相关 app-server 日志，只提取状态码与阶段。区分浏览器授权、设备码申请、换令牌和已登录 API 请求。
2. 用同一目标机对照直连和实际 Mihomo 出口。应用端 HTTP 403 需结合 OpenAI 返回的错误类型判断。没有认证参数的探针可验证连通性与地区检查，真实登录和登录后的请求需要分别验收。 [OpenAI 支持地区](https://help.openai.com/en/articles/7947663-chatgpt-and-openai-api-supported-countries-and-territories)
3. `proxy_codex apply` 同步 Codex 专用 `.env`。若旧共享后台没有代理，先确认没有活动任务，再执行 `proxy_codex restart`。从新 SSH 终端实测普通 `codex`，已登录时可用 Codex 的只读账户接口检查后台出网。无共享后台的临时诊断可用 `proxy_on && codex --no-daemon`。 [Codex 认证](https://learn.chatgpt.com/docs/auth) · [后台和命令行](https://learn.chatgpt.com/docs/cli/reference)

## 验证

在 Linux 仓库根目录运行以下验证命令。

~~~bash
python3 -m unittest discover -s tests -v
bash tests/test_proxy_shell.sh
bash -n scripts/bootstrap.sh
bash -n scripts/proxy.sh
~~~

在目标 Linux 服务器将 `MIHOMO_TEST_BINARY` 指向已安装的官方核心，可验证真实 provider 解析、节点测速、事务回滚和订阅清理。服务器部署和验收不运行 Windows 专用的 `tests/download_mihomo.py`，以免在本机留下测试程序。

部署后从新的 SSH 和目标默认 Shell 核对 `codex --version`、`claude --version`、`agy --version`、`cc-switch --version`、`proxy_status` 和 `quick_server_mirrors check`。有订阅时加测 `proxy_ip`，修复 Codex 时加测普通 `codex` 的真实启动。
