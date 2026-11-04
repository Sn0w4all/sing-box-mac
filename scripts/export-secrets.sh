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
o = next(x for x in json.load(open(src))["outbounds"] if x.get("type") == "vless")
lines = [
    "# Сгенерировано scripts/export-secrets.sh. НЕ коммитить. Хранить в менеджере паролей.",
    f"VPS_HOST={o['server']}",
    f"VPS_PORT={o['server_port']}",
    f"VLESS_UUID={o['uuid']}",
    f"VLESS_SNI={o['tls']['server_name']}",
    f"GRPC_SERVICE_NAME={o['transport']['service_name']}",
    f"VLESS_FLOW={o.get('flow', '')}",
]
open(out, "w").write("\n".join(lines) + "\n")
PY
chmod 600 "$OUT"
echo "записано: $OUT (права 600). Перенеси на другой Mac через менеджер паролей или AirDrop, не через git."
