#!/usr/bin/env python3
"""Имитация clash API sing-box для теста failover.sh.

  mock_clash.py ПОРТ КАТАЛОГ
В КАТАЛОГЕ: файлы alive_vps-grpc / alive_vps-reality ("1" или "0") задают, отвечает ли канал;
now хранит выбранный в селекторе канал. PUT /proxies/proxy меняет now.
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT, DIR = int(sys.argv[1]), sys.argv[2]


def rd(name, default):
    try:
        with open(os.path.join(DIR, name)) as f:
            return f.read().strip()
    except FileNotFoundError:
        return default


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/proxies/proxy":
            return self.send(200, {"type": "Selector", "now": rd("now", "vps-grpc"), "all": ["vps-grpc", "vps-reality"]})
        if path.startswith("/proxies/") and path.endswith("/delay"):
            ch = path.split("/")[2]
            if rd("alive_" + ch, "1") == "1":
                return self.send(200, {"delay": 123})
            return self.send(504, {"message": "timeout"})
        self.send(404, {"message": "not found"})

    def do_PUT(self):
        if self.path == "/proxies/proxy":
            n = int(self.headers.get("Content-Length", 0))
            name = json.loads(self.rfile.read(n))["name"]
            with open(os.path.join(DIR, "now"), "w") as f:
                f.write(name)
            self.send_response(204)
            self.end_headers()
            return
        self.send(404, {"message": "not found"})


HTTPServer(("127.0.0.1", PORT), H).serve_forever()
