#!/usr/bin/env bash
# Установка стека sing-box + PAC на Mac. Идемпотентно: можно запускать повторно.
#
#   scripts/install.sh [--secrets ФАЙЛ] [--service "Wi-Fi"] [--no-system-proxy]
#                      [--thunderbird ПАПКА_ПРОФИЛЯ] [--render-only КАТАЛОГ]
#
# --render-only КАТАЛОГ  только отрендерить файлы туда, систему не трогать (так работают тесты)
# --thunderbird          скопировать thunderbird/user.js в профиль (Thunderbird должен быть закрыт)
# --no-system-proxy      не включать PAC в настройках сети macOS
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
SECRETS="${HOME}/.config/claude-vps/secrets.env"
[ -f "$SECRETS" ] || SECRETS="$REPO/secrets.env"
SERVICE="Wi-Fi"
SYSTEM_PROXY=1
TB_PROFILE=""
RENDER_ONLY=""

while [ $# -gt 0 ]; do
  case "$1" in
    --secrets) SECRETS="$2"; shift 2 ;;
    --service) SERVICE="$2"; shift 2 ;;
    --no-system-proxy) SYSTEM_PROXY=0; shift ;;
    --thunderbird) TB_PROFILE="$2"; shift 2 ;;
    --render-only) RENDER_ONLY="$2"; shift 2 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "неизвестный аргумент: $1" >&2; exit 2 ;;
  esac
done

[ -f "$SECRETS" ] || { echo "нет secrets.env ($SECRETS). Скопируй secrets.env.example и заполни, либо запусти scripts/export-secrets.sh на старом Mac." >&2; exit 1; }

if [ -n "$RENDER_ONLY" ]; then
  CFG="$RENDER_ONLY/config"; PAC="$RENDER_ONLY/config/pac"; LA="$RENDER_ONLY/LaunchAgents"
  SINGBOX_BIN="/opt/homebrew/bin/sing-box"; HOME_DIR="/Users/test"
else
  CFG="$HOME/.config/claude-vps"; PAC="$CFG/pac"; LA="$HOME/Library/LaunchAgents"
  HOME_DIR="$HOME"
  if ! command -v sing-box >/dev/null; then
    command -v brew >/dev/null || { echo "нужен Homebrew (https://brew.sh)" >&2; exit 1; }
    brew install sing-box
  fi
  SINGBOX_BIN="$(command -v sing-box)"
fi
mkdir -p "$CFG" "$PAC" "$LA"

backup() { [ -f "$1" ] && cp -p "$1" "$1.bak-$(date +%Y%m%d-%H%M%S)" || true; }

echo "==> singbox.json"
backup "$CFG/singbox.json"
python3 -I "$REPO/scripts/render.py" json "$REPO/config/singbox.json.template" "$CFG/singbox.json" "$SECRETS"
chmod 600 "$CFG/singbox.json"

echo "==> proxy.pac"
backup "$PAC/proxy.pac"
cp "$REPO/config/proxy.pac" "$PAC/proxy.pac"

echo "==> failover.sh (сторож каналов)"
cp "$REPO/scripts/failover.sh" "$CFG/failover.sh"
chmod 755 "$CFG/failover.sh"

echo "==> launchd plist"
for name in singbox pac failover; do
  python3 -I "$REPO/scripts/render.py" text \
    "$REPO/launchd/com.anton.claude-vps.$name.plist.template" "$LA/com.anton.claude-vps.$name.plist" \
    "HOME=$HOME_DIR" "SINGBOX_BIN=$SINGBOX_BIN"
done

if [ -n "$RENDER_ONLY" ]; then
  echo "render-only: готово в $RENDER_ONLY (система не тронута)"
  exit 0
fi

echo "==> sing-box check"
"$SINGBOX_BIN" check -c "$CFG/singbox.json"
mkdir -p "$HOME/Library/Logs"

echo "==> launchd (перезапуск)"
UIDN="$(id -u)"
# bootout асинхронный: bootstrap сразу после него падает (2026-11-04 так выгрузились все службы).
reload() {
  local svc="gui/$UIDN/com.anton.claude-vps.$1"
  launchctl bootout "$svc" 2>/dev/null || true
  for _ in $(seq 1 50); do launchctl print "$svc" >/dev/null 2>&1 || break; sleep 0.2; done
  for _ in 1 2 3 4 5; do
    launchctl bootstrap "gui/$UIDN" "$LA/com.anton.claude-vps.$1.plist" 2>/dev/null && return 0
    sleep 1
  done
  echo "ОШИБКА: не удалось загрузить com.anton.claude-vps.$1" >&2
  return 1
}
proxy_up() { for _ in $(seq 1 20); do nc -z 127.0.0.1 7890 2>/dev/null && return 0; sleep 0.5; done; return 1; }

for name in singbox pac failover; do reload "$name" || true; done

if ! proxy_up; then
  echo "ОШИБКА: sing-box не поднялся на 7890 с новым конфигом, откатываю" >&2
  last=$(ls -t "$CFG"/singbox.json.bak-* 2>/dev/null | head -1)
  if [ -n "$last" ]; then cp -p "$last" "$CFG/singbox.json"; reload singbox || true; fi
  proxy_up && echo "откат выполнен: работает прежний конфиг ($last)" >&2 || echo "ВНИМАНИЕ: прокси не работает и после отката" >&2
  exit 1
fi
for name in singbox pac failover; do
  launchctl print "gui/$UIDN/com.anton.claude-vps.$name" >/dev/null 2>&1 || { echo "ОШИБКА: служба $name не загружена" >&2; exit 1; }
done
echo "службы загружены, 7890 отвечает"

if [ "$SYSTEM_PROXY" = 1 ]; then
  echo "==> PAC в настройках сети macOS ($SERVICE)"
  networksetup -setautoproxyurl "$SERVICE" "http://127.0.0.1:7891/proxy.pac"
  networksetup -setautoproxystate "$SERVICE" on
fi

if [ -n "$TB_PROFILE" ]; then
  echo "==> Thunderbird user.js -> $TB_PROFILE"
  pgrep -x thunderbird >/dev/null && { echo "закрой Thunderbird и запусти снова" >&2; exit 1; }
  cp "$REPO/thunderbird/user.js" "$TB_PROFILE/user.js"
fi

cat <<EOF

Готово. Дальше вручную:
  1. В ~/.zshrc добавь:  source $REPO/shell/claude-vps.zsh   (функции claude-vps-on/off/status, обёртки codex/openai)
  2. Claude Code: claude-vps-on  (пишет HTTPS_PROXY в ~/.claude/settings.json). Codex: см. docs/architecture.md.
  3. Проверка: $REPO/scripts/status.sh
EOF
