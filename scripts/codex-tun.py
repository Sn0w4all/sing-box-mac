#!/usr/bin/env python3
import argparse
import concurrent.futures
import ipaddress
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/codex-tun.json"
SERVICE_ROOT = Path("/Library/Application Support/CodexTUN")
SING_BOX = str(ROOT / "bin/sing-box") if ROOT == SERVICE_ROOT else "/opt/homebrew/bin/sing-box"
SUDO = "/usr/bin/sudo"
CURL = "/usr/bin/curl"
PROXY = "socks5h://127.0.0.1:7890"
KG_IP = ipaddress.IPv4Address("185.224.208.129")
TUN_ADDRESS = "198.18.222.1"
TARGET_IP = "1.1.1.1"
CONTROL_IP = "1.0.0.1"


def tun_active():
    output = subprocess.check_output(["/sbin/ifconfig"], text=True, timeout=3)
    return any(line.split()[:2] in (["inet", TUN_ADDRESS], ["inet", "172.28.222.1"])
               for line in output.splitlines())


def internet_interface(destination=TARGET_IP):
    result = subprocess.run(
        ["/sbin/route", "-n", "get", destination], capture_output=True, text=True, timeout=3,
    )
    match = re.search(r"^\s*interface:\s*(\S+)", result.stdout, re.MULTILINE)
    return match[1] if match else ""


def public_ip(label, curl=CURL, proxy="", address=CONTROL_IP):
    try:
        result = subprocess.run(
            [str(curl), "-q", "-4", "-fsS", "--connect-timeout", "5", "--max-time", "8",
             "--proxy", proxy, "--noproxy", "" if proxy else "*",
             "--write-out", "\nprobe_connect=%{time_connect}\nprobe_tls=%{time_appconnect}\n",
             f"https://{address}/cdn-cgi/trace"],
            check=True, capture_output=True, text=True, timeout=9,
        )
        values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        return ipaddress.IPv4Address(values["ip"])
    except subprocess.CalledProcessError as error:
        detail = ""
        if error.returncode == 28:
            data = dict(line.split("=", 1) for line in error.stdout.splitlines() if "=" in line)
            if data.get("probe_connect") == "0.000000":
                detail = " до установления TCP"
            elif data.get("probe_tls") == "0.000000":
                detail = " во время TLS"
            else:
                detail = " при ожидании HTTP-ответа"
        raise RuntimeError(f"{label}: curl завершился с кодом {error.returncode}{detail}") from error
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"{label}: истекло время ожидания") from error
    except (KeyError, ValueError) as error:
        raise RuntimeError(f"{label}: сервис не вернул IPv4") from error


def create_probe(directory):
    # Keep the normal curl control on a different executable path.
    probe = Path(directory).resolve() / f"kg-{Path(directory).name}"
    shutil.copyfile(CURL, probe)
    probe.chmod(0o700)
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", probe],
                   check=True, capture_output=True, timeout=5)
    subprocess.run([probe, "--version"], check=True, stdout=subprocess.DEVNULL, timeout=5)
    return probe


def check_config(config):
    subprocess.run(
        [SING_BOX, "check", "-c", "/dev/stdin"], input=config, text=True, check=True, timeout=5,
    )


def wait_for_tun(process):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"sing-box завершился при запуске, код {process.returncode}")
        if tun_active() and internet_interface().startswith("utun"):
            return
        time.sleep(0.2)
    raise RuntimeError("маршрут через новый utun не появился")


def verify_routes(probe, direct_before):
    if public_ip("Основной SOCKS при активном TUN", proxy=PROXY) != KG_IP:
        raise RuntimeError("основной прокси перестал выходить через KG")
    print("Основной SOCKS: KG подтверждён.", flush=True)
    checks = (
        ("Контрольный прямой маршрут", CURL, CONTROL_IP, direct_before),
        ("Маршрут тестового процесса", probe, TARGET_IP, KG_IP),
    )
    errors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        pending = [
            (label, expected, executor.submit(public_ip, label, curl, address=address))
            for label, curl, address, expected in checks
        ]
        for label, expected, result in pending:
            try:
                if result.result() != expected:
                    raise RuntimeError(f"{label}: получен неожиданный IP")
                print(f"{label}: подтверждён.", flush=True)
            except RuntimeError as error:
                errors.append(str(error))
    if errors:
        raise RuntimeError(" | ".join(errors))


def trial_diagnostic(path):
    # Only describe the two synthetic targets. Do not print other connections
    # or user process paths from the temporary daemon log.
    events = {address: set() for address in (TARGET_IP, CONTROL_IP)}
    connections = {}
    with path.open(errors="replace") as log:
        for line in log:
            line = re.sub(r"\x1b\[[0-9;]*m", "", line)
            event_id = re.search(r"\[(\d+) [^\]]+\]", line)
            if event_id is None:
                continue
            key = event_id[1]
            for address in events:
                if f" {address}:443" in line:
                    connections[key] = address
                    events[address].add("TUN")
            if key not in connections:
                continue
            labels = events[connections[key]]
            for needle, label in (
                ("outbound/socks[kg]", "SOCKS KG"),
                ("outbound/direct[direct]", "direct"),
                ("found process path: ", "процесс определён"),
                ("no route to host", "нет маршрута"),
                ("i/o timeout", "таймаут"),
            ):
                if needle in line:
                    labels.add(label)
    for address, labels in events.items():
        summary = ", ".join(sorted(labels)) if labels else "записей TUN нет"
        print(f"Диагностика {address}: {summary}", file=sys.stderr)


def render_config(probe, interface, ipv6, trial):
    config = json.loads(CONFIG.read_text())
    inbound, = config["inbounds"]
    if not ipv6:
        inbound["address"] = [prefix for prefix in inbound["address"] if ":" not in prefix]
        inbound["route_exclude_address"] = [
            prefix for prefix in inbound["route_exclude_address"] if ":" not in prefix
        ]
    config["route"]["rules"].append(
        {"process_path": [str(probe)], "action": "route", "outbound": "kg"}
    )
    config["route"]["rules"].append(
        {"process_name": [probe.name], "action": "route", "outbound": "kg"}
    )
    config["route"].pop("auto_detect_interface")
    config["outbounds"][1]["bind_interface"] = interface
    if trial:
        config["log"]["level"] = "debug"
    return json.dumps(config)


def stop(process):
    if process.poll() is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(
                f"остановка TUN не подтверждена, проверь sudo-процесс {process.pid}"
            ) from error
    if tun_active():
        raise RuntimeError("интерфейс TUN остался активен, останови процесс sing-box с конфигом codex-tun")


def interrupt(_signum, _frame):
    raise KeyboardInterrupt


def run_tun(config, probe, direct_before, seconds, log=None):
    command = [SING_BOX, "run", "--disable-color", "-c", "/dev/stdin"]
    if os.geteuid() != 0:
        command = [SUDO, "-n", "--", *command]
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE, stdout=log, stderr=log, text=True,
    )
    try:
        with process.stdin:
            process.stdin.write(config)
        wait_for_tun(process)
        verify_routes(probe, direct_before)
        print("TUN активен. Тестовый процесс вышел через KG, контрольный сохранил прямой IP.", flush=True)
        if seconds is None:
            print("Ctrl+C остановит TUN.", flush=True)
            process.wait()
        else:
            print(f"Проверка продлится ещё до {seconds} с. Для ранней остановки нажми Ctrl+C.", flush=True)
            try:
                process.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                return
        raise RuntimeError(f"sing-box остановился, код {process.returncode}")
    finally:
        stop(process)
        print("Интерфейс Codex TUN выключен.", flush=True)


def activate(mode, seconds):
    interface = internet_interface()
    if tun_active() or not re.fullmatch(r"en[0-9]+", interface):
        raise RuntimeError("нужен прямой исходный маршрут через en* без другого активного TUN")
    service = mode == "service"
    if service and (ROOT != SERVICE_ROOT or os.geteuid() != 0):
        raise RuntimeError("режим service запускается системным launchd")
    if not service and not sys.stdin.isatty():
        raise RuntimeError("для первого запуска нужен обычный Terminal с вводом пароля macOS")
    ipv6 = internet_interface("2606:4700:4700::1111") == interface
    with tempfile.TemporaryDirectory(prefix="codex-tun-") as directory:
        probe = create_probe(directory)
        trial = mode == "trial"
        rendered = render_config(probe, interface, ipv6, trial)
        check_config(rendered)
        if not service:
            subprocess.run([SUDO, "-v"], check=True)
        if internet_interface() != interface:
            raise RuntimeError("сетевой интерфейс изменился до запуска TUN")
        direct_before = public_ip("Исходный прямой маршрут")
        if direct_before == KG_IP or public_ip("Исходный SOCKS", proxy=PROXY) != KG_IP:
            raise RuntimeError("до запуска должны работать оба исходных маршрута: прямой и KG")
        print(f"Физический интерфейс: {interface}. IPv6 TUN: {'включён' if ipv6 else 'пропущен'}.",
              flush=True)
        if not trial:
            run_tun(rendered, probe, direct_before, None)
            return
        log_path = Path(directory) / "trial.log"
        with log_path.open("w") as log:
            try:
                run_tun(rendered, probe, direct_before, seconds, log)
            except (OSError, RuntimeError, subprocess.SubprocessError):
                trial_diagnostic(log_path)
                raise


def main():
    parser = argparse.ArgumentParser(description="Дополнительный TUN для ChatGPT и Codex на macOS")
    parser.add_argument("mode", choices=("check", "status", "trial", "run", "service"))
    parser.add_argument("--seconds", type=int, default=120, help="Длина trial после проверки маршрутов")
    args = parser.parse_args()
    if not 1 <= args.seconds <= 300:
        parser.error("--seconds должен быть между 1 и 300")

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    try:
        if args.mode == "check":
            check_config(CONFIG.read_text())
            for ipv6 in (False, True):
                check_config(render_config(Path("/private/tmp/check-only"), "en0", ipv6, True))
            print("Конфигурация Codex TUN прошла sing-box check.")
        elif args.mode == "status":
            print("Codex TUN: " + ("активен" if tun_active() else "выключен"))
        else:
            activate(args.mode, args.seconds)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"Codex TUN: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
