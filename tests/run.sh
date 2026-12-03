#!/usr/bin/env bash
# Тесты репозитория. Ничего не ставят и не трогают систему.
#   tests/run.sh
# Проверяют: рендер шаблонов, валидность конфига sing-box, plist, логику PAC, синтаксис скриптов, отсутствие секретов.
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
fail=0
pass() { printf '  ok   %s\n' "$1"; }
nope() { printf '  FAIL %s\n' "$1"; fail=1; }
check() { if "${@:2}" >"$TMP/check.log" 2>&1; then pass "$1"; else nope "$1"; sed 's/^/       /' "$TMP/check.log" | head -8; fi; }

# синтетические секреты, не настоящие
cat > "$TMP/secrets.env" <<'EOF'
VPS_HOST=203.0.113.10
VPS_PORT=443
VLESS_UUID=11111111-2222-3333-4444-555555555555
VLESS_SNI=example.duckdns.org
GRPC_SERVICE_NAME=testservice
VLESS_FLOW=
REALITY_PORT=8443
REALITY_UUID=66666666-7777-8888-9999-000000000000
REALITY_SNI=www.example.com
REALITY_PUBLIC_KEY=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
REALITY_SHORT_ID=0123abcd
EOF

echo "== рендер"
check "install.sh --render-only" "$REPO/scripts/install.sh" --secrets "$TMP/secrets.env" --render-only "$TMP/out"
check "singbox.json: старый профиль сохраняет два канала" python3 -I -c "
import json,sys
c=json.load(open('$TMP/out/config/singbox.json')); ob={o['tag']:o for o in c['outbounds']}
g, r, a = ob['vps-grpc'], ob['vps-reality'], ob['proxy']
assert g['server_port']==443 and isinstance(g['server_port'],int)
assert g['uuid']=='11111111-2222-3333-4444-555555555555' and g['transport']['service_name']=='testservice'
assert r['server_port']==8443 and isinstance(r['server_port'],int) and r['flow']=='xtls-rprx-vision'
assert r['tls']['reality']['enabled'] and r['tls']['reality']['short_id']=='0123abcd' and r['tls']['utls']['enabled']
assert a['type']=='selector' and a['outbounds']==['vps-grpc','vps-reality'] and a['default']=='vps-grpc'
assert c['route']['final']=='proxy'
assert c['experimental']['clash_api']['external_controller'].startswith('127.0.0.1:'), 'clash_api только на localhost'
assert '__' not in json.dumps(c)"
mkdir -p "$TMP/home/.config/claude-vps" && cp "$TMP/out/config/singbox.json" "$TMP/home/.config/claude-vps/singbox.json"
check "export-secrets.sh возвращает те же значения, что пошли в рендер" bash -c "
HOME='$TMP/home' '$REPO/scripts/export-secrets.sh' '$TMP/rt.env' >/dev/null &&
diff <(grep -v '^#' '$TMP/secrets.env' | sort) <(grep -v '^#' '$TMP/rt.env' | sort)"
check "render.py падает без ключей Reality" bash -c "! python3 -I '$REPO/scripts/render.py' json '$REPO/config/singbox.json.template' '$TMP/y.json' <(grep -v '^REALITY_' '$TMP/secrets.env') 2>/dev/null"

cp "$TMP/secrets.env" "$TMP/hysteria2.env"
cat >> "$TMP/hysteria2.env" <<'EOF'
HYSTERIA2_PORT=39876
HYSTERIA2_SNI=example.duckdns.org
HYSTERIA2_PASSWORD="\"test auth\""
HYSTERIA2_OBFS_PASSWORD="test sal=amander"
HYSTERIA2_BIND_INTERFACE=en0
EOF
check "install.sh --render-only с Hysteria2" "$REPO/scripts/install.sh" --secrets "$TMP/hysteria2.env" --render-only "$TMP/hy2"
check "Hysteria2 в selector с проверкой TLS" python3 -I - "$TMP/hy2/config/singbox.json" <<'PY'
import json
import sys

with open(sys.argv[1]) as config_file:
    config = json.load(config_file)
outbounds = {outbound["tag"]: outbound for outbound in config["outbounds"]}
channel = outbounds["vps-hysteria2"]
assert outbounds["proxy"]["outbounds"] == ["vps-grpc", "vps-reality", "vps-hysteria2"]
assert outbounds["proxy"]["default"] == "vps-grpc"
assert channel["type"] == "hysteria2" and channel["server"] == outbounds["vps-grpc"]["server"]
assert channel["server_port"] == 39876 and channel["bind_interface"] == "en0"
assert channel["tls"] == {"enabled": True, "server_name": "example.duckdns.org"}
assert channel["password"] == '"test auth"'
assert channel["obfs"] == {"type": "salamander", "password": "test sal=amander"}
PY
mkdir -p "$TMP/hy2home/.config/claude-vps"
cp "$TMP/hy2/config/singbox.json" "$TMP/hy2home/.config/claude-vps/singbox.json"
check "export-secrets.sh сохраняет настройки Hysteria2" bash -c "
touch '$TMP/hy2roundtrip.env' && chmod 644 '$TMP/hy2roundtrip.env' &&
HOME='$TMP/hy2home' '$REPO/scripts/export-secrets.sh' '$TMP/hy2roundtrip.env' >/dev/null &&
[ \"\$(stat -f %Lp '$TMP/hy2roundtrip.env')\" = 600 ] &&
'$REPO/scripts/install.sh' --secrets '$TMP/hy2roundtrip.env' --render-only '$TMP/hy2roundtrip' >/dev/null &&
cmp '$TMP/hy2/config/singbox.json' '$TMP/hy2roundtrip/config/singbox.json'"
check "render.py отклоняет неполный профиль Hysteria2" bash -c "
! python3 -I '$REPO/scripts/render.py' json '$REPO/config/singbox.json.template' '$TMP/partial.json' <(grep -v '^HYSTERIA2_OBFS_PASSWORD=' '$TMP/hysteria2.env')"
check "render.py отклоняет порт Hysteria2 вне диапазона" bash -c "
! python3 -I '$REPO/scripts/render.py' json '$REPO/config/singbox.json.template' '$TMP/bad-port.json' <(sed 's/^HYSTERIA2_PORT=.*/HYSTERIA2_PORT=65536/' '$TMP/hysteria2.env')"
grep -v '^HYSTERIA2_BIND_INTERFACE=' "$TMP/hysteria2.env" > "$TMP/hy2auto.env"
check "render.py принимает Hysteria2 без явного интерфейса" python3 -I "$REPO/scripts/render.py" json "$REPO/config/singbox.json.template" "$TMP/hy2auto.json" "$TMP/hy2auto.env"
check "Hysteria2 без явного интерфейса сохраняет автоопределение" python3 -I - "$TMP/hy2auto.json" <<'PY'
import json
import sys

with open(sys.argv[1]) as config_file:
    config = json.load(config_file)
assert config["route"]["auto_detect_interface"]
channel = next(outbound for outbound in config["outbounds"] if outbound["tag"] == "vps-hysteria2")
assert "bind_interface" not in channel
PY
if command -v sing-box >/dev/null; then
  check "sing-box check на отрендеренном конфиге" sing-box check -c "$TMP/out/config/singbox.json"
  check "sing-box check с Hysteria2" sing-box check -c "$TMP/hy2/config/singbox.json"
else
  echo "  skip sing-box check (sing-box не установлен)"
fi
for p in "$TMP"/out/LaunchAgents/*.plist "$REPO"/launchd/legacy/*.plist; do
  check "plutil -lint $(basename "$p")" plutil -lint "$p"
done
check "в plist не осталось плейсхолдеров" bash -c "! grep -l '__[A-Z_]*__' '$TMP'/out/LaunchAgents/*.plist"
check "render.py падает без обязательного ключа" bash -c "! python3 -I '$REPO/scripts/render.py' json '$REPO/config/singbox.json.template' '$TMP/x.json' <(echo VPS_HOST=1.2.3.4) 2>/dev/null"

echo "== PAC"
cat > "$TMP/pac_test.js" <<EOF
const fs = require('fs');
const shExpMatch = (s, p) => new RegExp('^' + p.replace(/[.+^\${}()|[\]\\\\]/g, '\\\\$&').replace(/\*/g, '.*').replace(/\?/g, '.') + '\$').test(s);
eval(fs.readFileSync('$REPO/config/proxy.pac', 'utf8') + '; globalThis.F = FindProxyForURL;');
const cases = {
  'claude.ai': 'PROXY 127.0.0.1:7890',
  'api.anthropic.com': 'PROXY 127.0.0.1:7890',
  'chatgpt.com': 'PROXY 127.0.0.1:7890',
  'imap.migadu.com': 'SOCKS5 127.0.0.1:7890; DIRECT',
  'smtp.migadu.com': 'SOCKS5 127.0.0.1:7890; DIRECT',
  'example.com': 'DIRECT',
  'notclaude.ai.evil.com': 'DIRECT',
  'fakeopenai.com': 'DIRECT',
};
let bad = 0;
for (const [h, want] of Object.entries(cases)) {
  const got = F('https://' + h + '/', h);
  if (got !== want) { console.log('  FAIL ' + h + ': ' + got + ' != ' + want); bad++; }
}
process.exit(bad ? 1 : 0);
EOF
if command -v node >/dev/null; then check "FindProxyForURL (8 хостов)" node "$TMP/pac_test.js"; else echo "  skip PAC (нет node)"; fi

echo "== сторож каналов (failover.sh на имитации clash API)"
M="$TMP/mock"; mkdir -p "$M" "$TMP/fstate"
MPORT=$(python3 -I -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
python3 -I "$REPO/tests/mock_clash.py" "$MPORT" "$M" & MPID=$!
for _ in 1 2 3 4 5 6 7 8 9 10; do nc -z 127.0.0.1 "$MPORT" 2>/dev/null && break; sleep 0.2; done
fo() {
  env -u CVPS_NOTIFY_COMMAND HOME="$TMP/home" CVPS_TELEGRAM_CONFIG="$TMP/no-telegram.json" \
    CVPS_API="http://127.0.0.1:$MPORT" CVPS_STATE_DIR="$TMP/fstate" CVPS_FAIL_N=2 CVPS_OK_N=3 \
    bash "$REPO/scripts/failover.sh" >>"$TMP/failover.log"
  cat "$M/now" 2>/dev/null || echo vps-grpc
}
setc() { echo "$2" > "$M/alive_$1"; }
step() { local want="$1" label="$2"; got=$(fo); [ "$got" = "$want" ] && pass "$label -> $got" || nope "$label: ждали $want, получили $got"; }
setc vps-grpc 1; setc vps-reality 1
step vps-grpc    "оба живы: остаётся основной"
setc vps-grpc 0
step vps-grpc    "основной упал 1 раз: ещё не переключаем"
step vps-reality "основной упал 2 раза: переключение на резерв"
setc vps-grpc 1
step vps-reality "основной ожил 1 раз: ждём"
step vps-reality "основной ожил 2 раза: ждём"
step vps-grpc    "основной ожил 3 раза: возврат на основной"
setc vps-grpc 0; setc vps-reality 0
fo >/dev/null; step vps-grpc "оба мертвы: не переключаем в мёртвый резерв"
check "в логе сторожа есть записи о переключениях" grep -q 'переключено: vps-grpc -> vps-reality' "$TMP/failover.log"
kill "$MPID" 2>/dev/null; wait "$MPID" 2>/dev/null
check "failover трёх каналов, ручная фиксация и очередь уведомлений" python3 -IB "$REPO/tests/test_failover.py"
check "локальная веб-панель" python3 -IB "$REPO/tests/test_monitor.py"
if command -v node >/dev/null; then
  check "режимы расширения Comet" node --test "$REPO/comet-extension/worker.test.cjs"
else
  echo "  skip Comet (нет node)"
fi
check "запуск и откат установщика" python3 -IB "$REPO/tests/test_install.py"
check "рендер и выбор из шести каналов без запуска служб" python3 -IB "$REPO/tests/test_profiles.py"

echo "== claude-vps-off (системные команды подменены заглушками)"
SB="$TMP/stubs"; mkdir -p "$SB" "$TMP/vhome/.claude"
for c in launchctl networksetup osascript; do
  printf '#!/bin/sh\necho "%s $*" >> "%s/calls.log"\n' "$c" "$TMP" > "$SB/$c"; chmod +x "$SB/$c"
done
# pgrep: «Thunderbird запущен», если есть файл-флаг
printf '#!/bin/sh\n[ -f "%s/tb_running" ]\n' "$TMP" > "$SB/pgrep"; chmod +x "$SB/pgrep"
run_off() {
  : > "$TMP/calls.log"
  echo '{"env":{"HTTPS_PROXY":"http://127.0.0.1:7890","HTTP_PROXY":"x","NO_PROXY":"y","OTHER":"keep"}}' > "$TMP/vhome/.claude/settings.json"
  HOME="$TMP/vhome" PATH="$SB:$PATH" zsh -fc "source '$REPO/shell/claude-vps.zsh'; claude-vps-off" > "$TMP/off.out" 2>&1
}
touch "$TMP/tb_running"; run_off
check "off закрывает запущенный Thunderbird" grep -q 'osascript -e tell application "Thunderbird" to quit' "$TMP/calls.log"
check "off закрывает Thunderbird раньше, чем гасит прокси" bash -c "[ \$(grep -n osascript '$TMP/calls.log' | cut -d: -f1) -lt \$(grep -n 'launchctl bootout' '$TMP/calls.log' | head -1 | cut -d: -f1) ]"
check "off выгружает singbox, pac и failover" bash -c "for s in singbox pac failover; do grep -q \"launchctl bootout gui/.*/com.anton.claude-vps.\$s\" '$TMP/calls.log' || exit 1; done"
check "off выключает системный PAC" grep -q 'networksetup -setautoproxystate Wi-Fi off' "$TMP/calls.log"
check "off выгружает дополнительный Mihomo" grep -q 'launchctl bootout .*com.anton.claude-vps.mihomo' "$TMP/calls.log"
check "off убирает прокси из настроек Claude и не трогает остальное" python3 -I -c "
import json; e=json.load(open('$TMP/vhome/.claude/settings.json'))['env']
assert e=={'OTHER':'keep'}, e"
rm -f "$TMP/tb_running"; run_off
check "off без запущенного Thunderbird не вызывает osascript" bash -c "! grep -q osascript '$TMP/calls.log'"
: > "$TMP/calls.log"
HOME="$TMP/vhome" PATH="$SB:$PATH" zsh -fc "source '$REPO/shell/claude-vps.zsh'; claude-vps-on" > "$TMP/on.out" 2>&1
check "on загружает локальный прокси" grep -q 'launchctl bootstrap .*com.anton.claude-vps.singbox.plist' "$TMP/calls.log"
check "on сохраняет настройки системного PAC" bash -c "! grep -q networksetup '$TMP/calls.log'"
check "on без профиля не запускает Mihomo" bash -c "! grep -q mihomo '$TMP/calls.log'"
mkdir -p "$TMP/vhome/Library/LaunchAgents"
touch "$TMP/vhome/Library/LaunchAgents/com.anton.claude-vps.mihomo.plist"
: > "$TMP/calls.log"
HOME="$TMP/vhome" PATH="$SB:$PATH" zsh -fc "source '$REPO/shell/claude-vps.zsh'; claude-vps-on" > "$TMP/on-awg.out" 2>&1
check "on с профилем запускает loopback Mihomo" grep -q 'launchctl bootstrap .*com.anton.claude-vps.mihomo.plist' "$TMP/calls.log"

echo "== скрипты"
for s in install.sh status.sh export-secrets.sh failover.sh; do check "bash -n $s" bash -n "$REPO/scripts/$s"; done
check "zsh -n claude-vps.zsh" zsh -n "$REPO/shell/claude-vps.zsh"
check "python: синтаксис render.py" python3 -I -c "import ast; ast.parse(open('$REPO/scripts/render.py', encoding='utf-8').read())"
check "Codex TUN: правила" python3 -IB "$REPO/tests/test_codex_tun.py"
check "Codex TUN: синтаксис установщика" bash -n "$REPO/scripts/install-codex-tun.sh"
check "Codex TUN: LaunchDaemon plist" plutil -lint "$REPO/launchd/com.anton.claude-vps.codex-tun.plist"
if command -v sing-box >/dev/null; then
  check "Codex TUN: конфигурация sing-box" sing-box check -c "$REPO/config/codex-tun.json"
fi

echo "== секреты"
check "в отслеживаемых файлах нет UUID" bash -c "cd '$REPO' && ! git ls-files -z | xargs -0 grep -IlE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' | grep -vE 'secrets.env.example|tests/run.sh'"
check "secrets.env в .gitignore" grep -qx 'secrets.env' "$REPO/.gitignore"
check "secrets.env не отслеживается git" bash -c "cd '$REPO' && ! git ls-files --error-unmatch secrets.env"
check "файлы telegram.json исключены из Git" bash -c "
git -C '$REPO' check-ignore --quiet telegram.json &&
git -C '$REPO' check-ignore --quiet config/telegram.json &&
git -C '$REPO' check-ignore --quiet config/mihomo.json"

echo
[ "$fail" = 0 ] && echo "ВСЕ ТЕСТЫ ПРОШЛИ" || { echo "ЕСТЬ ОШИБКИ"; exit 1; }
