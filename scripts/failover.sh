#!/usr/bin/env bash
# Сторож каналов: основной vps-grpc, резерв vps-reality (селектор "proxy" в sing-box).
# launchd (com.anton.claude-vps.failover) запускает его каждые 30 с. Пишет в лог только при переключении.
#   основной не отвечает CVPS_FAIL_N раз подряд (по умолчанию 2) и резерв жив -> переключить на резерв
#   основной отвечает CVPS_OK_N раз подряд (по умолчанию 3), а выбран резерв   -> вернуть основной
# Состояние: счётчики fail и ok в $CVPS_STATE_DIR. После перезапуска sing-box селектор снова на основном.
set -uo pipefail

API="${CVPS_API:-http://127.0.0.1:9090}"
STATE_DIR="${CVPS_STATE_DIR:-$HOME/.config/claude-vps/failover}"
FAIL_N="${CVPS_FAIL_N:-2}"
OK_N="${CVPS_OK_N:-3}"
PRIMARY=vps-grpc
BACKUP=vps-reality
SELECTOR=proxy
URL="https%3A%2F%2Fwww.gstatic.com%2Fgenerate_204"

mkdir -p "$STATE_DIR"
log()   { echo "$(date '+%F %T') $*"; }
cnt()   { cat "$STATE_DIR/$1" 2>/dev/null || echo 0; }
put()   { echo "$2" > "$STATE_DIR/$1"; }
alive() { curl -s --max-time 8 "$API/proxies/$1/delay?url=$URL&timeout=5000" | grep -q '"delay"'; }

now=$(curl -s --max-time 3 "$API/proxies/$SELECTOR" \
      | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("now",""))' 2>/dev/null) || now=""
[ -n "$now" ] || exit 0   # sing-box не запущен или API недоступен: ничего не делаем

switch() {
  if curl -sf --max-time 3 -X PUT -H 'Content-Type: application/json' \
       -d "{\"name\":\"$1\"}" "$API/proxies/$SELECTOR" >/dev/null; then
    log "переключено: $now -> $1 ($2)"
  else
    log "не удалось переключить на $1"
  fi
}

if alive "$PRIMARY"; then
  put fail 0
  if [ "$now" = "$PRIMARY" ]; then
    put ok 0
  else
    n=$(( $(cnt ok) + 1 )); put ok "$n"
    if [ "$n" -ge "$OK_N" ]; then switch "$PRIMARY" "основной отвечает $n раз подряд"; put ok 0; fi
  fi
else
  put ok 0
  n=$(( $(cnt fail) + 1 )); put fail "$n"
  if [ "$now" = "$PRIMARY" ] && [ "$n" -ge "$FAIL_N" ]; then
    if alive "$BACKUP"; then
      switch "$BACKUP" "основной не отвечает $n раз подряд"
    else
      log "основной и резерв не отвечают (проверка $n)"
    fi
  fi
fi
