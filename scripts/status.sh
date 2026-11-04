#!/usr/bin/env bash
# Быстрая диагностика стека. Только читает, ничего не меняет.
set -uo pipefail
UIDN="$(id -u)"
ok()   { printf '  \033[32mOK\033[0m   %s\n' "$*"; }
bad()  { printf '  \033[31mFAIL\033[0m %s\n' "$*"; }

echo "== launchd"
for name in singbox pac; do
  st=$(launchctl print "gui/$UIDN/com.anton.claude-vps.$name" 2>/dev/null | grep -m1 -E '^\s+state' | awk '{print $3}')
  [ "$st" = running ] && ok "$name: running" || bad "$name: ${st:-не загружен}"
done

echo "== порты"
nc -z 127.0.0.1 7890 2>/dev/null && ok "7890 (sing-box mixed)" || bad "7890 не слушается"
nc -z 127.0.0.1 7891 2>/dev/null && ok "7891 (PAC-сервер)" || bad "7891 не слушается"

echo "== PAC"
pac=$(curl -s --max-time 3 http://127.0.0.1:7891/proxy.pac || true)
echo "$pac" | grep -q migadu && ok "PAC отдаётся и содержит правило Migadu" || bad "PAC недоступен или без правила Migadu"
if scutil --proxy | grep -q 'ProxyAutoConfigEnable : 1'; then
  ok "PAC действует (scutil --proxy)"
else
  vpn=$(scutil --nc list | grep -E '\(Connected\)' | sed -E 's/.*"([^"]+)".*/\1/' | head -1)
  if [ -n "$vpn" ]; then
    bad "PAC не действует: подключён VPN \"$vpn\", macOS берёт прокси из его настроек (отключи VPN)"
  else
    bad "PAC выключен в настройках сети (claude-vps-on или install.sh --service <сервис>)"
  fi
fi

echo "== выход через VPS"
ip=$(curl -s --max-time 15 -4 -x http://127.0.0.1:7890 https://api.ipify.org || true)
[ -n "$ip" ] && ok "внешний IP через прокси: $ip" || bad "прокси не отвечает"

echo "== каналы (selector proxy, clash API 127.0.0.1:9090)"
if launchctl print "gui/$UIDN/com.anton.claude-vps.failover" >/dev/null 2>&1; then
  ok "сторож failover загружен (запуск раз в 30 с)"
else
  bad "сторож failover не загружен"
fi
api=http://127.0.0.1:9090
now=$(curl -s --max-time 3 "$api/proxies/proxy" | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("now",""))' 2>/dev/null || true)
[ -n "$now" ] && ok "активный канал: $now" || bad "clash API не отвечает (старый конфиг без experimental.clash_api?)"
for ch in vps-grpc vps-reality; do
  d=$(curl -s --max-time 8 "$api/proxies/$ch/delay?url=https%3A%2F%2Fwww.gstatic.com%2Fgenerate_204&timeout=6000" \
      | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("delay",""))' 2>/dev/null || true)
  [ -n "$d" ] && ok "$ch: ${d} мс" || bad "$ch: не отвечает"
done

echo "== Thunderbird (почта Migadu должна идти через 127.0.0.1:7890)"
tb=$(pgrep -x thunderbird | head -1 || true)
if [ -z "$tb" ]; then
  echo "  Thunderbird не запущен"
else
  direct=$(lsof -nP -a -p "$tb" -iTCP 2>/dev/null | grep -cE ':(993|465|587)\b' || true)
  via=$(lsof -nP -a -p "$tb" -iTCP 2>/dev/null | grep -c '127.0.0.1:7890' || true)
  [ "${direct:-0}" = 0 ] && ok "прямых соединений на 993/465/587 нет, через прокси: $via" || bad "прямых соединений к почтовым портам: $direct (PAC не сработал?)"
fi
