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
EOF

echo "== рендер"
check "install.sh --render-only" "$REPO/scripts/install.sh" --secrets "$TMP/secrets.env" --render-only "$TMP/out"
check "singbox.json: порт числом, без плейсхолдеров" python3 -I -c "
import json,sys
c=json.load(open('$TMP/out/config/singbox.json')); o=c['outbounds'][0]
assert o['server_port']==443 and isinstance(o['server_port'],int)
assert o['uuid']=='11111111-2222-3333-4444-555555555555' and o['transport']['service_name']=='testservice'
assert '__' not in json.dumps(c)"
if command -v sing-box >/dev/null; then
  check "sing-box check на отрендеренном конфиге" sing-box check -c "$TMP/out/config/singbox.json"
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

echo "== скрипты"
for s in install.sh status.sh export-secrets.sh; do check "bash -n $s" bash -n "$REPO/scripts/$s"; done
check "zsh -n claude-vps.zsh" zsh -n "$REPO/shell/claude-vps.zsh"
check "python: синтаксис render.py" python3 -I -c "import ast; ast.parse(open('$REPO/scripts/render.py', encoding='utf-8').read())"

echo "== секреты"
check "в отслеживаемых файлах нет UUID" bash -c "cd '$REPO' && ! git ls-files -z | xargs -0 grep -IlE '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' | grep -vE 'secrets.env.example|tests/run.sh'"
check "secrets.env в .gitignore" grep -qx 'secrets.env' "$REPO/.gitignore"
check "secrets.env не отслеживается git" bash -c "cd '$REPO' && ! git ls-files --error-unmatch secrets.env"

echo
[ "$fail" = 0 ] && echo "ВСЕ ТЕСТЫ ПРОШЛИ" || { echo "ЕСТЬ ОШИБКИ"; exit 1; }
