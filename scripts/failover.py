#!/usr/bin/env python3
"""Select a healthy sing-box outbound and record client-side status."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

PROBES = ("https://www.gstatic.com/generate_204", "https://cp.cloudflare.com/generate_204")
OUTAGES = ("all_down", "engine_down")
REQUEST_ERRORS = (URLError, OSError, ValueError, AttributeError, TypeError)


def read_json(path):
    try:
        with path.open(encoding="utf-8") as source:
            data = json.load(source)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


class StateStore:
    def __init__(self, directory):
        self.directory = directory
        self.path = directory / "state.json"

    def load(self):
        return {
            "checked_at": None, "mode": "auto", "manual_target": None,
            "selected": None, "health": "unknown", "channels": {},
            "pending_alerts": 0, "notifications_enabled": False, "outbox": [],
            **read_json(self.path),
        }

    @contextmanager
    def lock(self):
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (self.directory / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def save(self, state):
        snapshot = {**state, "pending_alerts": len(state["outbox"])}
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.directory, delete=False
        ) as output:
            temporary = Path(output.name)
            try:
                json.dump(snapshot, output, ensure_ascii=False)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)


class Selector:
    def __init__(self, api):
        address = urlsplit(api)
        if address.scheme != "http" or address.hostname not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("Clash API должен использовать loopback HTTP")
        self.api = api.rstrip("/")

    def request(self, path, payload=None, timeout=3):
        request = Request(self.api + path)
        if payload is not None:
            request.method = "PUT"
            request.data = json.dumps(payload).encode()
            request.add_header("Content-Type", "application/json")
        with build_opener(ProxyHandler({})).open(request, timeout=timeout) as response:
            return json.load(response) if payload is None else None

    def current(self):
        selection = self.request("/proxies/proxy")
        if not isinstance(selection, dict) or selection.get("type") != "Selector":
            raise ValueError("Недоступен селектор proxy")
        channels = selection.get("all")
        current = selection.get("now")
        if (
            not isinstance(channels, list)
            or not channels
            or any(
                not isinstance(tag, str) or not tag.strip() or not tag.isprintable()
                for tag in channels
            )
            or len(set(channels)) != len(channels)
            or current not in channels
        ):
            raise ValueError("Некорректный список каналов селектора proxy")
        return current, channels

    def select(self, tag):
        self.request("/proxies/proxy", {"name": tag})
        return self.current()[0] == tag

    def delay(self, tag, url):
        query = urlencode({"url": url, "timeout": 5000})
        try:
            path_tag = quote(tag, safe="")
            value = self.request(f"/proxies/{path_tag}/delay?{query}", timeout=6).get("delay")
            return value if type(value) is int and value >= 0 else None
        except REQUEST_ERRORS:
            return None

    def check(self, channels):
        with ThreadPoolExecutor() as pool:
            calls = {
                tag: [pool.submit(self.delay, tag, url) for url in PROBES]
                for tag in channels
            }
            return {
                tag: min((value for call in results if (value := call.result()) is not None), default=None)
                for tag, results in calls.items()
            }


def measure(previous, delays, now, checked_at):
    fresh = checked_at is not None and 0 <= now - checked_at <= 90
    channels = {}
    for tag, delay in delays.items():
        old = previous.get(tag, {})
        healthy = delay is not None
        successes = old.get("successes", 0) if fresh else 0
        failures = old.get("failures", 0) if fresh else 0
        channels[tag] = {
            "delay_ms": delay, "last_ok_at": now if healthy else old.get("last_ok_at"),
            "successes": successes + 1 if healthy else 0,
            "failures": failures + 1 if not healthy else 0,
        }
    return channels


def choose(state, selected, channels, failures, successes):
    if state["mode"] == "manual":
        return state["manual_target"]
    healthy = [tag for tag, channel in channels.items() if channel["delay_ms"] is not None]
    if not healthy:
        return selected
    if channels[selected]["failures"] >= failures:
        return healthy[0]
    for tag, channel in channels.items():
        if tag == selected:
            break
        if channel["delay_ms"] is not None and channel["successes"] >= successes:
            return tag
    return selected


def health(channels, failures, previous):
    if all(channel["failures"] >= failures for channel in channels.values()):
        return "all_down"
    if previous in OUTAGES and all(channel["delay_ms"] is None for channel in channels.values()):
        return previous
    if any(channel["delay_ms"] is None for channel in channels.values()):
        return "degraded"
    return "healthy"


def cycle(selector, state, failures, successes, now):
    try:
        current, names = selector.current()
    except REQUEST_ERRORS:
        channels = {
            tag: {**channel, "delay_ms": None, "successes": 0, "failures": 0}
            for tag, channel in state["channels"].items()
        }
        return {**state, "checked_at": now, "health": "engine_down", "channels": channels}
    channels = measure(state["channels"], selector.check(names), now, state["checked_at"])
    updated = {
        **state, "checked_at": now, "channels": channels,
        "health": health(channels, failures, state["health"]),
    }
    if updated["mode"] == "manual" and updated["manual_target"] not in channels:
        updated = {**updated, "mode": "auto", "manual_target": None}
    target = choose(updated, current, channels, failures, successes)
    if target != current:
        try:
            if not selector.select(target):
                raise ValueError("selector did not confirm")
            current = target
        except REQUEST_ERRORS:
            print("Не удалось переключить селектор, повторю в следующем цикле", file=sys.stderr)
    return {**updated, "selected": current}


def transition(previous, current):
    before, after = previous["health"], current["health"]
    selected = current["selected"] or "—"
    if after == "engine_down" and before != after:
        return "локальный sing-box не отвечает"
    if after == "all_down" and before != after:
        return "все каналы недоступны"
    if after not in OUTAGES and before in OUTAGES:
        channel = current["channels"].get(current["selected"], {})
        if channel.get("delay_ms") is None:
            return f"доступен другой канал, выбранный канал {selected} недоступен"
        return f"связь восстановлена, канал {selected}"
    if previous["selected"] and previous["selected"] != current["selected"]:
        return f"переключено: {previous['selected']} -> {selected}"
    return None


def read_telegram(path):
    try:
        if path.stat().st_mode & 0o077:
            print("Оповещения Telegram отключены: для файла настроек нужны права 600", file=sys.stderr)
            return {}
    except FileNotFoundError:
        return {}
    config = read_json(path)
    token, chat_id = config.get("bot_token"), config.get("chat_id")
    if not isinstance(token, str) or not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token) or not chat_id:
        print("Оповещения Telegram отключены: проверь bot_token и chat_id", file=sys.stderr)
        return {}
    return config


def send_telegram(config, message):
    payload = json.dumps({"chat_id": config["chat_id"], "text": message}).encode()
    request = Request(
        f"https://api.telegram.org/bot{config['bot_token']}/sendMessage", data=payload,
        headers={"Content-Type": "application/json"},
    )
    with build_opener(ProxyHandler({})).open(request, timeout=5) as response:
        return json.load(response).get("ok") is True


def notify(command, config, message):
    try:
        if command:
            return subprocess.run(
                [command], input=message + "\n", text=True, timeout=6,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            ).returncode == 0
        return send_telegram(config, message)
    except (*REQUEST_ERRORS, subprocess.TimeoutExpired):
        return False


def save_and_notify(store, before, after, command, telegram, flush=True):
    after = {**after, "notifications_enabled": bool(command or telegram)}
    message = transition(before, after)
    if message:
        print(message)
        if command or telegram:
            prefix = f"sing-box · {socket.gethostname().split('.')[0]}"
            after = {**after, "outbox": [*after["outbox"], f"{prefix} · {message}"][-64:]}
    store.save(after)
    if flush and after["outbox"] and (command or telegram):
        if notify(command, telegram, after["outbox"][0]):
            store.save({**after, "outbox": after["outbox"][1:]})


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("порог должен быть больше нуля")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", nargs="?", default="cycle", choices=("cycle", "status", "select", "auto", "test-alert")
    )
    parser.add_argument("tag", nargs="?", help="тег канала из действующего селектора")
    parser.add_argument("--failures", type=positive, default=os.environ.get("CVPS_FAIL_N", "2"))
    parser.add_argument("--successes", type=positive, default=os.environ.get("CVPS_OK_N", "3"))
    args = parser.parse_args()
    if (args.action == "select") != bool(args.tag):
        parser.error("тег канала нужен только для команды select")
    root = Path.home() / ".config" / "claude-vps"
    store = StateStore(Path(os.environ.get("CVPS_STATE_DIR", root / "failover")))
    if args.action == "status":
        state = store.load()
        print(json.dumps({key: value for key, value in state.items() if key != "outbox"}, ensure_ascii=False))
        return
    selector = Selector(os.environ.get("CVPS_API", "http://127.0.0.1:9090"))
    command = os.environ.get("CVPS_NOTIFY_COMMAND")
    telegram = {} if command else read_telegram(Path(
        os.environ.get("CVPS_TELEGRAM_CONFIG", root / "telegram.json")
    ))
    if args.action == "test-alert":
        if not (command or telegram):
            raise SystemExit("Оповещения Telegram не настроены")
        message = f"sing-box · {socket.gethostname().split('.')[0]} · тестовое уведомление"
        if not notify(command, telegram, message):
            raise SystemExit("Telegram не подтвердил доставку")
        print("Telegram подтвердил доставку")
        return
    with store.lock():
        previous = store.load()
        if args.action == "auto":
            store.save({**previous, "mode": "auto", "manual_target": None})
            return
        if args.action == "select":
            try:
                current, channels = selector.current()
                if args.tag not in channels:
                    available = ", ".join(channels)
                    raise SystemExit(f"Канал {args.tag!r} отсутствует в селекторе. Доступны: {available}")
                if args.tag != current and not selector.select(args.tag):
                    raise ValueError("канал не выбран")
            except REQUEST_ERRORS:
                raise SystemExit(f"Не удалось выбрать {args.tag!r}")
            updated = {**previous, "mode": "manual", "manual_target": args.tag, "selected": args.tag}
            save_and_notify(store, {**previous, "selected": current}, updated, command, telegram, flush=False)
            return
        updated = cycle(selector, previous, args.failures, args.successes, int(time.time()))
        save_and_notify(store, previous, updated, command, telegram)


if __name__ == "__main__":
    main()
