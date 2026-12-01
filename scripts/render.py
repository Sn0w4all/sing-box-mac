#!/usr/bin/env python3
"""Рендер шаблонов. Вызывается из install.sh и tests/run.sh.

  render.py json ШАБЛОН ВЫХОД secrets.env      - подставляет секреты в JSON (*_PORT -> число)
  render.py text ШАБЛОН ВЫХОД КЛЮЧ=ЗНАЧЕНИЕ... - подставляет __КЛЮЧ__ в обычный текст (plist)
"""
import json
import re
import sys

REQUIRED = [
    "VPS_HOST", "VPS_PORT", "VLESS_UUID", "VLESS_SNI", "GRPC_SERVICE_NAME",
    "REALITY_PORT", "REALITY_UUID", "REALITY_SNI", "REALITY_PUBLIC_KEY", "REALITY_SHORT_ID",
]
HYSTERIA2_REQUIRED = ("HYSTERIA2_PORT", "HYSTERIA2_SNI", "HYSTERIA2_PASSWORD", "HYSTERIA2_OBFS_PASSWORD")
HYSTERIA2_TAG = "vps-hysteria2"
BIND_INTERFACES = ("REALITY_BIND_INTERFACE", "HYSTERIA2_BIND_INTERFACE")
OPTIONAL = {"VLESS_FLOW": "", **dict.fromkeys(BIND_INTERFACES, "")}
PORTS = [k for k in REQUIRED if k.endswith("_PORT")]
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
            if key in ("HYSTERIA2_PASSWORD", "HYSTERIA2_OBFS_PASSWORD") and value.startswith('"'):
                try:
                    env[key] = json.loads(value)
                except json.JSONDecodeError:
                    sys.exit(f"{path}:{n}: неверная JSON-строка для {key}")
            else:
                env[key] = value.strip('"').strip("'")
    missing = [k for k in REQUIRED if not env.get(k)]
    if any(env.get(k) for k in (*HYSTERIA2_REQUIRED, "HYSTERIA2_BIND_INTERFACE")):
        missing.extend(k for k in HYSTERIA2_REQUIRED if not env.get(k))
    if missing:
        sys.exit("в secrets.env не заполнено: " + ", ".join(missing))
    for key in PORTS:
        if not env[key].isdigit():
            sys.exit(f"{key} должен быть числом")
    port = env.get("HYSTERIA2_PORT")
    if port and (not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535):
        sys.exit("HYSTERIA2_PORT должен быть целым числом от 1 до 65535")
    return env


def without_hysteria2(config):
    outbounds = [
        {**outbound, "outbounds": [tag for tag in outbound["outbounds"] if tag != HYSTERIA2_TAG]}
        if outbound.get("type") == "selector" and outbound.get("tag") == "proxy" else outbound
        for outbound in config["outbounds"]
        if outbound.get("tag") != HYSTERIA2_TAG
    ]
    return {**config, "outbounds": outbounds}


def subst(obj, env):
    if isinstance(obj, dict):
        return {
            k: subst(v, env)
            for k, v in obj.items()
            if not any(v == f"__{name}__" and not env[name] for name in BIND_INTERFACES)
        }
    if isinstance(obj, list):
        return [subst(v, env) for v in obj]
    if isinstance(obj, str) and PLACEHOLDER.fullmatch(obj):
        key = obj[2:-2]
        if key not in env:
            sys.exit(f"неизвестный плейсхолдер {obj}")
        return int(env[key]) if key in PORTS or key == "HYSTERIA2_PORT" else env[key]
    return obj


def main(argv):
    if len(argv) < 4 or argv[0] not in ("json", "text"):
        sys.exit(__doc__)
    mode, src, dst = argv[0], argv[1], argv[2]
    if mode == "json":
        env = read_env(argv[3])
        with open(src, encoding="utf-8") as f:
            data = json.load(f)
        if not env.get("HYSTERIA2_PORT") and "outbounds" in data:
            data = without_hysteria2(data)
        config = subst(data, env)
        with open(dst, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
            f.write("\n")
    else:
        pairs = dict(a.split("=", 1) for a in argv[3:])
        with open(src, encoding="utf-8") as f:
            text = f.read()
        for k, v in pairs.items():
            text = text.replace(f"__{k}__", v)
        left = sorted(set(PLACEHOLDER.findall(text)))
        if left:
            sys.exit(f"остались неподставленные плейсхолдеры в {src}: {left}")
        with open(dst, "w", encoding="utf-8") as f:
            f.write(text)


if __name__ == "__main__":
    main(sys.argv[1:])
