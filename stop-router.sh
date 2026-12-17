#!/usr/bin/env sh
set -eu

SCRIPT_DIR=$(CDPATH= cd "$(dirname "$0")" && pwd)
RUN_DIR="$SCRIPT_DIR/.midea-router"
PID_FILE="$RUN_DIR/midea-router.pid"

info() {
  printf '[midea-router] %s\n' "$*"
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

stop_pid() {
  target_pid="$1"
  if ! kill -0 "$target_pid" 2>/dev/null; then
    return 0
  fi

  info "正在停止 midea-api-router（PID $target_pid）..."
  kill -TERM "$target_pid" 2>/dev/null || true

  attempt=0
  while [ "$attempt" -lt 20 ]; do
    if ! kill -0 "$target_pid" 2>/dev/null; then
      info "已停止（PID $target_pid）。"
      return 0
    fi
    attempt=$((attempt + 1))
    sleep 0.5
  done

  info "进程未在 10 秒内退出，发送 SIGKILL..."
  kill -KILL "$target_pid" 2>/dev/null || true
  sleep 0.5
  if kill -0 "$target_pid" 2>/dev/null; then
    printf '[midea-router] 无法停止进程 %s。\n' "$target_pid" >&2
    return 1
  fi
  info "已强制停止（PID $target_pid）。"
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

handled=0

if [ -f "$PID_FILE" ]; then
  pid=$(cat "$PID_FILE" 2>/dev/null || true)
  if is_router_pid "$pid"; then
    stop_pid "$pid" || exit 1
    handled=1
  else
    info "PID 文件已失效，正在清理。"
  fi
  rm -f "$PID_FILE"
fi

if [ "$handled" -eq 0 ]; then
  pids=$(find_router_pids || true)
  if [ -n "$pids" ]; then
    for pid in $pids; do
      stop_pid "$pid" || exit 1
      handled=1
    done
  fi
fi

if [ "$handled" -eq 0 ]; then
  info "midea-api-router 未在运行。"
fi
