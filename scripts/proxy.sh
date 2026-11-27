# Source from Bash/Zsh. No credentials are stored in this file.
_qs_python() { command "${QUICK_SERVER_PYTHON:-python3}" "$HOME/.local/share/quick-server/scripts/proxyctl.py" "$@"; }
proxy_on() {
    local port bypass all
    if [ "$#" -eq 0 ]; then
        _qs_python ready || return
        port=$(_qs_python port) || return
        all="socks5h://127.0.0.1:$port"
    elif [ "$#" -eq 2 ] && [ "$1" = '--relay' ]; then
        case "$2" in
            ''|*[!0-9]*) printf '%s\n' '用法：proxy_on --relay <SSH 转发端口>' >&2; return 2 ;;
        esac
        _qs_python ready --relay "$2" || return
        port=$2
        all="http://127.0.0.1:$port"
    else
        printf '%s\n' '用法：proxy_on [--relay <SSH 转发端口>]' >&2
        return 2
    fi
    bypass=$(_qs_python bypass) || return
    export http_proxy="http://127.0.0.1:$port" https_proxy="http://127.0.0.1:$port"
    export HTTP_PROXY="$http_proxy" HTTPS_PROXY="$https_proxy"
    export all_proxy="$all" ALL_PROXY="$all"
    export ftp_proxy="$http_proxy" FTP_PROXY="$http_proxy"
    export no_proxy="$bypass" NO_PROXY="$bypass"
    if [ "$#" -eq 2 ]; then
        export QUICK_SERVER_RELAY_PORT="$port"
    else
        unset QUICK_SERVER_RELAY_PORT
    fi
    printf '当前终端代理已开启（127.0.0.1:%s）。运行 proxy_ip 可验证出口。\n' "$port"
}
_qs_clear_proxy() {
    unset http_proxy https_proxy all_proxy ftp_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY FTP_PROXY QUICK_SERVER_RELAY_PORT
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
proxy_clear() { _qs_python clear "$@"; }
proxy_codex() { _qs_python codex "$@"; }
proxy_nodes() { _qs_python nodes; }
proxy_current() { _qs_python current; }
proxy_select() { _qs_python select "$@"; }
proxy_auto() { _qs_python auto; }
proxy_test() { _qs_python test; }
proxy_ip() {
    if [ -n "${QUICK_SERVER_RELAY_PORT:-}" ]; then
        _qs_python ip --relay "$QUICK_SERVER_RELAY_PORT"
    else
        _qs_python ip
    fi
}
quick_server_mirrors() { command "${QUICK_SERVER_PYTHON:-python3}" "$HOME/.local/share/quick-server/scripts/mirrors.py" "${1:-check}"; }
quick_server_hf_download() {
    command "${QUICK_SERVER_PYTHON:-python3}" "$HOME/.local/share/quick-server/scripts/mirrors.py" hf-download "$@"
}
# Each new shell starts direct; re-sourcing in the same shell keeps its state.
if [ "${_QUICK_SERVER_SHELL_PID:-}" != "$$" ]; then
    _qs_clear_proxy
    _QUICK_SERVER_SHELL_PID=$$
fi
