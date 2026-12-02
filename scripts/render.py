#!/usr/bin/env python3
"""Рендер шаблонов. Вызывается из install.sh и tests/run.sh.

  render.py json ШАБЛОН ВЫХОД secrets.env [КЛЮЧ=ЗНАЧЕНИЕ...] - рендер профиля sing-box
  render.py text ШАБЛОН ВЫХОД КЛЮЧ=ЗНАЧЕНИЕ... - подставляет __КЛЮЧ__ в обычный текст (plist)
"""
from html import escape
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

REQUIRED = [
    "VPS_HOST", "VPS_PORT", "VLESS_UUID", "VLESS_SNI", "GRPC_SERVICE_NAME",
    "REALITY_PORT", "REALITY_UUID", "REALITY_SNI", "REALITY_PUBLIC_KEY", "REALITY_SHORT_ID",
]
HYSTERIA2_REQUIRED = ("HYSTERIA2_PORT", "HYSTERIA2_SNI", "HYSTERIA2_PASSWORD", "HYSTERIA2_OBFS_PASSWORD")
GECKO_REQUIRED = (
    "GECKO_SERVER", "GECKO_PORT", "GECKO_PASSWORD", "GECKO_OBFS_PASSWORD", "GECKO_SERVER_NAME",
)
OPTIONAL_GROUPS = (
    (HYSTERIA2_REQUIRED, ("HYSTERIA2_BIND_INTERFACE",)),
    (GECKO_REQUIRED, ("GECKO_BIND_INTERFACE",)),
    (("TAILSCALE_EXIT_NODE",), ("TAILSCALE_AUTH_KEY", "TAILSCALE_CONTROL_URL")),
)
EMPTY_FIELDS = {"REALITY_BIND_INTERFACE"} | {key for _, names in OPTIONAL_GROUPS for key in names}
OPTIONAL = {"VLESS_FLOW": "", **dict.fromkeys(EMPTY_FIELDS, "")}
PASSWORDS = {
    "HYSTERIA2_PASSWORD", "HYSTERIA2_OBFS_PASSWORD", "GECKO_PASSWORD", "GECKO_OBFS_PASSWORD",
    "TAILSCALE_AUTH_KEY",
}
LEGACY_PORTS = ("VPS_PORT", "REALITY_PORT")
OPTIONAL_PORTS = ("HYSTERIA2_PORT", "GECKO_PORT")
PLACEHOLDER = re.compile(r"__[A-Z_][A-Z0-9_]*__")


def read_env(path):
    env = dict(OPTIONAL)
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                sys.exit(f"{path}:{n}: ожидалось КЛЮЧ=ЗНАЧЕНИЕ")
            k, v = line.split("=", 1)
            key, value = k.strip(), v.strip()
            if key in PASSWORDS and value.startswith('"'):
                try:
                    env[key] = json.loads(value)
                except json.JSONDecodeError:
                    sys.exit(f"{path}:{n}: неверная JSON-строка для {key}")
            else:
                env[key] = value.strip('"').strip("'")
    missing = [k for k in REQUIRED if not env.get(k)]
    for required, optional in OPTIONAL_GROUPS:
        if any(env.get(key) for key in (*required, *optional)):
            missing.extend(key for key in required if not env.get(key))
    if missing:
        sys.exit("в secrets.env не заполнено: " + ", ".join(missing))
    for key in LEGACY_PORTS:
        if not env[key].isdigit():
            sys.exit(f"{key} должен быть числом")
    for key in OPTIONAL_PORTS:
        port = env.get(key)
        if port and (not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535):
            sys.exit(f"{key} должен быть целым числом от 1 до 65535")
    if env["TAILSCALE_CONTROL_URL"]:
        try:
            control = urlsplit(env["TAILSCALE_CONTROL_URL"])
            if control.scheme != "https" or not control.hostname or control.username is not None:
                raise ValueError
        except ValueError:
            sys.exit("TAILSCALE_CONTROL_URL должен быть HTTPS URL без учётных данных")
    return env


def active_profile(config, env, awg_enabled):
    disabled = {
        tag
        for tag, enabled in (
            ("vps-hysteria2", env.get("HYSTERIA2_PORT")),
            ("vps-amneziawg", awg_enabled),
            ("vps-tailscale", env.get("TAILSCALE_EXIT_NODE")),
            ("vps-hysteria2-gecko", env.get("GECKO_PORT")),
        )
        if not enabled
    }
    outbounds = [
        {**outbound, "outbounds": [tag for tag in outbound["outbounds"] if tag not in disabled]}
        if outbound.get("type") == "selector" and outbound.get("tag") == "proxy" else outbound
        for outbound in config["outbounds"]
        if outbound.get("tag") not in disabled
    ]
    endpoints = [entry for entry in config.get("endpoints", []) if entry.get("tag") not in disabled]
    filtered = {key: value for key, value in config.items() if key != "endpoints"}
    return {**filtered, "outbounds": outbounds, **({"endpoints": endpoints} if endpoints else {})}


def include(value, env):
    if isinstance(value, str) and PLACEHOLDER.fullmatch(value):
        key = value[2:-2]
        return key not in EMPTY_FIELDS or bool(env[key])
    return True


def subst(obj, env):
    if isinstance(obj, dict):
        return {
            k: subst(v, env)
            for k, v in obj.items()
            if include(v, env)
        }
    if isinstance(obj, list):
        return [subst(v, env) for v in obj]
    if isinstance(obj, str) and PLACEHOLDER.fullmatch(obj):
        key = obj[2:-2]
        if key not in env:
            sys.exit(f"неизвестный плейсхолдер {obj}")
        return int(env[key]) if key in (*LEGACY_PORTS, *OPTIONAL_PORTS) else env[key]
    return obj


def main(argv):
    if len(argv) < 4 or argv[0] not in ("json", "text"):
        sys.exit(__doc__)
    mode, src, dst = argv[0], argv[1], argv[2]
    if mode == "json":
        env = read_env(argv[3])
        render_options = dict(option.split("=", 1) for option in argv[4:])
        tailscale_state = Path(render_options.get("TAILSCALE_STATE_DIR", Path(dst).resolve().parent / "tailscale"))
        env = {
            **env,
            "TAILSCALE_STATE_DIR": str(tailscale_state),
            "TAILSCALE_TAILDROP_DIR": str(tailscale_state / "Taildrop"),
        }
        with open(src, encoding="utf-8") as f:
            data = json.load(f)
        if "outbounds" in data:
            data = active_profile(data, env, render_options.get("AWG_ENABLED") == "1")
        config = subst(data, env)
        with open(dst, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
            f.write("\n")
    else:
        pairs = dict(a.split("=", 1) for a in argv[3:])
        with open(src, encoding="utf-8") as f:
            text = f.read()
        for k, v in pairs.items():
            value = escape(v, quote=False) if src.endswith(".plist.template") else v
            text = text.replace(f"__{k}__", value)
        left = sorted(set(PLACEHOLDER.findall(text)))
        if left:
            sys.exit(f"остались неподставленные плейсхолдеры в {src}: {left}")
        with open(dst, "w", encoding="utf-8") as f:
            f.write(text)


if __name__ == "__main__":
    main(sys.argv[1:])
