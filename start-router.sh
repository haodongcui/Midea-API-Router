#!/usr/bin/env sh
set -eu

SCRIPT_DIR=$(CDPATH= cd "$(dirname "$0")" && pwd)
cd "$SCRIPT_DIR"

RUN_DIR="$SCRIPT_DIR/.midea-router"
PID_FILE="$RUN_DIR/midea-router.pid"
LOG_FILE="$RUN_DIR/midea-router.log"
VENV_DIR="$SCRIPT_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
REQ_FILE="$SCRIPT_DIR/requirements.txt"
REQ_MARKER="$VENV_DIR/.midea-router-requirements.sha256"

PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
export PATH

UV_BIN=""

info() {
  printf '[midea-router] %s\n' "$*"
}

die() {
  printf '[midea-router] 错误：%s\n' "$*" >&2
  exit 1
}

show_help() {
  cat <<'EOF'
用法:
  ./start-router.sh                 检查并安装环境依赖，然后在后台启动
  ./start-router.sh --foreground    前台启动，便于调试或配合 systemd
  ./start-router.sh --install-only  只检查并安装 uv、.venv 和 Python 依赖
  ./start-router.sh --check         检查网关配置参数
  ./start-router.sh --probe         发送一次真实美的接口探测请求
  ./start-router.sh [网关参数...]   透传参数，例如 --port 9000 --no-trust-env
  ./stop-router.sh                  停止当前项目在后台运行的网关

说明:
  - 默认读取项目根目录 router-config.yml，可用 --config 指定其他 YAML 文件。
  - 未找到 uv 时会自动通过 pip 或官方脚本安装。
  - Python 依赖由 uv 安装到项目目录的 .venv。
  - 后台 PID 文件: .midea-router/midea-router.pid
  - 后台日志文件: .midea-router/midea-router.log
  - 如果 PyPI 不可直连，可设置 UV_INDEX_URL 后重试。
  - 启动脚本不会修改 ~/.codex/config.toml，请按 README 手动复制配置。
EOF
}

is_compatible_python() {
  [ -x "$1" ] || return 1
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

find_python() {
  for candidate in python3.12 python3.11 python3.10 python3; do
    candidate_path=$(command -v "$candidate" 2>/dev/null || true)
    if [ -n "$candidate_path" ] && is_compatible_python "$candidate_path"; then
      printf '%s\n' "$candidate_path"
      return 0
    fi
  done
  return 1
}

run_as_root() {
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    return 1
  fi
}

install_uv_via_pip() {
  command -v python3 >/dev/null 2>&1 || return 1
  python3 -m pip --version >/dev/null 2>&1 || return 1
  info "未找到 uv，尝试通过 pip 安装 uv..."
  if ! python3 -m pip install --user --disable-pip-version-check --retries 1 --timeout 30 uv; then
    return 1
  fi
  PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  export PATH
  if command -v uv >/dev/null 2>&1; then
    return 0
  fi
  user_bin=$(python3 - <<'PY' 2>/dev/null || true
import sysconfig
print(sysconfig.get_path("scripts", "posix_user") or "")
PY
)
  if [ -n "$user_bin" ] && [ -x "$user_bin/uv" ]; then
    PATH="$user_bin:$PATH"
    export PATH
    return 0
  fi
  return 1
}

install_curl_or_wget() {
  if command -v curl >/dev/null 2>&1 || command -v wget >/dev/null 2>&1; then
    return 0
  fi
  info "未找到 curl/wget，尝试通过系统包管理器安装 curl..."
  if command -v apt-get >/dev/null 2>&1; then
    if run_as_root apt-get update && run_as_root apt-get install -y curl ca-certificates; then
      return 0
    fi
    return 1
  elif command -v dnf >/dev/null 2>&1; then
    if run_as_root dnf install -y curl ca-certificates; then
      return 0
    fi
    return 1
  elif command -v yum >/dev/null 2>&1; then
    if run_as_root yum install -y curl ca-certificates; then
      return 0
    fi
    return 1
  elif command -v pacman >/dev/null 2>&1; then
    if run_as_root pacman -Sy --noconfirm curl ca-certificates; then
      return 0
    fi
    return 1
  elif command -v zypper >/dev/null 2>&1; then
    if run_as_root zypper --non-interactive install curl ca-certificates; then
      return 0
    fi
    return 1
  elif command -v apk >/dev/null 2>&1; then
    if run_as_root apk add --no-cache curl ca-certificates; then
      return 0
    fi
    return 1
  fi
  return 1
}

install_uv_official() {
  if ! install_curl_or_wget; then
    return 1
  fi
  info "正在通过官方安装脚本安装 uv..."
  installer_file=$(mktemp "${TMPDIR:-/tmp}/midea-uv-install.XXXXXX") || return 1

  downloaded=0
  if command -v curl >/dev/null 2>&1; then
    if curl -LsSf --connect-timeout 15 --retry 2 --retry-delay 2 --max-time 300 \
      https://astral.sh/uv/install.sh -o "$installer_file"; then
      downloaded=1
    fi
  elif command -v wget >/dev/null 2>&1; then
    if wget -q -T 30 -t 3 -O "$installer_file" https://astral.sh/uv/install.sh; then
      downloaded=1
    fi
  fi

  if [ "$downloaded" -ne 1 ] || [ ! -s "$installer_file" ] || ! sh "$installer_file"; then
    rm -f "$installer_file"
    return 1
  fi
  rm -f "$installer_file"

  PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  if [ -n "${UV_INSTALL_DIR:-}" ]; then
    PATH="$UV_INSTALL_DIR:$PATH"
  fi
  export PATH
  command -v uv >/dev/null 2>&1
}

ensure_uv() {
  if command -v uv >/dev/null 2>&1; then
    UV_BIN=$(command -v uv)
    info "检测到 uv：$UV_BIN（$("$UV_BIN" --version 2>/dev/null || printf 'unknown')）"
    return 0
  fi
  if install_uv_via_pip; then
    UV_BIN=$(command -v uv)
    info "uv 安装完成：$UV_BIN"
    return 0
  fi
  if ! install_uv_official; then
    die "无法自动安装 uv。请先手动安装 uv，或检查网络/代理后重试。"
  fi
  UV_BIN=$(command -v uv 2>/dev/null || true)
  if [ -z "$UV_BIN" ]; then
    die "uv 安装脚本执行完成，但未在 PATH 中找到 uv。请重新登录 shell 后重试。"
  fi
  info "uv 安装完成：$UV_BIN"
}

ensure_venv() {
  if [ -x "$VENV_PYTHON" ] && is_compatible_python "$VENV_PYTHON"; then
    info "检测到可用的 Python 虚拟环境：$VENV_DIR"
    return 0
  fi

  if [ -e "$VENV_DIR" ]; then
    backup_dir="$SCRIPT_DIR/.venv.bak.$(date +%s)"
    info "现有 .venv 不可用，已备份到：$backup_dir"
    mv "$VENV_DIR" "$backup_dir"
  fi

  python_bin=$(find_python 2>/dev/null || true)
  if [ -n "$python_bin" ]; then
    info "使用 uv 创建虚拟环境（Python：$python_bin）..."
    if ! "$UV_BIN" venv "$VENV_DIR" --python "$python_bin"; then
      die "创建 Python 虚拟环境失败。"
    fi
  else
    info "系统未找到 Python >= 3.10，使用 uv 下载托管 Python 3.12..."
    if ! "$UV_BIN" python install 3.12; then
      die "uv 下载 Python 3.12 失败，请检查网络或手动安装 Python >= 3.10 后重试。"
    fi
    if ! "$UV_BIN" venv "$VENV_DIR" --python 3.12; then
      die "使用 uv 托管 Python 创建虚拟环境失败。"
    fi
  fi

  [ -x "$VENV_PYTHON" ] || die "虚拟环境创建失败：$VENV_PYTHON 不存在"
  info "虚拟环境创建完成：$VENV_DIR"
}

compute_requirements_hash() {
  if command -v sha256sum >/dev/null 2>&1; then
    hash_line=$(sha256sum "$REQ_FILE")
    printf '%s\n' "${hash_line%% *}"
  elif command -v shasum >/dev/null 2>&1; then
    hash_line=$(shasum -a 256 "$REQ_FILE")
    printf '%s\n' "${hash_line%% *}"
  else
    "$VENV_PYTHON" - "$REQ_FILE" <<'PY'
import hashlib
import sys

with open(sys.argv[1], "rb") as handle:
    print(hashlib.sha256(handle.read()).hexdigest())
PY
  fi
}

ensure_dependencies() {
  [ -f "$REQ_FILE" ] || die "缺少依赖文件：$REQ_FILE"
  requirements_hash=$(compute_requirements_hash)

  if [ -f "$REQ_MARKER" ]; then
    saved_hash=$(cat "$REQ_MARKER" 2>/dev/null || true)
    if [ "$saved_hash" = "$requirements_hash" ] && \
      "$VENV_PYTHON" -c 'import fastapi, httpx, uvicorn, yaml' >/dev/null 2>&1; then
      info "Python 依赖已安装且 requirements.txt 未变化，跳过安装。"
      return 0
    fi
  fi

  info "正在使用 uv 安装/更新 Python 依赖..."
  if ! "$UV_BIN" pip install --python "$VENV_PYTHON" -r "$REQ_FILE"; then
    die "Python 依赖安装失败。如果是内网环境，请设置 UV_INDEX_URL 后重试。"
  fi
  printf '%s\n' "$requirements_hash" > "$REQ_MARKER"
  info "Python 依赖安装完成。"
}

prepare_environment() {
  ensure_uv
  ensure_venv
  ensure_dependencies
}

is_router_pid() {
  pid="$1"
  case "$pid" in
    ''|*[!0-9]*) return 1 ;;
  esac
  kill -0 "$pid" 2>/dev/null || return 1
  if [ -r "/proc/$pid/cmdline" ]; then
    cmdline=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)
    case "$cmdline" in
      *midea_api_router*)
        case " $cmdline " in
          *" --check "*|*" --probe "*) return 1 ;;
        esac
        cwd=$(readlink "/proc/$pid/cwd" 2>/dev/null || true)
        if [ -z "$cwd" ] || [ "$cwd" = "$SCRIPT_DIR" ]; then
          return 0
        fi
        case "$cmdline" in
          *"$SCRIPT_DIR"*) return 0 ;;
        esac
        return 1
        ;;
      *) return 1 ;;
    esac
  fi
  return 0
}

find_router_pids() {
  for proc_dir in /proc/[0-9]*; do
    [ -d "$proc_dir" ] || continue
    pid="${proc_dir#/proc/}"
    [ "$pid" = "$$" ] && continue
    [ -r "$proc_dir/cmdline" ] || continue
    cmdline=$(tr '\0' ' ' < "$proc_dir/cmdline" 2>/dev/null || true)
    case "$cmdline" in
      *midea_api_router*)
        case " $cmdline " in
          *" --check "*|*" --probe "*) continue ;;
        esac
        cwd=$(readlink "$proc_dir/cwd" 2>/dev/null || true)
        if [ "$cwd" = "$SCRIPT_DIR" ]; then
          printf '%s\n' "$pid"
        else
          case "$cmdline" in
            *"$SCRIPT_DIR"*) printf '%s\n' "$pid" ;;
          esac
        fi
        ;;
    esac
  done
}

is_port_in_use() {
  "$VENV_PYTHON" - "$CONNECT_HOST" "$PORT" <<'PY'
import socket
import sys

host = sys.argv[1].strip("[]")
port = int(sys.argv[2])
try:
    with socket.create_connection((host, port), timeout=0.5):
        raise SystemExit(0)
except OSError:
    raise SystemExit(1)
PY
}

MODE="background"

if [ "$#" -gt 0 ]; then
  case "$1" in
    --help|-h)
      show_help
      exit 0
      ;;
    --install-only)
      MODE="install-only"
      shift
      ;;
    --foreground)
      MODE="foreground"
      shift
      ;;
    --background)
      MODE="background"
      shift
      ;;
  esac
fi

if [ "$MODE" != "install-only" ]; then
  for argument in "$@"; do
    case "$argument" in
      --check|--probe) MODE="router-cli" ;;
    esac
  done
fi

prepare_environment

if [ "$MODE" = "install-only" ]; then
  info "环境依赖安装完成，未启动服务。"
  exit 0
fi

if [ "$MODE" = "router-cli" ]; then
  exec "$VENV_PYTHON" -m midea_api_router "$@"
fi

if [ "$MODE" = "foreground" ]; then
  exec "$VENV_PYTHON" -m midea_api_router "$@"
fi

mkdir -p "$RUN_DIR"
chmod 700 "$RUN_DIR" 2>/dev/null || true

if [ -f "$PID_FILE" ]; then
  existing_pid=$(cat "$PID_FILE" 2>/dev/null || true)
  if is_router_pid "$existing_pid"; then
    info "midea-api-router 已在运行（PID $existing_pid）。如需重启，请先运行 ./stop-router.sh。"
    exit 0
  fi
  rm -f "$PID_FILE"
fi

running_pid=$(find_router_pids | head -n 1 2>/dev/null || true)
if [ -n "$running_pid" ]; then
  printf '%s\n' "$running_pid" > "$PID_FILE"
  info "midea-api-router 已在运行（PID $running_pid）。如需重启，请先运行 ./stop-router.sh。"
  exit 0
fi

if ! config_summary=$("$VENV_PYTHON" -m midea_api_router "$@" --check); then
  die "配置检查失败。请配置 router-config.yml（可从 router-config.example.yml 复制），或设置 MIDEA_API_KEY 和 MIDEA_AIGC_USER。"
fi

PORT=$(printf '%s\n' "$config_summary" | "$VENV_PYTHON" -c 'import json, sys; print(json.load(sys.stdin)["port"])') \
  || die "无法读取网关端口配置。"
HOST=$(printf '%s\n' "$config_summary" | "$VENV_PYTHON" -c 'import json, sys; print(json.load(sys.stdin)["host"])') \
  || die "无法读取网关监听地址配置。"

case "$HOST" in
  0.0.0.0|localhost) CONNECT_HOST="127.0.0.1" ;;
  ::|::0|"[::]") CONNECT_HOST="::1" ;;
  \[*\])
    CONNECT_HOST="${HOST#\[}"
    CONNECT_HOST="${CONNECT_HOST%\]}"
    ;;
  *) CONNECT_HOST="$HOST" ;;
esac
case "$CONNECT_HOST" in
  *:*) URL_HOST="[$CONNECT_HOST]" ;;
  *) URL_HOST="$CONNECT_HOST" ;;
esac

if is_port_in_use; then
  die "端口 $PORT 已被其他进程占用，请修改 ROUTER_PORT 或使用 --port 指定其他端口。"
fi

info "正在后台启动 midea-api-router..."
if command -v setsid >/dev/null 2>&1; then
  if command -v nohup >/dev/null 2>&1; then
    nohup setsid "$VENV_PYTHON" -m midea_api_router "$@" < /dev/null > "$LOG_FILE" 2>&1 &
  else
    setsid "$VENV_PYTHON" -m midea_api_router "$@" < /dev/null > "$LOG_FILE" 2>&1 &
  fi
elif command -v nohup >/dev/null 2>&1; then
  nohup "$VENV_PYTHON" -m midea_api_router "$@" < /dev/null > "$LOG_FILE" 2>&1 &
else
  "$VENV_PYTHON" -m midea_api_router "$@" < /dev/null > "$LOG_FILE" 2>&1 &
fi
ROUTER_PID=$!
printf '%s\n' "$ROUTER_PID" > "$PID_FILE"

HEALTH_URL="http://$URL_HOST:$PORT/health"
attempt=0
while [ "$attempt" -lt 40 ]; do
  if ! kill -0 "$ROUTER_PID" 2>/dev/null; then
    rm -f "$PID_FILE"
    printf '[midea-router] 启动失败，最近日志：\n' >&2
    if command -v tail >/dev/null 2>&1; then
      tail -n 60 "$LOG_FILE" >&2 2>/dev/null || true
    else
      cat "$LOG_FILE" >&2 2>/dev/null || true
    fi
    exit 1
  fi

  if "$VENV_PYTHON" - "$HEALTH_URL" >/dev/null 2>&1 <<'PY'
import sys
import urllib.request

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open(sys.argv[1], timeout=1) as response:
    raise SystemExit(0 if response.status == 200 else 1)
PY
  then
    info "midea-api-router 已启动。"
    info "PID：$ROUTER_PID"
    info "地址：http://$URL_HOST:$PORT"
    info "日志：$LOG_FILE"
    info "停止：./stop-router.sh"
    exit 0
  fi

  attempt=$((attempt + 1))
  sleep 0.5
done

printf '[midea-router] 进程已启动（PID %s），但健康检查超时。请查看日志：%s\n' \
  "$ROUTER_PID" "$LOG_FILE" >&2
exit 1
