#!/usr/bin/env bash
# Вытаскивает секреты из живого ~/.config/claude-vps/singbox.json в secrets.env (chmod 600).
# Файл НЕ кладётся в репозиторий: по умолчанию пишет в ~/.config/claude-vps/secrets.env.
# Использование: scripts/export-secrets.sh [ПУТЬ_ВЫХОДА]
set -euo pipefail

SRC="${HOME}/.config/claude-vps/singbox.json"
OUT="${1:-${HOME}/.config/claude-vps/secrets.env}"

[ -f "$SRC" ] || { echo "нет $SRC" >&2; exit 1; }

umask 077
python3 -I - "$SRC" "$OUT" <<'PY'
import json, sys
src, out = sys.argv[1], sys.argv[2]
obs = json.load(open(src))["outbounds"]
vless = [o for o in obs if o.get("type") == "vless"]
# gRPC-канал: тег vps-grpc (старый конфиг: vps)
g = next(o for o in vless if (o.get("transport") or {}).get("type") == "grpc")
r = next((o for o in vless if (o.get("tls") or {}).get("reality", {}).get("enabled")), None)
lines = [
    "# Сгенерировано scripts/export-secrets.sh. НЕ коммитить. Хранить в менеджере паролей.",
    f"VPS_HOST={g['server']}",
    f"VPS_PORT={g['server_port']}",
    f"VLESS_UUID={g['uuid']}",
    f"VLESS_SNI={g['tls']['server_name']}",
    f"GRPC_SERVICE_NAME={g['transport']['service_name']}",
    f"VLESS_FLOW={g.get('flow', '')}",
]
if r:
    lines += [
        f"REALITY_PORT={r['server_port']}",
        f"REALITY_UUID={r['uuid']}",
        f"REALITY_SNI={r['tls']['server_name']}",
        f"REALITY_PUBLIC_KEY={r['tls']['reality']['public_key']}",
        f"REALITY_SHORT_ID={r['tls']['reality']['short_id']}",
    ]
    if r.get("bind_interface"):
        lines.append(f"REALITY_BIND_INTERFACE={r['bind_interface']}")
else:
    print("ВНИМАНИЕ: в живом конфиге нет Reality-канала, ключи REALITY_* заполни вручную (см. secrets.env.example)", file=sys.stderr)
open(out, "w").write("\n".join(lines) + "\n")
PY
chmod 600 "$OUT"
echo "записано: $OUT (права 600). Перенеси на другой Mac через менеджер паролей или AirDrop, не через git."
