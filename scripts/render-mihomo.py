#!/usr/bin/env python3
"""Validate a standalone AmneziaWG client profile and write a private copy."""

import base64
import binascii
import ipaddress
import json
import os
import re
import sys


PROFILE_FIELDS = {
    "socks-port", "allow-lan", "bind-address", "mode", "tun", "dns", "log-level", "ipv6",
    "proxies", "rules",
}
PROXY_FIELDS = {
    "name", "type", "server", "port", "ip", "ipv6", "private-key", "public-key",
    "pre-shared-key", "allowed-ips", "reserved", "persistent-keepalive", "mtu", "udp",
    "amnezia-wg-option", "remote-dns-resolve", "dns",
}
REQUIRED_SETTINGS = {
    "socks-port": 17920, "allow-lan": False, "bind-address": "127.0.0.1", "mode": "rule",
    "tun": {"enable": False}, "dns": {"enable": False},
}


def validate(profile):
    if not isinstance(profile, dict) or profile.keys() - PROFILE_FIELDS:
        raise ValueError("допустим только автономный профиль клиента")
    for key, expected in REQUIRED_SETTINGS.items():
        value = profile.get(key)
        if type(value) is not type(expected) or value != expected:
            raise ValueError(f"недопустимое значение поля {key}")
        if isinstance(expected, dict) and value["enable"] is not False:
            raise ValueError(f"недопустимое значение поля {key}")
    if profile.get("log-level", "warning") not in ("warning", "error", "silent"):
        raise ValueError("log-level должен быть warning, error или silent")
    if "ipv6" in profile and type(profile["ipv6"]) is not bool:
        raise ValueError("ipv6 должен быть true или false")
    proxies = profile.get("proxies")
    if not isinstance(proxies, list) or len(proxies) != 1:
        raise ValueError("ожидается ровно один AmneziaWG proxy")
    proxy = proxies[0]
    if not isinstance(proxy, dict) or proxy.keys() - PROXY_FIELDS or proxy.get("type") != "wireguard":
        raise ValueError("ожидается автономный WireGuard proxy")
    name = proxy.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name):
        raise ValueError("некорректное имя proxy")
    if name.upper() in ("DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE", "GLOBAL"):
        raise ValueError("имя proxy зарезервировано Mihomo")
    if profile.get("rules") != [f"MATCH,{name}"]:
        raise ValueError("правило MATCH должно направлять весь трафик в AmneziaWG")
    validate_wg(proxy)


def validate_wg(proxy):
    options = proxy.get("amnezia-wg-option")
    if not isinstance(options, dict) or not options:
        raise ValueError("требуется amnezia-wg-option")
    if not isinstance(proxy.get("server"), str) or not proxy["server"]:
        raise ValueError("отсутствует адрес сервера")
    port = proxy.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("port должен быть целым числом от 1 до 65535")
    if not isinstance(proxy.get("ip"), str) or not proxy["ip"]:
        raise ValueError("отсутствует IP клиента")
    if "dns" in proxy or "remote-dns-resolve" in proxy:
        resolvers = proxy.get("dns")
        if proxy.get("remote-dns-resolve") is not True or not isinstance(resolvers, list) or not resolvers:
            raise ValueError("DNS WireGuard требует remote-dns-resolve и список резолверов")
        for resolver in resolvers:
            try:
                if not isinstance(resolver, str):
                    raise ValueError
                ipaddress.ip_address(resolver)
            except ValueError:
                raise ValueError("резолвер WireGuard должен быть IP-адресом") from None
    for field in ("private-key", "public-key", "pre-shared-key"):
        if field == "pre-shared-key" and field not in proxy:
            continue
        value = proxy.get(field)
        try:
            if not isinstance(value, str) or len(base64.b64decode(value, validate=True)) != 32:
                raise ValueError
        except (ValueError, binascii.Error):
            raise ValueError(f"некорректное поле {field}") from None


def main():
    source, target = sys.argv[1:]
    try:
        with open(source, encoding="utf-8") as input_file:
            profile = json.load(input_file)
        validate(profile)
        with open(target, "w", encoding="utf-8") as output_file:
            os.fchmod(output_file.fileno(), 0o600)
            json.dump(profile, output_file, ensure_ascii=False, indent=2)
            output_file.write("\n")
    except json.JSONDecodeError:
        sys.exit("Mihomo: ожидается JSON-профиль (JSON-синтаксис YAML)")
    except (OSError, ValueError) as error:
        sys.exit(f"Mihomo: {error}")


if __name__ == "__main__":
    main()
