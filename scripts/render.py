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
PORTS = [k for k in REQUIRED if k.endswith("_PORT")]
OPTIONAL = {"VLESS_FLOW": "", "REALITY_BIND_INTERFACE": ""}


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
            env[k.strip()] = v.strip().strip('"').strip("'")
    missing = [k for k in REQUIRED if not env.get(k)]
    if missing:
        sys.exit("в secrets.env не заполнено: " + ", ".join(missing))
    for k in PORTS:
        if not env[k].isdigit():
            sys.exit(f"{k} должен быть числом")
    return env


def subst(obj, env):
    if isinstance(obj, dict):
        return {
            k: subst(v, env)
            for k, v in obj.items()
            if v != "__REALITY_BIND_INTERFACE__" or env["REALITY_BIND_INTERFACE"]
        }
    if isinstance(obj, list):
        return [subst(v, env) for v in obj]
    if isinstance(obj, str) and re.fullmatch(r"__[A-Z_]+__", obj):
        key = obj[2:-2]
        if key not in env:
            sys.exit(f"неизвестный плейсхолдер {obj}")
        return int(env[key]) if key in PORTS else env[key]
    return obj


def main(argv):
    if len(argv) < 4 or argv[0] not in ("json", "text"):
        sys.exit(__doc__)
    mode, src, dst = argv[0], argv[1], argv[2]
    if mode == "json":
        env = read_env(argv[3])
        with open(src, encoding="utf-8") as f:
            data = json.load(f)
        with open(dst, "w", encoding="utf-8") as f:
            json.dump(subst(data, env), f, indent=2, ensure_ascii=False)
            f.write("\n")
    else:
        pairs = dict(a.split("=", 1) for a in argv[3:])
        with open(src, encoding="utf-8") as f:
            text = f.read()
        for k, v in pairs.items():
            text = text.replace(f"__{k}__", v)
        left = sorted(set(re.findall(r"__[A-Z_]+__", text)))
        if left:
            sys.exit(f"остались неподставленные плейсхолдеры в {src}: {left}")
        with open(dst, "w", encoding="utf-8") as f:
            f.write(text)


if __name__ == "__main__":
    main(sys.argv[1:])
