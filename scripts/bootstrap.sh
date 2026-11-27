#!/usr/bin/env bash
# Run on the target Linux host as the intended user, not through a new sudo shell.
set +x
set -u
umask 077
if [ "$(uname -s)" != Linux ]; then
    printf '%s\n' 'quick-server requires a Linux target.' >&2
    exit 1
fi
base_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
export PATH="$HOME/.local/bin:$PATH"
compatible_python() {
    "$1" -c 'import sys; sys.exit(sys.version_info < (3, 8))' >/dev/null 2>&1
}
if ! compatible_python python3; then
    # Noninteractive SSH shells may omit the environment supplied by the image.
    python_candidates=("$HOME/miniconda3/bin/python3" "$HOME/anaconda3/bin/python3"
                       /opt/conda/bin/python3 /usr/local/bin/python3 /usr/bin/python3)
    if [ -n "${CONDA_PREFIX:-}" ]; then
        python_candidates=("$CONDA_PREFIX/bin/python3" "${python_candidates[@]}")
    fi
    for candidate in "${python_candidates[@]}"; do
        if [ -x "$candidate" ] && compatible_python "$candidate"; then
            export PATH="${candidate%/*}:$PATH"
            printf 'Using existing Python runtime: %s\n' "$candidate"
            break
        fi
    done
fi
priv=()
if [ "$(id -u)" -ne 0 ]; then
    if command -v sudo >/dev/null && sudo -n true 2>/dev/null; then
        priv=(sudo -n)
    else
        priv=(false)
    fi
fi
missing=()
for tool in curl wget git jq unzip python3 tar gzip locale gpg; do
    command -v "$tool" >/dev/null || missing+=("$tool")
done
# Install only absent tools; do not upgrade Python or any environment packages.
if [ ${#missing[@]} -gt 0 ]; then
    printf 'Missing base tools: %s\n' "${missing[*]}"
    pkgs=()
    manager=''
    if command -v apt-get >/dev/null; then manager=apt
    elif command -v dnf >/dev/null; then manager=dnf
    elif command -v yum >/dev/null; then manager=yum
    elif command -v apk >/dev/null; then manager=apk
    elif command -v zypper >/dev/null; then manager=zypper
    elif command -v pacman >/dev/null; then manager=pacman
    fi
    for item in "${missing[@]}"; do
        case "$manager:$item" in
            apt:gpg|apk:gpg|pacman:gpg) pkgs+=(gnupg) ;;
            dnf:gpg|yum:gpg|zypper:gpg) pkgs+=(gnupg2) ;;
            apt:locale) pkgs+=(locales) ;;
            apk:locale) pkgs+=(musl-locales) ;;
            dnf:locale|yum:locale|zypper:locale) pkgs+=(glibc-locale-source) ;;
            pacman:locale) pkgs+=(glibc) ;;
            pacman:python3) pkgs+=(python) ;;
            *) pkgs+=("$item") ;;
        esac
    done
    # TLS CA bundle is a base dependency, never use --insecure.
    pkgs+=(ca-certificates)
    install_result=0
    case "$manager" in
        apt)
            "${priv[@]}" env DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=20 -o Acquire::https::Timeout=20 update >/dev/null 2>&1 || true
            "${priv[@]}" env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --no-upgrade "${pkgs[@]}" >/dev/null 2>&1 || install_result=$? ;;
        dnf|yum) "${priv[@]}" "$manager" install -y "${pkgs[@]}" >/dev/null 2>&1 || install_result=$? ;;
        apk) "${priv[@]}" apk add --no-cache "${pkgs[@]}" >/dev/null 2>&1 || install_result=$? ;;
        zypper) "${priv[@]}" zypper --non-interactive install --no-recommends "${pkgs[@]}" >/dev/null 2>&1 || install_result=$? ;;
        pacman) "${priv[@]}" pacman -S --needed --noconfirm "${pkgs[@]}" >/dev/null 2>&1 || install_result=$? ;;
        *) install_result=1 ;;
    esac
    [ "$install_result" -eq 0 ] || printf '%s\n' 'Base package installation partially failed; continuing with available tools.'
fi
if ! command -v python3 >/dev/null; then
    printf '%s\n' 'Python 3 is unavailable: provision a distro python3 package using trusted repositories, then rerun. Existing Python/Conda was not changed.' >&2
    exit 2
fi
compatible_python python3 || {
    printf '%s\n' 'Python >= 3.8 is required for helpers. Use an existing compatible interpreter; do not replace system Python.' >&2
    exit 2
}
exec python3 "$base_dir/setup.py" "$@"
