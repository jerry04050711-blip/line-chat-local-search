#!/usr/bin/env bash
set -euo pipefail

export PYTHONDONTWRITEBYTECODE=1

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${PYTHON_BIN:-$(command -v python3 || true)}"
if [[ -z "$PYTHON_BIN" ]]; then
  echo "找不到 python3，請先安裝 Python 3.11 以上版本。"
  exit 1
fi

CONFIG_FILE="${LINE_SEARCH_CONFIG:-$ROOT_DIR/config.json}"
if [[ ! -f "$CONFIG_FILE" ]]; then
  echo "找不到設定檔：$CONFIG_FILE"
  echo "請先執行：cp config.example.json config.json && python3 build_db.py"
  exit 1
fi

APP_ID="$("$PYTHON_BIN" -c 'import sys; from search_service import DEFAULT_APP_ID, load_config; cfg, _ = load_config(sys.argv[1]); print(cfg.get("app_id", DEFAULT_APP_ID))' "$CONFIG_FILE")"
APP_PORT="$("$PYTHON_BIN" -c 'import sys; from search_service import load_config, resolve_port; cfg, _ = load_config(sys.argv[1]); print(resolve_port(cfg))' "$CONFIG_FILE")"
DB_FILE="$("$PYTHON_BIN" -c 'import sys; from search_service import load_config, resolve_db_path; cfg, cfg_dir = load_config(sys.argv[1]); print(resolve_db_path(cfg, cfg_dir))' "$CONFIG_FILE")"

if [[ ! -f "$DB_FILE" ]]; then
  echo "找不到索引資料庫：$DB_FILE"
  echo "請先執行：python3 build_db.py --config \"$CONFIG_FILE\""
  exit 1
fi

APP_URL="http://127.0.0.1:${APP_PORT}/"

open_browser() {
  if [[ "${LINE_SEARCH_NO_BROWSER:-0}" == "1" ]]; then
    return
  fi
  if command -v open >/dev/null 2>&1; then
    open "$APP_URL"
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$APP_URL" >/dev/null 2>&1 &
  fi
}

# 若同埠已啟動本服務，直接開啟瀏覽器即可
if "$PYTHON_BIN" - "$APP_PORT" "$APP_ID" <<'PY'
import json, sys, urllib.request
try:
    with urllib.request.urlopen(f'http://127.0.0.1:{sys.argv[1]}/api/health', timeout=1) as resp:
        data = json.load(resp)
    ok = data.get('app_id') == sys.argv[2] and data.get('read_only') is True
except Exception:
    ok = False
sys.exit(0 if ok else 1)
PY
then
  open_browser
  exit 0
fi

if command -v lsof >/dev/null 2>&1 && lsof -nP -iTCP:"$APP_PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "通訊埠 $APP_PORT 已被其他程式使用，請改用其他埠號啟動，例如："
  echo "  PORT=4457 ./start.command"
  exit 1
fi

"$PYTHON_BIN" "$ROOT_DIR/app.py" --host 127.0.0.1 --port "$APP_PORT" --config "$CONFIG_FILE" &
SERVER_PID=$!
trap 'kill "$SERVER_PID" 2>/dev/null || true; wait "$SERVER_PID" 2>/dev/null || true' EXIT INT TERM

READY=0
for _ in $(seq 1 40); do
  if "$PYTHON_BIN" - "$APP_PORT" <<'PY'
import sys, urllib.request
try:
    with urllib.request.urlopen(f'http://127.0.0.1:{sys.argv[1]}/api/health', timeout=1) as resp:
        sys.exit(0 if resp.status == 200 else 1)
except Exception:
    sys.exit(1)
PY
  then
    READY=1
    break
  fi
  sleep 0.15
done

if [[ "$READY" != "1" ]]; then
  echo "服務未能順利就緒，請檢查上方錯誤訊息。"
  exit 1
fi

open_browser
echo "搜尋入口：$APP_URL"
echo "唯讀查詢模式；請保留此視窗，按 Ctrl+C 或關閉視窗即可停止服務。"
wait "$SERVER_PID"
