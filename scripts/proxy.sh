# Source from Bash/Zsh. No credentials are stored in this file.
_qs_python() { command "${QUICK_SERVER_PYTHON:-python3}" "$HOME/.local/share/quick-server/scripts/proxyctl.py" "$@"; }
proxy_on() {
    local port bypass
    _qs_python ready || return
    port=$(_qs_python port) || return
    bypass=$(_qs_python bypass) || return
    export http_proxy="http://127.0.0.1:$port" https_proxy="http://127.0.0.1:$port"
    export HTTP_PROXY="$http_proxy" HTTPS_PROXY="$https_proxy"
    export all_proxy="socks5h://127.0.0.1:$port" ALL_PROXY="socks5h://127.0.0.1:$port"
    export ftp_proxy="$http_proxy" FTP_PROXY="$http_proxy"
    export no_proxy="$bypass" NO_PROXY="$bypass"
    printf '当前终端代理已开启（127.0.0.1:%s）。运行 proxy_ip 可验证出口。\n' "$port"
}
_qs_clear_proxy() {
    unset http_proxy https_proxy all_proxy ftp_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY FTP_PROXY
    # NO_PROXY remains useful to other explicit proxies and never enables one.
}
proxy_off() {
    _qs_clear_proxy
    printf '%s\n' '当前终端代理已关闭。'
}
proxy_help() { _qs_python help; }
proxy_start() { _qs_python start; }
proxy_stop() { _qs_python stop; }
proxy_restart() { _qs_python restart; }
proxy_status() { _qs_python status; }
proxy_sub() { _qs_python sub; }
proxy_update() { _qs_python update; }
proxy_nodes() { _qs_python nodes; }
proxy_current() { _qs_python current; }
proxy_select() { _qs_python select "$@"; }
proxy_auto() { _qs_python auto; }
proxy_test() { _qs_python test; }
proxy_ip() { _qs_python ip; }
quick_server_mirrors() { command "${QUICK_SERVER_PYTHON:-python3}" "$HOME/.local/share/quick-server/scripts/mirrors.py" "${1:-check}"; }
# Each new shell starts direct; re-sourcing in the same shell keeps its state.
if [ "${_QUICK_SERVER_SHELL_PID:-}" != "$$" ]; then
    _qs_clear_proxy
    _QUICK_SERVER_SHELL_PID=$$
fi
