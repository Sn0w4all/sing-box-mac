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
from typing import NamedTuple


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
IPV6_CONTROL_IP = "2606:4700:4700::1111"
IPV6_PROBE_HOST = "chatgpt.com"
NETWORK_POLL_SECONDS = 5


class NetworkSignature(NamedTuple):
    interface: str
    service: str
    gateway: str
    ipv6_gateway: str


def scutil_value(key):
    result = subprocess.run(
        ["/usr/sbin/scutil"], input=f"show {key}\nquit\n",
        capture_output=True, text=True, check=True, timeout=3,
    )
    return result.stdout


def network_signature():
    try:
        ipv4, ipv6 = (
            dict(re.findall(r"^\s*(PrimaryInterface|PrimaryService|Router)\s*:\s*(\S+)",
                            scutil_value(f"State:/Network/Global/{family}"), re.MULTILINE))
            for family in ("IPv4", "IPv6")
        )
    except (OSError, subprocess.SubprocessError):
        return None
    interface = ipv4.get("PrimaryInterface", "")
    gateway = ipv4.get("Router", "")
    if not re.fullmatch(r"en[0-9]+", interface) or not gateway:
        return None
    ipv6_gateway = ipv6.get("Router", "") if ipv6.get("PrimaryInterface") == interface else ""
    return NetworkSignature(interface, ipv4.get("PrimaryService", ""), gateway, ipv6_gateway)


def network_description(network):
    if network is None:
        return "физический маршрут не определён"
    ipv6 = "доступен" if network.ipv6_gateway else "не определён"
    return f"{network.interface}, IPv6 {ipv6}"


def watch_network(process, baseline, recover):
    reported = pending = baseline
    while True:
        try:
            process.wait(timeout=NETWORK_POLL_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        else:
            return False

        current = network_signature()
        if current != pending:
            pending = current
            continue
        if current == reported:
            continue
        reported = current
        print(f"Codex TUN: изменился физический маршрут ({network_description(current)}).", flush=True)
        if baseline is None:
            baseline = current
        elif recover and current is not None and current != baseline:
            return True


def owned_tun_interface():
    output = subprocess.check_output(["/sbin/ifconfig"], text=True, timeout=3)
    interface = ""
    for line in output.splitlines():
        head = re.match(r"^(\S+): flags=", line)
        if head:
            interface = head[1]
        if (re.fullmatch(r"utun[0-9]+", interface)
                and line.split()[:2] in (["inet", TUN_ADDRESS], ["inet", "172.28.222.1"])):
            return interface
    return ""


def tun_active():
    return bool(owned_tun_interface())


def internet_interface(destination=TARGET_IP, scope=None):
    command = ["/sbin/route", "-n", "get"]
    if ":" in destination:
        command.append("-inet6")
    if scope:
        command.extend(("-ifscope", scope))
    result = subprocess.run(
        [*command, destination], capture_output=True, text=True, timeout=3,
    )
    if result.returncode != 0:
        return ""
    match = re.search(r"^\s*interface:\s*(\S+)", result.stdout, re.MULTILINE)
    return match[1] if match else ""


def public_ip(label, curl=CURL, proxy="", address=CONTROL_IP, family=4):
    host = f"[{address}]" if ":" in address else address
    try:
        result = subprocess.run(
            [str(curl), "-q", f"-{family}", "-fsS", "--connect-timeout", "5", "--max-time", "8",
             "--proxy", proxy, "--noproxy", "" if proxy else "*",
             "--write-out", "\nprobe_connect=%{time_connect}\nprobe_tls=%{time_appconnect}\n",
             f"https://{host}/cdn-cgi/trace"],
            check=True, capture_output=True, text=True, timeout=9,
        )
        values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        return ipaddress.ip_address(values["ip"])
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
        raise RuntimeError(f"{label}: сервис не вернул IP-адрес") from error


def create_probe(directory):
    # Keep the normal curl control on a different executable path.
    probe = Path(directory).resolve() / f"kg-{Path(directory).name}"
    shutil.copyfile(CURL, probe)
    probe.chmod(0o700)
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", probe],
                   check=True, capture_output=True, timeout=5)
    subprocess.run([probe, "--version"], check=True, stdout=subprocess.DEVNULL, timeout=5)
    return probe


def check_config(config, sing_box=SING_BOX):
    subprocess.run(
        [sing_box, "check", "-c", "/dev/stdin"], input=config, text=True, check=True, timeout=5,
    )


def wait_for_tun(process):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"sing-box завершился при запуске, код {process.returncode}")
        interface = owned_tun_interface()
        if (interface and internet_interface() == interface
                and internet_interface(IPV6_CONTROL_IP) == interface):
            return
        time.sleep(0.2)
    raise RuntimeError("маршруты IPv4 и IPv6 через новый utun не появились")


def verify_routes(probe, direct_before, direct_ipv6_before=None):
    if public_ip("Основной SOCKS при активном TUN", proxy=PROXY) != KG_IP:
        raise RuntimeError("основной прокси перестал выходить через KG")
    print("Основной SOCKS: KG подтверждён.", flush=True)
    checks = [
        ("Контрольный прямой маршрут", CURL, CONTROL_IP, direct_before, 4),
        ("Маршрут тестового процесса", probe, TARGET_IP, KG_IP, 4),
    ]
    if direct_ipv6_before is not None:
        checks.extend((
            ("Контрольный прямой IPv6", CURL, IPV6_CONTROL_IP, direct_ipv6_before, 6),
            ("Тестовый процесс: ChatGPT по IPv6", probe, IPV6_PROBE_HOST, KG_IP, 6),
        ))
    errors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(checks)) as executor:
        pending = [
            (label, expected, executor.submit(public_ip, label, curl, address=address, family=family))
            for label, curl, address, expected, family in checks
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
    # Only describe the known synthetic targets. Do not print other connections
    # or user process paths from the temporary daemon log.
    events = {address: set() for address in (TARGET_IP, CONTROL_IP, IPV6_CONTROL_IP)}
    connections = {}
    with path.open(errors="replace") as log:
        for line in log:
            line = re.sub(r"\x1b\[[0-9;]*m", "", line)
            event_id = re.search(r"\[(\d+) [^\]]+\]", line)
            if event_id is None:
                continue
            key = event_id[1]
            for address in events:
                if f" {address}:443" in line or f" [{address}]:443" in line:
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


def render_config(probe, interface, trial):
    config = json.loads(CONFIG.read_text())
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
    deadline = time.monotonic() + 3
    while tun_active():
        if time.monotonic() >= deadline:
            raise RuntimeError("интерфейс TUN остался активен, останови процесс sing-box с конфигом codex-tun")
        time.sleep(0.2)


def interrupt(_signum, _frame):
    raise KeyboardInterrupt


def run_tun(config, probe, direct_before, seconds, log=None, *,
            service=False, baseline=None, recover_network=False, direct_ipv6_before=None):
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
        verify_routes(probe, direct_before, direct_ipv6_before)
        print("TUN активен. Тестовый процесс вышел через KG, контрольный сохранил прямой IP.", flush=True)
        if service:
            print(f"Codex TUN ready pid={os.getpid()}", flush=True)
            if watch_network(process, baseline, recover_network):
                # KeepAlive starts a fresh instance after the old TUN is removed.
                print("Codex TUN: ожидается перезапуск через launchd.", flush=True)
                return
        elif seconds is None:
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


def activate(mode, seconds, recover_network=False):
    interface = internet_interface()
    if tun_active() or not re.fullmatch(r"en[0-9]+", interface):
        raise RuntimeError("нужен прямой исходный маршрут через en* без другого активного TUN")
    service = mode == "service"
    if service and (ROOT != SERVICE_ROOT or os.geteuid() != 0):
        raise RuntimeError("режим service запускается системным launchd")
    if not service and not sys.stdin.isatty():
        raise RuntimeError("для первого запуска нужен обычный Terminal с вводом пароля macOS")
    native_ipv6 = internet_interface(IPV6_CONTROL_IP, scope=interface) == interface
    with tempfile.TemporaryDirectory(prefix="codex-tun-") as directory:
        probe = create_probe(directory)
        trial = mode == "trial"
        rendered = render_config(probe, interface, trial)
        check_config(rendered)
        if not service:
            subprocess.run([SUDO, "-v"], check=True)
        if internet_interface() != interface:
            raise RuntimeError("сетевой интерфейс изменился до запуска TUN")
        direct_before = public_ip("Исходный прямой маршрут")
        if direct_before == KG_IP or public_ip("Исходный SOCKS", proxy=PROXY) != KG_IP:
            raise RuntimeError("до запуска должны работать оба исходных маршрута: прямой и KG")
        direct_ipv6_before = None
        if native_ipv6:
            direct_ipv6_before = public_ip("Исходный прямой IPv6", address=IPV6_CONTROL_IP, family=6)
        baseline = network_signature() if service else None
        current_native_ipv6 = internet_interface(IPV6_CONTROL_IP, scope=interface) == interface
        if internet_interface() != interface or current_native_ipv6 != native_ipv6:
            raise RuntimeError("сетевой маршрут изменился до запуска TUN")
        print(f"Физический интерфейс: {interface}. TUN IPv4/IPv6 включён.", flush=True)
        if not trial:
            run_tun(rendered, probe, direct_before, None, service=service, baseline=baseline,
                    recover_network=recover_network, direct_ipv6_before=direct_ipv6_before)
            return
        log_path = Path(directory) / "trial.log"
        with log_path.open("w") as log:
            try:
                run_tun(rendered, probe, direct_before, seconds, log, direct_ipv6_before=direct_ipv6_before)
            except (OSError, RuntimeError, subprocess.SubprocessError):
                trial_diagnostic(log_path)
                raise


def main():
    parser = argparse.ArgumentParser(description="Дополнительный TUN для ChatGPT и Codex на macOS")
    parser.add_argument("mode", choices=("check", "status", "trial", "run", "service"))
    parser.add_argument("--seconds", type=int, default=120, help="Длина trial после проверки маршрутов")
    parser.add_argument("--sing-box", type=Path, help="Путь к бинарнику для проверки конфигурации")
    parser.add_argument("--recover-network", action="store_true",
                        help="Перезапускать службу после подтверждённой смены сети")
    args = parser.parse_args()
    if not 1 <= args.seconds <= 300:
        parser.error("--seconds должен быть между 1 и 300")
    if args.sing_box is not None and (args.mode != "check" or not args.sing_box.is_absolute()):
        parser.error("--sing-box требует абсолютный путь и режим check")
    if args.recover_network and args.mode != "service":
        parser.error("--recover-network требует режим service")

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    try:
        if args.mode == "check":
            sing_box = str(args.sing_box) if args.sing_box is not None else SING_BOX
            check_config(CONFIG.read_text(), sing_box)
            check_config(render_config(Path("/private/tmp/check-only"), "en0", True), sing_box)
            print("Конфигурация Codex TUN прошла sing-box check.")
        elif args.mode == "status":
            interface = owned_tun_interface()
            print("Codex TUN: " + ("активен" if interface else "выключен"))
            if interface:
                for family, address in ((4, TARGET_IP), (6, IPV6_CONTROL_IP)):
                    coverage = "через TUN" if internet_interface(address) == interface else "вне TUN"
                    print(f"  IPv{family}: {coverage}")
            print("Физический маршрут: " + network_description(network_signature()))
        else:
            activate(args.mode, args.seconds, args.recover_network)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"Codex TUN: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
