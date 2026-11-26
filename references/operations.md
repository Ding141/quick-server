# 运行与维护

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
| `~/proxy_import.sh` | 隐藏输入交互导入订阅 |
| `~/.config/systemd/user/quick-server-proxy.service` | 可用时创建的用户服务 |

文件修改前创建带时间戳的 `.bak.*`，权限 0600；含订阅的备份同样保密，不上传 Git。只管理有所有权标记的文件；用户修改受控主配置后停止自动覆盖并报告。可以审阅和合并差异后重跑。

## 命令

`proxy_on` / `proxy_off` 修改当前终端的大小写 HTTP、HTTPS、ALL、FTP 代理变量，保留并合并大小写 NO_PROXY。重新 source 不会自动启用代理。新 Bash/Zsh 会话清除继承的代理变量。

`proxy_start` / `proxy_stop` / `proxy_restart` 管理当前用户的服务；重复启动不产生重复实例。核心异常退出后由 supervisor 重试。连续启动失败有次数限制；失败原因只以类别报告，不输出可能携带凭据的核心日志。

`proxy_status` 显示服务、端口、当前 Shell 开关、脱敏订阅和选择链；`proxy_sub` 仅显示订阅主机和指纹；`proxy_update` 立即刷新。后台每 6 小时更新，失败保留旧节点，后续周期重试。`proxy_select '节点名'` 手动选择；不带参数交互选择；`proxy_auto` 选择自动组。`proxy_nodes` 查看名称；`proxy_current` 递归显示选择组到实际节点的链，DIRECT/REJECT 也明确显示。

`proxy_test` 在隔离临时核心中最多 8 个并发测试节点，按延迟排序，超时/失败置底，不写生产服务的延迟历史或选择器。`proxy_ip` 明确通过本地代理访问出口查询服务，有官方/公开服务回退；无订阅时拒绝把 DIRECT 出口当作代理验收。

`quick_server_mirrors check` 探测实际保存的端点；`quick_server_mirrors official` 仅撤销未被用户改动的受控镜像文件，恢复官方默认。既有配置中的身份信息不打印。Hugging Face 没有内置未经确认的第三方镜像：官方直连失败时使用用户主动开启的代理，保留已有自定义端点，不把访问令牌发送给新增第三方。

## 验证与限制

本地开发测试：`python -m unittest discover -s tests -v`；Bash 语法：`bash -n scripts/bootstrap.sh scripts/proxy.sh`。可设置 `MIHOMO_TEST_BINARY` 为本地官方核心路径，运行真实 provider 解析、临时端口、错误订阅回滚与 API 集成测试。Linux 专有的 systemd、`/proc`、权限和 Shell 登录行为需在实际目标或隔离 Linux 环境验证。

端口从 7890/9090 向上搜索空闲端口。若启动时发生竞争则重试选端口并更新受控配置；用户改过主配置时停止。代理和 API 仅监听 localhost，不开放 LAN 或 TUN。API 请求由 Python 内部带 Authorization，不把密钥交给 curl 参数或环境变量。

首次安装应在家目录有足够空间（建议 1 GiB）时进行。官方 CLI 安装脚本下载后执行，固定使用稳定通道；下载/安装错误输出不自动公开。架构不受官方支持时记录并继续，不安装来源不明的兼容包。
