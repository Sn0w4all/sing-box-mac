#!/usr/bin/env python3
"""Verify the local proxy path and preserve the selector across installation."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import json
from pathlib import Path
import subprocess
import sys
import time


PROBES = ("https://api.ipify.org", "https://1.0.0.1/cdn-cgi/trace")
CLASH = "http://127.0.0.1:9090/proxies/proxy"
PROXY = "socks5h://127.0.0.1:7890"


def curl(deadline, *arguments):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    timeout = min(4, remaining)
    try:
        result = subprocess.run(
            ["curl", "-q", *arguments[:-1], "-fsS", "--max-time", str(timeout), arguments[-1]],
            capture_output=True, text=True, check=False, timeout=timeout + 0.2,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def ipv4(value):
    try:
        return ipaddress.IPv4Address(value)
    except (ipaddress.AddressValueError, TypeError):
        return None


def probe(deadline):
    def lookup(url):
        output = curl(deadline, "-4", "--noproxy", "", "--proxy", PROXY, url)
        if output and url == PROBES[1]:
            output = next((line[3:] for line in output.splitlines() if line.startswith("ip=")), None)
        return ipv4(output)

    with ThreadPoolExecutor(max_workers=len(PROBES)) as pool:
        return {address for address in pool.map(lookup, PROBES) if address is not None}


def current(deadline):
    try:
        reply = json.loads(curl(deadline, "--noproxy", "*", CLASH) or "{}")
        if isinstance(reply, dict) and reply.get("type") == "Selector":
            tags = reply.get("all")
            if isinstance(tags, list) and reply.get("now") in tags:
                return reply["now"], tags
    except ValueError:
        pass
    return None, []


def select(tag, deadline):
    payload = json.dumps({"name": tag})
    response = curl(deadline, "-X", "PUT", "-d", payload, "-H", "Content-Type: application/json",
                    "--noproxy", "*", CLASH)
    return response is not None and current(deadline)[0] == tag


def read_object(path):
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def verify(deadline, expected):
    addresses = probe(deadline)
    if not addresses:
        return False
    if expected is None:
        return True
    if addresses == {expected}:
        return True
    print("Проба вернула IP, отличный от ожидаемого для профиля.", file=sys.stderr)
    return False


def accept(snapshot, deadline, expected):
    active, tags = current(deadline)
    manual = snapshot.get("manual")
    previous = snapshot.get("selected")
    if manual is not None and manual not in tags:
        print("Зафиксированный вручную канал отсутствует в новом профиле.", file=sys.stderr)
        return False
    candidates = [manual] if manual is not None else list(dict.fromkeys(
        [tag for tag in (previous, *tags) if tag in tags]
    ))
    for tag in candidates:
        if time.monotonic() >= deadline:
            break
        if (tag == active or select(tag, deadline)) and verify(deadline, expected):
            print(f"Сквозной выход через {tag} подтверждён.")
            return True
        active = None
    return False


def restore(snapshot, deadline):
    previous = snapshot.get("selected")
    active, tags = current(deadline)
    while not tags and time.monotonic() < deadline:
        time.sleep(0.2)
        active, tags = current(deadline)
    if previous is not None and previous != active:
        if previous not in tags or not select(previous, deadline):
            print("Прежний выбор селектора не подтверждён.", file=sys.stderr)
            return False
    return verify(deadline, ipv4(snapshot.get("ip")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("validate", "probe", "snapshot", "accept", "restore"))
    parser.add_argument("value", nargs="?")
    parser.add_argument("--expected")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if args.action in ("probe", "validate"):
        args.expected = args.value
    expected = ipv4(args.expected)
    if args.expected and expected is None:
        parser.error("ожидаемый адрес выхода должен быть IPv4")
    deadline = time.monotonic() + {"snapshot": 6, "restore": 10, "accept": 40}.get(args.action, 5)
    if args.action == "validate":
        return 0
    if args.action == "snapshot":
        state = read_object(Path(args.value))
        manual = state.get("manual_target") if state.get("mode") == "manual" else None
        if state.get("mode") == "manual" and (not isinstance(manual, str) or not manual):
            raise SystemExit("Некорректная ручная фиксация канала.")
        if args.offline:
            saved = state.get("selected")
            active = saved if isinstance(saved, str) and saved else None
            addresses = set()
        else:
            active = current(deadline)[0]
            addresses = probe(deadline) if active is not None else set()
        print(json.dumps({"selected": active, "manual": manual,
                          "ip": str(next(iter(addresses))) if len(addresses) == 1 else None}))
        return 0
    if args.action == "probe":
        success = verify(deadline, expected)
    else:
        snapshot = read_object(Path(args.value))
        success = accept(snapshot, deadline, expected) if args.action == "accept" else restore(snapshot, deadline)
    if not success:
        print("Сквозной HTTPS через локальный прокси не подтверждён.", file=sys.stderr)
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
