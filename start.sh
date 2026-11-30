#!/usr/bin/env bash
#
# 多平台一键部署脚本
#
# 能力：
# - Linux / macOS（含常见发行版包管理器）
# - 缺失 Python / Node / 系统依赖时自动安装
# - 管理台 Nuxt 产物缺失或源码更新时自动构建
# - Playwright / Redis 按需准备
# - 最后启动 uvicorn
#
# 可跳过自动安装：SKIP_INSTALL=1 ./start.sh
# 可强制重建前端：./start.sh --rebuild-frontend

set -e

if [ -d "/app" ]; then
    cd /app
fi
APP_PATH="$(pwd)"
VENV_PATH="$APP_PATH/.venv"
TOOLS_PATH="$APP_PATH/.tools"
CACHE_PATH="$APP_PATH/.cache"
PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$CACHE_PATH/ms-playwright}"
export PLAYWRIGHT_BROWSERS_PATH

SKIP_INSTALL="${SKIP_INSTALL:-0}"
SKIP_FRONTEND_BUILD="${SKIP_FRONTEND_BUILD:-0}"
SKIP_PLAYWRIGHT="${SKIP_PLAYWRIGHT:-0}"
START_REDIS="${START_REDIS:-1}"
KILL_EXISTING="${KILL_EXISTING:-1}"
FORCE_FRONTEND_BUILD=0
HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8000}"
RELOAD=false

# ---------- 日志 ----------

info() { printf '\033[1;34m[INFO]\033[0m %s\n' "$*" >&2; }
ok() { printf '\033[1;32m[ OK ]\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[1;33m[WARN]\033[0m %s\n' "$*" >&2; }
fail() { printf '\033[1;31m[FAIL]\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<EOF
用法: $0 [选项]

  --host HOST             监听地址（默认 0.0.0.0）
  --port PORT             监听端口（默认 8000）
  --reload                uvicorn 热重载（开发用）
  --skip-install          跳过系统/Python/Node 依赖安装
  --rebuild-frontend      强制重新构建管理台
  --skip-frontend         跳过管理台构建
  --no-redis              不启动 Redis
  --no-kill               不结束已存在的同端口实例
  --help                  显示帮助

环境变量:
  SKIP_INSTALL=1          等价于 --skip-install
  SKIP_FRONTEND_BUILD=1   等价于 --skip-frontend
  SKIP_PLAYWRIGHT=1       跳过 Playwright 浏览器安装
  NODE_VERSION=22.22.3    自动安装 Node 时使用的版本
  PYTHON_BIN=python3.12   指定 Python 解释器
EOF
}

# ---------- .env ----------

# 只导出合法 shell 变量名；数字开头的变量由 Python load_dotenv 读取
load_env_file() {
    local file="$1" line key value
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line%$'\r'}"
        line="${line#"${line%%[![:space:]]*}"}"
        line="${line%"${line##*[![:space:]]}"}"
        [[ -z "$line" || "$line" == \#* ]] && continue
        if [[ "$line" == export[[:space:]]* ]]; then
            line="${line#export}"
            line="${line#"${line%%[![:space:]]*}"}"
        fi
        [[ "$line" == *=* ]] || continue
        key="${line%%=*}"
        value="${line#*=}"
        key="${key%"${key##*[![:space:]]}"}"
        value="${value#"${value%%[![:space:]]*}"}"
        if [[ ! "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
            echo "跳过无法导出的变量: $key（Python 仍会从 .env 读取）"
            continue
        fi
        if [[ "$value" == \"*\" ]]; then
            value="${value:1}"
            value="${value%%\"*}"
        elif [[ "$value" == \'*\' ]]; then
            value="${value:1}"
            value="${value%%\'*}"
        else
            value="${value%%#*}"
            value="${value%"${value##*[![:space:]]}"}"
        fi
        export "$key=$value"
    done < "$file"
}

ENV_FILE="${ENV_FILE:-$APP_PATH/.env}"
if [ -f "$ENV_FILE" ]; then
    load_env_file "$ENV_FILE"
    info "已加载环境变量: $ENV_FILE"
else
    warn "未找到 .env（$ENV_FILE），使用当前环境变量与默认值"
fi

# 命令行参数优先于 .env
while [[ $# -gt 0 ]]; do
    case "$1" in
        --host) HOST="$2"; shift 2 ;;
        --port) PORT="$2"; shift 2 ;;
        --reload) RELOAD=true; shift ;;
        --skip-install) SKIP_INSTALL=1; shift ;;
        --rebuild-frontend) FORCE_FRONTEND_BUILD=1; shift ;;
        --skip-frontend) SKIP_FRONTEND_BUILD=1; shift ;;
        --no-redis) START_REDIS=0; shift ;;
        --no-kill) KILL_EXISTING=0; shift ;;
        --help|-h) usage; exit 0 ;;
        *) usage; fail "未知参数: $1" ;;
    esac
done

# ---------- 平台与包管理器 ----------

OS="$(uname -s)"
ARCH="$(uname -m)"
PKG_MANAGER=""
if command -v apt-get >/dev/null 2>&1; then
    PKG_MANAGER=apt
elif command -v dnf >/dev/null 2>&1; then
    PKG_MANAGER=dnf
elif command -v yum >/dev/null 2>&1; then
    PKG_MANAGER=yum
elif command -v apk >/dev/null 2>&1; then
    PKG_MANAGER=apk
elif command -v pacman >/dev/null 2>&1; then
    PKG_MANAGER=pacman
elif command -v brew >/dev/null 2>&1; then
    PKG_MANAGER=brew
fi

if [ "$(id -u)" = "0" ]; then
    SUDO=""
elif command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
else
    SUDO=""
fi

info "平台: $OS / $ARCH，包管理器: ${PKG_MANAGER:-未识别}"

pkg_install() {
    [ "${SKIP_INSTALL}" = "1" ] && { warn "SKIP_INSTALL=1，跳过安装: $*"; return 0; }
    [ -z "$PKG_MANAGER" ] && fail "无法识别包管理器，请手动安装: $*"
    info "安装系统依赖: $*"
    case "$PKG_MANAGER" in
        apt) $SUDO apt-get update -y >&2 && $SUDO apt-get install -y "$@" >&2 ;;
        dnf) $SUDO dnf install -y "$@" >&2 ;;
        yum) $SUDO yum install -y "$@" >&2 ;;
        apk) $SUDO apk add --no-cache "$@" >&2 ;;
        pacman) $SUDO pacman -Sy --noconfirm "$@" >&2 ;;
        brew) brew install "$@" >&2 ;;
        *) fail "不支持的包管理器: $PKG_MANAGER" ;;
    esac
}

# 基础工具：下载、解压、进程管理
ensure_base_tools() {
    local missing=() extra=()
    command -v curl >/dev/null 2>&1 || missing+=(curl)
    command -v tar >/dev/null 2>&1 || missing+=(tar)
    command -v xz >/dev/null 2>&1 || {
        case "$PKG_MANAGER" in
            apt) extra+=(xz-utils) ;;
            apk) extra+=(xz) ;;
            *) extra+=(xz) ;;
        esac
    }
    command -v pgrep >/dev/null 2>&1 || {
        case "$PKG_MANAGER" in
            apt) extra+=(procps) ;;
            apk) extra+=(procps) ;;
            *) extra+=(procps) ;;
        esac
    }
    if [ ${#missing[@]} -gt 0 ] || [ ${#extra[@]} -gt 0 ]; then
        pkg_install "${missing[@]}" "${extra[@]}"
    fi
}

# ---------- Python ----------

python_version_ok() {
    "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

select_python() {
    local candidate
    if [ -n "${PYTHON_BIN:-}" ]; then
        command -v "$PYTHON_BIN" >/dev/null 2>&1 && python_version_ok "$PYTHON_BIN" && { echo "$PYTHON_BIN"; return; }
        fail "指定的 PYTHON_BIN 不可用或版本低于 3.10: $PYTHON_BIN"
    fi
    for candidate in python3.12 python3.11 python3.10 python3 python; do
        if command -v "$candidate" >/dev/null 2>&1 && python_version_ok "$candidate"; then
            echo "$candidate"
            return
        fi
    done
    return 1
}

install_python_with_uv() {
    local uv_bin="${UV_BIN:-}"
    if [ -z "$uv_bin" ]; then
        uv_bin="$(command -v uv 2>/dev/null || true)"
    fi
    if [ -z "$uv_bin" ]; then
        [ "$SKIP_INSTALL" = "1" ] && return 1
        command -v curl >/dev/null 2>&1 || return 1
        info "安装 uv（用于自动安装 Python）"
        curl -LsSf https://astral.sh/uv/install.sh | sh >&2
        uv_bin="$HOME/.local/bin/uv"
        [ -x "$uv_bin" ] || uv_bin="$(command -v uv 2>/dev/null || true)"
    fi
    [ -n "$uv_bin" ] || return 1
    info "使用 uv 安装 Python 3.12"
    "$uv_bin" python install 3.12 >&2 || return 1
    "$uv_bin" python find 3.12 2>/dev/null
}

ensure_python() {
    local python_bin
    if python_bin="$(select_python)"; then
        echo "$python_bin"
        return
    fi
    warn "未找到 Python 3.10+，尝试安装"
    case "$PKG_MANAGER" in
        apt) pkg_install python3 python3-venv python3-pip ;;
        dnf|yum) pkg_install python3 python3-pip ;;
        apk) pkg_install python3 py3-pip ;;
        pacman) pkg_install python python-pip ;;
        brew) brew install python@3.12 ;;
        *) warn "包管理器不可用，尝试 uv 安装 Python" ;;
    esac
    if python_bin="$(select_python)"; then
        echo "$python_bin"
        return
    fi
    warn "系统 Python 不可用，尝试通过 uv 安装 Python 3.12"
    python_bin="$(install_python_with_uv)" || fail "Python 安装失败，请手动安装 Python 3.10+"
    python_version_ok "$python_bin" || fail "自动安装的 Python 版本低于 3.10: $python_bin"
    echo "$python_bin"
}

# ---------- Node ----------

node_major() {
    node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0
}

node_ok() {
    command -v node >/dev/null 2>&1 || return 1
    command -v npm >/dev/null 2>&1 || return 1
    [ "$(node_major)" -ge 22 ]
}

install_node_binary() {
    local version="${NODE_VERSION:-22.22.3}"
    local node_os node_arch archive target url
    case "$OS" in
        Linux) node_os=linux ;;
        Darwin) node_os=darwin ;;
        *) fail "自动安装 Node 暂不支持: $OS" ;;
    esac
    case "$ARCH" in
        x86_64|amd64) node_arch=x64 ;;
        aarch64|arm64) node_arch=arm64 ;;
        armv7l) node_arch=armv7l ;;
        *) fail "自动安装 Node 暂不支持架构: $ARCH" ;;
    esac

    mkdir -p "$TOOLS_PATH" "$CACHE_PATH"
    target="$TOOLS_PATH/node-v${version}-${node_os}-${node_arch}"
    if [ ! -x "$target/bin/node" ]; then
        archive="$CACHE_PATH/node-v${version}-${node_os}-${node_arch}.tar.xz"
        url="https://nodejs.org/dist/v${version}/node-v${version}-${node_os}-${node_arch}.tar.xz"
        if [ ! -f "$archive" ]; then
            info "下载 Node.js ${version}: $url"
            curl -fL --retry 3 --connect-timeout 20 "$url" -o "$archive" || fail "Node.js 下载失败"
        fi
        tar -xJf "$archive" -C "$TOOLS_PATH"
    fi
    export PATH="$target/bin:$PATH"
    ln -sfn "$target/bin/node" "$TOOLS_PATH/node" 2>/dev/null || true
    ln -sfn "$target/bin/npm" "$TOOLS_PATH/npm" 2>/dev/null || true
}

ensure_node() {
    if node_ok; then
        ok "Node.js $(node -v) / npm $(npm -v)"
        return
    fi
    warn "Node.js 22+ 未找到，尝试安装"
    if [ "$PKG_MANAGER" = "apk" ]; then
        # Alpine 的官方 Node 是 musl 构建，优先用包管理器
        pkg_install nodejs npm
    elif command -v nvm >/dev/null 2>&1; then
        # shellcheck disable=SC1090
        nvm install 22 >/dev/null 2>&1 || true
    else
        install_node_binary
    fi
    node_ok || fail "Node.js 安装后仍不可用（需要 Node 22+）"
    ok "Node.js $(node -v) / npm $(npm -v)"
}

# ---------- 前端 ----------

frontend_needs_build() {
    local stamp="$APP_PATH/admin-ui/.output/public/index.html"
    [ -f "$stamp" ] || return 0
    [ "$FORCE_FRONTEND_BUILD" = "1" ] && return 0
    [ -n "$(find "$APP_PATH/admin-ui" \
        \( -path '*/node_modules' -o -path '*/.output' -o -path '*/.nuxt' \) -prune -o \
        -type f -newer "$stamp" -print 2>/dev/null | head -1)" ]
}

ensure_frontend() {
    local ui_dir="$APP_PATH/admin-ui"
    [ -d "$ui_dir" ] || { warn "admin-ui 不存在，跳过前端构建"; return; }
    if [ "$SKIP_FRONTEND_BUILD" = "1" ]; then
        warn "SKIP_FRONTEND_BUILD=1，跳过前端构建"
        return
    fi
    ensure_node
    cd "$ui_dir"
    if [ ! -d node_modules ] || [ package-lock.json -nt node_modules ]; then
        if [ -f package-lock.json ]; then
            info "安装前端依赖（npm ci）"
            npm ci --no-audit --no-fund
        else
            info "安装前端依赖（npm install）"
            npm install --no-audit --no-fund
        fi
    fi
    if frontend_needs_build; then
        info "构建管理台（Nuxt generate）"
        npm run generate
    else
        ok "管理台静态产物已是最新"
    fi
    cd "$APP_PATH"
}

# ---------- Python 依赖 ----------

file_hash() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    else
        shasum -a 256 "$1" | awk '{print $1}'
    fi
}

ensure_python_env() {
    local python_bin="$1" marker="$VENV_PATH/.requirements.hash"
    if [ -d "$VENV_PATH" ] && ! "$VENV_PATH/bin/python" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
        warn "现有虚拟环境 Python 版本过低，重建: $VENV_PATH"
        rm -rf "$VENV_PATH"
    fi
    if [ ! -d "$VENV_PATH" ]; then
        info "创建虚拟环境: $VENV_PATH"
        "$python_bin" -m venv "$VENV_PATH"
    fi
    # shellcheck disable=SC1091
    source "$VENV_PATH/bin/activate"
    python -m pip install --upgrade pip -q || warn "pip 升级失败，继续使用当前版本"
    local current
    current="$(file_hash "$APP_PATH/requirements.txt")"
    if [ ! -f "$marker" ] || [ "$(cat "$marker" 2>/dev/null)" != "$current" ]; then
        info "安装 Python 依赖"
        python -m pip install -r "$APP_PATH/requirements.txt"
        echo "$current" > "$marker"
    else
        ok "Python 依赖已是最新"
    fi
}

# ---------- Playwright ----------

check_chromium_installed() {
    local found=0 dir
    for dir in "$PLAYWRIGHT_BROWSERS_PATH"/chromium-*; do
        [ -d "$dir" ] && found=1 && break
    done
    [ "$found" = "1" ] || return 1

    if [ "$OS" = "Linux" ] && command -v ldconfig >/dev/null 2>&1; then
        if ! ldconfig -p 2>/dev/null | grep -q "libglib-2.0"; then
            return 1
        fi
        local binary
        binary="$(find "$PLAYWRIGHT_BROWSERS_PATH"/chromium-* \
            \( -name 'chrome' -o -name 'chrome-headless-shell' \) -type f 2>/dev/null | head -1)"
        if [ -n "$binary" ] && ldd "$binary" 2>/dev/null | grep -q "not found"; then
            return 1
        fi
    fi
    return 0
}

ensure_playwright() {
    if [ "$SKIP_PLAYWRIGHT" = "1" ]; then
        warn "SKIP_PLAYWRIGHT=1，跳过浏览器安装"
        return
    fi
    mkdir -p "$PLAYWRIGHT_BROWSERS_PATH"
    if check_chromium_installed; then
        ok "Chromium 已安装"
        return
    fi
    if ! command -v playwright >/dev/null 2>&1; then
        warn "playwright 命令不可用，跳过浏览器安装"
        return
    fi
    info "安装 Playwright Chromium"
    if [ "$OS" = "Linux" ]; then
        playwright install --with-deps chromium || playwright install chromium || warn "Chromium 安装失败，爬虫插件可能不可用"
    else
        playwright install chromium || warn "Chromium 安装失败，爬虫插件可能不可用"
    fi
}

# ---------- Redis ----------

ensure_redis() {
    [ "$START_REDIS" = "1" ] || { warn "已跳过 Redis"; return; }
    if command -v redis-cli >/dev/null 2>&1 && redis-cli ping >/dev/null 2>&1; then
        ok "Redis 已在运行"
        return
    fi
    if ! command -v redis-server >/dev/null 2>&1; then
        warn "未找到 redis-server，尝试安装"
        case "$PKG_MANAGER" in
            apt) pkg_install redis-server ;;
            dnf|yum) pkg_install redis ;;
            apk) pkg_install redis ;;
            pacman) pkg_install redis ;;
            brew) brew install redis ;;
            *) warn "无法自动安装 Redis，将使用文件会话降级" ;;
        esac
    fi
    if ! command -v redis-server >/dev/null 2>&1; then
        warn "Redis 不可用，继续使用内存/文件降级"
        return
    fi
    local redis_dir="$APP_PATH/data/redis"
    mkdir -p "$redis_dir"
    redis-server --dir "$redis_dir" --dbfilename dump.rdb --daemonize yes
    ok "Redis 已启动: $redis_dir"
}

# ---------- 启动 ----------

stop_existing() {
    [ "$KILL_EXISTING" = "1" ] || { warn "已跳过旧实例检查"; return; }
    command -v pgrep >/dev/null 2>&1 || return
    local pattern pids
    pattern="uvicorn run:app.*--host ${HOST}.*--port ${PORT}"
    pids="$(pgrep -f "$pattern" || true)"
    if [ -n "$pids" ]; then
        info "结束旧实例: $pids"
        kill $pids 2>/dev/null || true
        sleep 2
        pkill -9 -f "$pattern" 2>/dev/null || true
    fi
}

main() {
    info "应用目录: $APP_PATH"
    [ "$SKIP_INSTALL" = "1" ] || ensure_base_tools
    local python_bin
    python_bin="$(ensure_python)"
    info "Python: $($python_bin --version)"

    ensure_frontend
    ensure_python_env "$python_bin"
    ensure_playwright
    ensure_redis
    stop_existing

    info "启动 AI Model Gateway: http://$HOST:$PORT"
    cd "$APP_PATH"
    # 让 Python 进程读到最终生效的监听地址，启动横幅与管理台链接才能对上
    export HOST PORT
    if [ "$RELOAD" = "true" ]; then
        exec uvicorn run:app --host "$HOST" --port "$PORT" --reload
    else
        exec uvicorn run:app --host "$HOST" --port "$PORT"
    fi
}

main