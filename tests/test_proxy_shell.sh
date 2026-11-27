#!/usr/bin/env bash
set -eu
source_file=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../scripts" && pwd)/proxy.sh
export http_proxy=http://inherited.invalid:1 HTTPS_PROXY=http://inherited.invalid:2
# shellcheck source=../scripts/proxy.sh
source "$source_file"
test -z "${http_proxy-}${HTTPS_PROXY-}"
for name in proxy_on proxy_off proxy_help proxy_start proxy_stop proxy_restart proxy_status proxy_sub proxy_update proxy_clear proxy_codex proxy_nodes proxy_current proxy_select proxy_auto proxy_test proxy_ip quick_server_mirrors quick_server_hf_download; do
    declare -F "$name" >/dev/null
done
_qs_python() {
    case "$1" in
        ready) return 0 ;;
        ip) printf '%s\n' "$*" ;;
        port) printf '%s\n' 17890 ;;
        bypass) printf '%s\n' 'localhost,127.0.0.1,10.0.0.0/8,mirrors.tuna.tsinghua.edu.cn' ;;
        *) return 1 ;;
    esac
}
proxy_on --relay 17891 >/dev/null
test "$https_proxy" = http://127.0.0.1:17891
test "$all_proxy" = "$https_proxy"
test "$(proxy_ip)" = 'ip --relay 17891'
proxy_off >/dev/null
test "$(proxy_ip)" = 'ip'
proxy_on >/dev/null
test "$http_proxy" = http://127.0.0.1:17890
test "$HTTP_PROXY" = "$http_proxy"
test "$HTTPS_PROXY" = "$https_proxy"
test "$ALL_PROXY" = "$all_proxy"
test "$FTP_PROXY" = "$ftp_proxy"
test "$NO_PROXY" = "$no_proxy"
source "$source_file"
test "$http_proxy" = http://127.0.0.1:17890
bash -c 'source "$1"; test -z "${http_proxy-}${https_proxy-}${HTTP_PROXY-}${HTTPS_PROXY-}${ALL_PROXY-}${all_proxy-}"' bash "$source_file"
proxy_off
test -z "${http_proxy-}${https_proxy-}${HTTP_PROXY-}${HTTPS_PROXY-}${ALL_PROXY-}${all_proxy-}${ftp_proxy-}${FTP_PROXY-}"
test -n "$NO_PROXY"
printf '%s\n' 'Shell proxy semantics: PASS'
