#!/usr/bin/env bash
# Установка стека sing-box, PAC и мониторинга на Mac.
#
#   scripts/install.sh [--secrets ФАЙЛ] [--system-proxy [--service "Wi-Fi"]]
#                      [--thunderbird ПАПКА_ПРОФИЛЯ] [--render-only КАТАЛОГ]
#                      [--mihomo-config ФАЙЛ [--mihomo-bin ПУТЬ]] [--expected-exit-ip IPv4]
#
# --render-only КАТАЛОГ  только отрендерить файлы туда, систему не трогать (так работают тесты)
# --thunderbird          скопировать thunderbird/user.js в профиль (Thunderbird должен быть закрыт)
# --system-proxy         включить системный PAC macOS явно
# --no-system-proxy      сохранять настройки сети macOS (по умолчанию)
# --mihomo-config ФАЙЛ   явно добавить AmneziaWG из отдельного JSON-профиля Mihomo
# --mihomo-bin ПУТЬ      выбрать исполняемый файл Mihomo (по умолчанию из PATH)
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
SECRETS="${HOME}/.config/claude-vps/secrets.env"
[ -f "$SECRETS" ] || SECRETS="$REPO/secrets.env"
SERVICE="Wi-Fi"
SYSTEM_PROXY=0
TB_PROFILE=""
RENDER_ONLY=""
MIHOMO_CONFIG=""
MIHOMO_BIN=""
EXPECTED_IP="${CVPS_EXPECTED_EXIT_IP:-}"
LOCK_HELD=0
if [ "${1:-}" = --operation-lock-held ]; then LOCK_HELD=1; shift; fi
ORIGINAL_ARGS=("$@")

while [ $# -gt 0 ]; do
  case "$1" in
    --secrets) SECRETS="$2"; shift 2 ;;
    --service) SERVICE="$2"; shift 2 ;;
    --system-proxy) SYSTEM_PROXY=1; shift ;;
    --no-system-proxy) SYSTEM_PROXY=0; shift ;;
    --thunderbird) TB_PROFILE="$2"; shift 2 ;;
    --render-only) RENDER_ONLY="$2"; shift 2 ;;
    --mihomo-config) MIHOMO_CONFIG="$2"; shift 2 ;;
    --mihomo-bin) MIHOMO_BIN="$2"; shift 2 ;;
    --expected-exit-ip) EXPECTED_IP="$2"; shift 2 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "неизвестный аргумент: $1" >&2; exit 2 ;;
  esac
done

[ -f "$SECRETS" ] || { echo "нет secrets.env ($SECRETS). Скопируй secrets.env.example и заполни, либо запусти scripts/export-secrets.sh на старом Mac." >&2; exit 1; }
PYTHON_BIN="$(command -v python3)" || { echo "нужен Python 3" >&2; exit 1; }
JOBS=(singbox pac monitor failover)
ALL_JOBS=(mihomo singbox pac monitor failover)
CONFIG_FILES=(singbox.json pac/proxy.pac failover.sh failover.py monitor.py mihomo.json)
AWG_ENABLED=0
if [ -n "$MIHOMO_CONFIG" ]; then
  [ -f "$MIHOMO_CONFIG" ] || { echo "нет профиля Mihomo: $MIHOMO_CONFIG" >&2; exit 1; }
  if [ -z "$MIHOMO_BIN" ]; then
    MIHOMO_BIN="$(command -v mihomo || true)"
    if [ -z "$MIHOMO_BIN" ] && [ -n "$RENDER_ONLY" ]; then
      MIHOMO_BIN="/opt/homebrew/bin/mihomo"
    fi
  fi
  if [ "${MIHOMO_BIN:0:1}" != "/" ] || { [ -z "$RENDER_ONLY" ] && [ ! -x "$MIHOMO_BIN" ]; }; then
    echo "укажи абсолютный путь к исполняемому файлу Mihomo через --mihomo-bin" >&2
    exit 1
  fi
  JOBS=("${ALL_JOBS[@]}")
  AWG_ENABLED=1
elif [ -n "$MIHOMO_BIN" ]; then
  echo "--mihomo-bin требует --mihomo-config" >&2
  exit 1
fi

plist_name() { printf 'com.anton.claude-vps.%s.plist' "$1"; }
render() (
  local target="$1" home_dir="$2" singbox_bin="$3" tailscale_state="$4" name plist candidate awg_candidate=""
  umask 077
  mkdir -p "$target/config/pac" "$target/LaunchAgents"
  candidate="$(mktemp "$target/config/.sing-box-render.XXXXXX")"
  trap 'rm -f "$candidate"; if [ -n "$awg_candidate" ]; then rm -f "$awg_candidate"; fi' EXIT
  echo "==> Конфигурация и launchd"
  if [ "$AWG_ENABLED" = 1 ]; then
    awg_candidate="$(mktemp "$target/config/.mihomo-render.XXXXXX")"
    "$PYTHON_BIN" -I "$REPO/scripts/render-mihomo.py" "$MIHOMO_CONFIG" "$awg_candidate"
  fi
  "$PYTHON_BIN" -I "$REPO/scripts/render.py" json \
    "$REPO/config/singbox.json.template" "$candidate" "$SECRETS" \
    "AWG_ENABLED=$AWG_ENABLED" "TAILSCALE_STATE_DIR=$tailscale_state"
  mv -f "$candidate" "$target/config/singbox.json"
  if [ "$AWG_ENABLED" = 1 ]; then
    mv -f "$awg_candidate" "$target/config/mihomo.json"
  else
    rm -f "$target/config/mihomo.json" "$target/LaunchAgents/$(plist_name mihomo)"
  fi
  cp "$REPO/config/proxy.pac" "$target/config/pac/proxy.pac"
  cp "$REPO/scripts/failover.sh" "$REPO/scripts/failover.py" "$REPO/scripts/monitor.py" "$target/config/"
  chmod 755 "$target/config/failover.sh"
  for name in "${JOBS[@]}"; do
    plist="$(plist_name "$name")"
    "$PYTHON_BIN" -I "$REPO/scripts/render.py" text \
      "$REPO/launchd/$plist.template" "$target/LaunchAgents/$plist" \
      "HOME=$home_dir" "SINGBOX_BIN=$singbox_bin" "PYTHON_BIN=$PYTHON_BIN" "MIHOMO_BIN=$MIHOMO_BIN"
  done
)

if [ -n "$RENDER_ONLY" ]; then
  if [[ "$RENDER_ONLY" != /* ]]; then RENDER_ONLY="$PWD/$RENDER_ONLY"; fi
  render "$RENDER_ONLY" /Users/test /opt/homebrew/bin/sing-box "$RENDER_ONLY/config/tailscale"
  echo "render-only: готово в $RENDER_ONLY (система не тронута)"
  exit 0
fi

if [ "$LOCK_HELD" = 0 ]; then
  exec "$PYTHON_BIN" -IB "$REPO/scripts/operation-lock.py" /bin/bash "$0" --operation-lock-held \
    ${ORIGINAL_ARGS[@]+"${ORIGINAL_ARGS[@]}"}
fi

if ! command -v sing-box >/dev/null; then
  command -v brew >/dev/null || { echo "нужен Homebrew (https://brew.sh)" >&2; exit 1; }
  brew install sing-box
fi
SINGBOX_BIN="$(command -v sing-box)"
CFG="$HOME/.config/claude-vps"
LA="$HOME/Library/LaunchAgents"
DOMAIN="gui/$(id -u)"
STAGE="$(mktemp -d)"
ROLLBACK=0
CORE_CHANGED=0
EGRESS="$REPO/scripts/check-egress.py"
PAC_PATH=
PAC_ENABLED=
PAC_PENDING=0

job_target() { printf '%s/com.anton.claude-vps.%s' "$DOMAIN" "$1"; }
job_loaded() { launchctl print "$(job_target "$1")" >/dev/null 2>&1; }

job_running() {
  launchctl print "$(job_target "$1")" 2>/dev/null |
    awk '$1 == "state" && $2 == "=" && !found { found = 1; running = ($3 == "running") } END { exit !running }'
}

clash_ready() {
  curl -q -fsS --noproxy '*' --max-time 1 http://127.0.0.1:9090/proxies/proxy 2>/dev/null |
    "$PYTHON_BIN" -I -c '
import json
import sys

with open(sys.argv[1], encoding="utf-8") as config:
    outbounds = json.load(config)["outbounds"]
expected = next(outbound["outbounds"] for outbound in outbounds if outbound.get("tag") == "proxy")
current = json.load(sys.stdin)
sys.exit(not (current.get("type") == "Selector" and current.get("all") == expected and current.get("now") in expected))
' "$STAGE/new/config/singbox.json" 2>/dev/null
}

unload_job() {
  local name="$1" attempt
  if ! job_loaded "$name"; then return 0; fi
  launchctl bootout "$(job_target "$name")" || true
  # bootout асинхронный, ждём выгрузки перед bootstrap.
  for attempt in $(seq 1 50); do
    if ! job_loaded "$name"; then return 0; fi
    sleep 0.2
  done
  echo "ОШИБКА: не удалось выгрузить $(job_target "$name")" >&2
  return 1
}

load_job() {
  local name="$1" attempt
  for attempt in 1 2 3 4 5; do
    launchctl bootstrap "$DOMAIN" "$LA/$(plist_name "$name")" && return 0
    sleep 1
  done
  echo "ОШИБКА: не удалось загрузить $(job_target "$name")" >&2
  return 1
}

snapshot_file() {
  local saved="$1" live="$2"
  if [ -e "$live" ] || [ -L "$live" ]; then
    mkdir -p "$(dirname "$saved")" && cp -pP "$live" "$saved"
  fi
}

replace_file() {
  local source="$1" live="$2" pending
  if [ ! -e "$source" ] && [ ! -L "$source" ]; then
    rm -f "$live"
    return
  fi
  pending="$(mktemp "$(dirname "$live")/.sing-box-mac.XXXXXX")" || return 1
  if cp -pP "$source" "$pending" && mv -f "$pending" "$live"; then
    return 0
  fi
  rm -f "$pending"
  return 1
}

visit_files() {
  local action="$1" base="$2" name plist failed=0
  for name in "${CONFIG_FILES[@]}"; do
    "$action" "$base/config/$name" "$CFG/$name" || failed=1
  done
  for name in "${ALL_JOBS[@]}"; do
    plist="$(plist_name "$name")"
    "$action" "$base/LaunchAgents/$plist" "$LA/$plist" || failed=1
  done
  return "$failed"
}

restore_stack() {
  local name failed=0 egress_failed=0
  if [ "$CORE_CHANGED" = 0 ]; then
    if [ -f "$STAGE/failover.loaded" ] && ! job_loaded failover; then load_job failover; fi
    return
  fi
  for name in failover monitor pac singbox mihomo; do unload_job "$name" || failed=1; done
  [ "$failed" = 0 ] || return 1
  visit_files replace_file "$STAGE/old" || failed=1
  if [ -f "$STAGE/failover-started" ]; then
    replace_file "$STAGE/old/state.json" "$CFG/failover/state.json" || failed=1
  fi
  for name in mihomo singbox pac monitor; do
    if [ -f "$STAGE/$name.loaded" ]; then load_job "$name" || failed=1; fi
  done
  if [ "$failed" = 0 ] && [ -f "$STAGE/singbox.loaded" ]; then
    "$PYTHON_BIN" -IB "$EGRESS" restore "$STAGE/selector.json" || egress_failed=1
  fi
  if [ -f "$STAGE/failover.loaded" ]; then load_job failover || failed=1; fi
  for name in "${ALL_JOBS[@]}"; do
    if [ -f "$STAGE/$name.loaded" ]; then
      job_loaded "$name" || failed=1
    elif job_loaded "$name"; then
      failed=1
    fi
  done
  [ "$failed" = 0 ] || return 1
  if [ "$egress_failed" = 1 ]; then return 2; fi
}

restore_pac() {
  local failed=0
  networksetup -setautoproxyurl "$SERVICE" "$PAC_PATH" || failed=1
  networksetup -setautoproxystate "$SERVICE" "$PAC_ENABLED" || failed=1
  PAC_PENDING=0
  return "$failed"
}

finish() {
  local result="$1" restore_result=0
  trap '' INT TERM
  if [ "$PAC_PENDING" = 1 ] && ! restore_pac; then
    echo "Частичный результат: прокси работает, откат PAC завершился с ошибкой." >&2
  fi
  if [ "$result" -ne 0 ] && [ "$ROLLBACK" = 1 ]; then
    restore_stack || restore_result=$?
    case "$restore_result" in
      0) echo "Откат выполнен. Прежнее состояние служб подтверждено." >&2 ;;
      2) echo "Прежние файлы и службы восстановлены, внешний выход не подтверждён. Снимок: $STAGE." >&2; return ;;
      *) echo "ОШИБКА: откат завершился с ошибкой. Снимок: $STAGE." >&2; return ;;
    esac
  fi
  rm -rf "$STAGE"
}

trap 'finish "$?"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

"$PYTHON_BIN" -IB "$EGRESS" validate "$EXPECTED_IP"

if [ "$SYSTEM_PROXY" = 1 ]; then
  pac_before="$(LC_ALL=C networksetup -getautoproxyurl "$SERVICE")"
  PAC_PATH="$(printf '%s\n' "$pac_before" | sed -n 's/^URL: //p')"
  case "$(printf '%s\n' "$pac_before" | sed -n 's/^Enabled: //p')" in
    Yes) PAC_ENABLED=on ;;
    No) PAC_ENABLED=off ;;
    *) echo "Не удалось определить предыдущее состояние PAC ($SERVICE)." >&2; exit 1 ;;
  esac
  if [ "$PAC_PATH" = "(null)" ]; then PAC_PATH=; fi
fi
thunderbird_closed() {
  local process_status=0
  pgrep -ix thunderbird >/dev/null || process_status=$?
  case "$process_status" in
    1) return 0 ;;
    0) echo "Закрой Thunderbird перед настройкой профиля." >&2 ;;
    *) echo "Не удалось определить состояние Thunderbird." >&2 ;;
  esac
  return 1
}

if [ -n "$TB_PROFILE" ]; then
  if [ ! -d "$TB_PROFILE" ] || [ ! -w "$TB_PROFILE" ] || [ -d "$TB_PROFILE/user.js" ]; then
    echo "Недоступен профиль Thunderbird: $TB_PROFILE" >&2
    exit 1
  fi
  thunderbird_closed || exit 1
fi

echo "==> Проверка нового профиля"
render "$STAGE/new" "$HOME" "$SINGBOX_BIN" "$CFG/tailscale"
"$SINGBOX_BIN" check -c "$STAGE/new/config/singbox.json"
if [ "$AWG_ENABLED" = 1 ]; then
  mkdir -m 700 "$STAGE/mihomo"
  "$MIHOMO_BIN" -t -d "$STAGE/mihomo" -f "$STAGE/new/config/mihomo.json"
fi
for name in "${JOBS[@]}"; do
  plutil -lint "$STAGE/new/LaunchAgents/$(plist_name "$name")" >/dev/null
done
for name in "${ALL_JOBS[@]}"; do
  if job_loaded "$name"; then : > "$STAGE/$name.loaded"; fi
done
visit_files snapshot_file "$STAGE/old"
mkdir -p "$CFG/pac" "$LA" "$HOME/Library/Logs"
if [ "$AWG_ENABLED" = 1 ]; then
  (umask 077; mkdir -p "$CFG/mihomo")
fi
if "$PYTHON_BIN" -I -c 'import json, sys; sys.exit(not json.load(open(sys.argv[1])).get("endpoints"))' \
    "$STAGE/new/config/singbox.json"; then
  (umask 077; mkdir -p "$CFG/tailscale")
fi
stamp="$(date +%Y%m%d-%H%M%S)"
for file in "$CFG/singbox.json" "$CFG/pac/proxy.pac" "$CFG/mihomo.json"; do
  if [ -f "$file" ]; then
    backup="$(mktemp "$file.bak-$stamp.XXXXXX")"
    cp "$file" "$backup"
  fi
done

echo "==> launchd (перезапуск)"
ROLLBACK=1
unload_job failover
snapshot_file "$STAGE/old/state.json" "$CFG/failover/state.json"
if [ -f "$STAGE/singbox.loaded" ]; then
  "$PYTHON_BIN" -IB "$EGRESS" snapshot "$CFG/failover/state.json" > "$STAGE/selector.json"
else
  "$PYTHON_BIN" -IB "$EGRESS" snapshot "$CFG/failover/state.json" --offline > "$STAGE/selector.json"
fi
CORE_CHANGED=1
for name in monitor pac singbox mihomo; do unload_job "$name"; done
visit_files replace_file "$STAGE/new"
for name in "${JOBS[@]}"; do
  if [ "$name" != failover ]; then load_job "$name"; fi
done

awg_ready() {
  [ "$AWG_ENABLED" = 0 ] || { job_running mihomo && nc -z 127.0.0.1 17920 2>/dev/null; }
}
ready=0
for attempt in $(seq 1 20); do
  if job_running singbox && job_running pac && job_running monitor && awg_ready &&
     nc -z 127.0.0.1 7890 2>/dev/null && clash_ready &&
     curl -fsS --noproxy '*' --max-time 1 http://127.0.0.1:7891/proxy.pac >/dev/null 2>&1 &&
     curl -fsS --noproxy '*' --max-time 1 http://127.0.0.1:7892/ >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 0.5
done
[ "$ready" = 1 ] || { echo "ОШИБКА: sing-box, Clash API, PAC, монитор или Mihomo не готов после запуска" >&2; exit 1; }
"$PYTHON_BIN" -IB "$EGRESS" accept "$STAGE/selector.json" --expected "$EXPECTED_IP"
: > "$STAGE/failover-started"
load_job failover
for name in "${JOBS[@]}"; do
  job_loaded "$name" || { echo "ОШИБКА: служба $name не загружена" >&2; exit 1; }
done
ROLLBACK=0
echo "службы загружены, монитор доступен на http://127.0.0.1:7892/"

partial=0
if [ "$SYSTEM_PROXY" = 1 ]; then
  echo "==> PAC в настройках сети macOS ($SERVICE)"
  PAC_PENDING=1
  if networksetup -setautoproxyurl "$SERVICE" "http://127.0.0.1:7891/proxy.pac" &&
     networksetup -setautoproxystate "$SERVICE" on; then
    PAC_PENDING=0
  else
    if restore_pac; then
      echo "Частичный результат: прокси работает, прежнее состояние PAC восстановлено." >&2
    else
      echo "Частичный результат: прокси работает, откат PAC завершился с ошибкой." >&2
    fi
    partial=1
  fi
fi

apply_thunderbird() {
  local user_js="$TB_PROFILE/user.js" backup=
  thunderbird_closed || return 1
  if [ -f "$user_js" ]; then
    backup="$(mktemp "$user_js.bak-$stamp.XXXXXX")" || return 1
    if ! cp "$user_js" "$backup"; then rm -f "$backup"; return 1; fi
  fi
  if ! replace_file "$REPO/thunderbird/user.js" "$user_js"; then
    if [ -n "$backup" ]; then rm -f "$backup"; fi
    return 1
  fi
  if [ -n "$backup" ]; then echo "Прежний user.js сохранён в $backup"; fi
}

if [ -n "$TB_PROFILE" ]; then
  echo "==> Thunderbird user.js -> $TB_PROFILE"
  if ! apply_thunderbird; then
    echo "Частичный результат: прокси работает, Thunderbird не настроен." >&2
    partial=1
  fi
fi
[ "$partial" = 0 ] || exit 1

cat <<EOF

Готово. Дальше вручную:
  1. В ~/.zshrc добавь:  source $REPO/shell/claude-vps.zsh   (функции claude-vps-on/off/status, обёртки codex/openai)
  2. Claude Code: claude-vps-on  (пишет HTTPS_PROXY в ~/.claude/settings.json). Codex: см. docs/architecture.md.
  3. Проверка: $REPO/scripts/status.sh
EOF
