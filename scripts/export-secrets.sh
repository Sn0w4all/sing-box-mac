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
import json, os, sys
src, out = sys.argv[1], sys.argv[2]
with open(src, encoding="utf-8") as profile_file:
    profile = json.load(profile_file)
obs = profile["outbounds"]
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
h = next((o for o in obs if o.get("tag") == "vps-hysteria2"), None)
if h:
    obfs = h.get("obfs") or {}
    tls = h.get("tls") or {}
    if (h.get("type") != "hysteria2" or h.get("server") != g["server"] or not h.get("server_port")
            or h.get("server_ports") or obfs.get("type") != "salamander"
            or not tls.get("enabled") or tls.get("insecure")):
        sys.exit("Экспорт поддерживает Hysteria2 на том же VPS с фиксированным портом, Salamander и проверкой TLS")
    lines += [
        f"HYSTERIA2_PORT={h['server_port']}",
        f"HYSTERIA2_SNI={tls['server_name']}",
        f"HYSTERIA2_PASSWORD={json.dumps(h['password'], ensure_ascii=False)}",
        f"HYSTERIA2_OBFS_PASSWORD={json.dumps(obfs['password'], ensure_ascii=False)}",
    ]
    if h.get("bind_interface"):
        lines.append(f"HYSTERIA2_BIND_INTERFACE={h['bind_interface']}")
gecko = next((item for item in obs if item.get("tag") == "vps-hysteria2-gecko"), None)
if gecko:
    obfs, tls = gecko.get("obfs") or {}, gecko.get("tls") or {}
    if (gecko.get("type") != "hysteria2" or not gecko.get("server_port")
            or gecko.get("server_ports") or obfs.get("type") != "gecko"
            or not tls.get("enabled") or tls.get("insecure")):
        sys.exit("Экспорт поддерживает Hysteria2 Gecko с фиксированным портом и проверкой TLS")
    lines += [
        f"GECKO_SERVER={gecko['server']}",
        f"GECKO_PORT={gecko['server_port']}",
        f"GECKO_SERVER_NAME={tls['server_name']}",
        f"GECKO_PASSWORD={json.dumps(gecko['password'], ensure_ascii=False)}",
        f"GECKO_OBFS_PASSWORD={json.dumps(obfs['password'], ensure_ascii=False)}",
    ]
    if gecko.get("bind_interface"):
        lines.append(f"GECKO_BIND_INTERFACE={gecko['bind_interface']}")
tailscale = next((item for item in profile.get("endpoints", []) if item.get("tag") == "vps-tailscale"), None)
if tailscale:
    lines.append(f"TAILSCALE_EXIT_NODE={tailscale['exit_node']}")
    if tailscale.get("auth_key"):
        lines.append(f"TAILSCALE_AUTH_KEY={json.dumps(tailscale['auth_key'], ensure_ascii=False)}")
    if tailscale.get("control_url"):
        lines.append(f"TAILSCALE_CONTROL_URL={tailscale['control_url']}")
if any(item.get("tag") == "vps-amneziawg" for item in obs):
    print("AmneziaWG: перенеси профиль mihomo.json отдельно и передай через --mihomo-config", file=sys.stderr)
with open(out, "w", encoding="utf-8") as output:
    os.fchmod(output.fileno(), 0o600)
    output.write("\n".join(lines) + "\n")
PY
echo "записано: $OUT (права 600). Перенеси на другой Mac через менеджер паролей или AirDrop, не через git."
