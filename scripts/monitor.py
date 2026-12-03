#!/usr/bin/env python3
"""Serve the sing-box watchdog snapshot on a loopback-only web page."""
import argparse
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


CHANNELS = {
    "vps-grpc": ("gRPC", "VLESS · TCP"),
    "vps-reality": ("Reality", "VLESS · TCP"),
    "vps-hysteria2": ("Hysteria2", "QUIC · UDP"),
    "vps-amneziawg": ("AmneziaWG", "WireGuard · UDP"),
    "vps-tailscale": ("Tailscale", "Exit node · direct / DERP"),
    "vps-hysteria2-gecko": ("Hysteria2 Gecko", "QUIC · UDP"),
}
HEALTH = {
    "healthy": ("Все каналы доступны", "good"),
    "degraded": ("Часть каналов недоступна", "warning"),
    "all_down": ("Все каналы недоступны", "danger"),
    "engine_down": ("sing-box недоступен", "danger"),
}
WAITING = ("Ожидание первой проверки", "neutral")
MODE_LABELS = {"auto": "Авто", "manual": "Ручной"}
STYLE = """
:root{color-scheme:light;--ink:#192431;--muted:#536272;--border:#dbe4e9;--surface:#fff;
  --page:#f2f6f7;--accent:#164c49;--soft:#e0f1ed}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:1024px;padding:clamp(20px,5vw,52px);margin:auto}
header{margin-bottom:24px}
h1,h2,p,dl,dd{margin:0}
h1{font-size:clamp(2rem,5vw,3rem);line-height:1.15;letter-spacing:-.04em}
h2{font-size:1.15rem}
.status{display:inline-flex;align-items:center;gap:8px;font-weight:650;margin-top:12px}
.dot{width:8px;height:8px;border-radius:50%;background:currentColor;flex:none}
.good{color:#086749}.warning{color:#845200}.danger{color:#a02b39}.neutral{color:var(--muted)}
.summary{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:14px;
  padding:20px;margin:0 0 24px;border:1px solid var(--border);border-radius:16px;background:var(--surface)}
dt,.protocol{font-size:.85rem;color:var(--muted)}
dd{font-weight:650}.layout{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,235px),1fr));
  gap:12px;margin-top:10px}
.channel{padding:16px;border:1px solid var(--border);border-radius:14px;background:var(--surface)}
.channel.active{border-color:#58a49a}
.title{display:flex;align-items:baseline;gap:6px 10px;flex-wrap:wrap;font-weight:700}
.active-mark{background:var(--soft);color:var(--accent);border-radius:5px;padding:2px 6px;
  font-weight:600;font-size:.75rem}
.channel dl{display:grid;grid-template-columns:1fr auto;gap:6px 12px;margin-top:14px}
.channel dd{text-align:right;font-variant-numeric:tabular-nums}
.empty{margin-top:10px;color:var(--muted)}
.browser{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:24px}
.browser p{color:var(--muted)}
.browser button{font:inherit;font-weight:650;border:1px solid var(--border);border-radius:8px;
  padding:8px 12px;background:var(--surface);color:var(--ink);cursor:pointer}
.browser button[aria-pressed=true]{background:var(--soft);color:var(--accent)}
@media(prefers-color-scheme:dark){
  :root{color-scheme:dark;--ink:#ebf1f6;--muted:#a9bbc9;--border:#32434d;
  --surface:#1a2932;--page:#101a20;--accent:#a7ebe0;--soft:#26504e}
  .good{color:#7ad8ac}.warning{color:#f5c97b}.danger{color:#f6969d}
}
"""


def epoch(value):
    if type(value) in (float, int) and 0 < value <= 253402300799:
        return int(value)
    return None


def elapsed_time(value, now):
    timestamp = epoch(value)
    if timestamp is None:
        return "—"
    age = max(0, int(now) - timestamp)
    if age < 60:
        label = f"{age} с назад"
    elif age < 3600:
        label = f"{age // 60} мин назад"
    elif age < 86400:
        label = f"{age // 3600} ч назад"
    else:
        label = f"{age // 86400} д назад"
    iso_time = datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")
    return f'<time datetime="{iso_time}" title="{iso_time}">{label}</time>'


def count(value):
    return str(value) if type(value) is int and 0 <= value <= 1_000_000 else "—"


def channel_card(tag, stats, selected, now):
    name, protocol = CHANNELS.get(tag, (tag, ""))
    protocol_html = f'<p class="protocol">{protocol}</p>' if protocol else ""
    active = tag == selected
    marker = '<span class="active-mark">Выбран</span>' if active else ""
    delay = count(stats.get("delay_ms"))
    delay_text = "—" if delay == "—" else f"{delay} мс"
    last_ok = elapsed_time(stats.get("last_ok_at"), now)
    failures = count(stats.get("failures"))
    return f"""
<article class="channel{' active' if active else ''}">
  <div class="title">{escape(name)}{marker}</div>
  {protocol_html}
  <dl>
    <dt>Задержка</dt><dd>{delay_text}</dd>
    <dt>Последний успех</dt><dd>{last_ok}</dd>
    <dt>Отказов подряд</dt><dd>{failures}</dd>
  </dl>
</article>"""


def render_dashboard(state, now, comet_enabled=False):
    checked = epoch(state.get("checked_at"))
    health = state.get("health")
    status, tone = WAITING
    if checked is not None:
        if now - checked > 90:
            status, tone = "Данные устарели", "warning"
        elif isinstance(health, str):
            status, tone = HEALTH.get(health, WAITING)

    mode = state.get("mode")
    mode_label = MODE_LABELS.get(mode, "—") if isinstance(mode, str) else "—"
    selected = state.get("selected")
    snapshot = state.get("channels")
    channels = snapshot if isinstance(snapshot, dict) else {}
    visible = {
        tag: stats for tag, stats in channels.items()
        if isinstance(tag, str) and tag and tag.isprintable() and isinstance(stats, dict)
    }
    selected_name = "—"
    if isinstance(selected, str) and (selected in CHANNELS or selected in visible):
        selected_name = CHANNELS.get(selected, (selected, ""))[0]
    cards = "".join(
        channel_card(tag, stats, selected, now)
        for tag, stats in visible.items()
    ) or '<p class="empty">Данных о каналах пока нет.</p>'
    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="refresh" content="5">
  <title>Каналы sing-box</title>
  <style>{STYLE}</style>
</head>
<body>
<main>
  <header>
    <h1>Каналы sing-box</h1>
    <p class="status {tone}"><span class="dot" aria-hidden="true"></span>{status}</p>
  </header>
  <dl class="summary">
    <div><dt>Выбранный канал</dt><dd>{escape(selected_name)}</dd></div>
    <div><dt>Режим</dt><dd>{mode_label}</dd></div>
    <div><dt>Последняя проверка</dt><dd>{elapsed_time(checked, now)}</dd></div>
    <div><dt>Оповещений в очереди</dt><dd>{count(state.get('pending_alerts'))}</dd></div>
  </dl>
  <section class="channel browser" aria-labelledby="comet">
    <div>
      <h2 id="comet">Comet</h2>
      <p>Запрошенный режим — {'через VPS' if comet_enabled else 'напрямую'}.
        Фактический режим виден в расширении Comet.</p>
    </div>
    <form action="/comet" method="post">
      <button type="submit" name="enabled" value="{0 if comet_enabled else 1}"
        aria-pressed="{str(comet_enabled).lower()}">Через VPS</button>
    </form>
  </section>
  <section aria-labelledby="channels">
    <h2 id="channels">Состояние каналов</h2>
    <div class="layout">{cards}</div>
  </section>
</main>
</body>
</html>"""


def read_state(path):
    try:
        with path.open("rb") as snapshot:
            data = json.loads(snapshot.read(256 * 1024))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def comet_enabled(path):
    return read_state(path).get("enabled") is True


def save_comet_mode(path, enabled):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".comet-", delete=False) as pending:
        temporary = Path(pending.name)
        try:
            json.dump({"enabled": enabled}, pending)
            pending.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def respond(self, code, body, content_type="text/plain; charset=utf-8", location=None,
                *, referrer_policy="no-referrer"):
        payload = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", referrer_policy)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        if location is not None:
            self.send_header("Location", location)
        if code == 405:
            self.send_header("Allow", "GET, HEAD")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def valid_host(self):
        hosts = self.headers.get_all("Host") or []
        return len(hosts) == 1 and hosts[0].lower() in self.server.allowed_hosts

    def do_GET(self):
        if not self.valid_host():
            return self.respond(400, "Неверный Host")
        if self.path == "/api/comet":
            body = json.dumps({"enabled": comet_enabled(self.server.comet_file)})
            return self.respond(200, body, "application/json; charset=utf-8")
        if self.path != "/":
            return self.respond(404, "Страница не найдена")
        page = render_dashboard(
            read_state(self.server.state_file), time.time(), comet_enabled(self.server.comet_file),
        )
        # Chromium sends Origin: null on form POSTs under no-referrer.
        self.respond(200, page, "text/html; charset=utf-8", referrer_policy="same-origin")

    do_HEAD = do_GET

    def do_POST(self):
        if not self.valid_host():
            return self.respond(400, "Неверный Host")
        if self.path != "/comet":
            return self.read_only()
        if self.headers.get_all("Origin") != [f"http://{self.headers['Host'].lower()}"]:
            return self.respond(403, "Запрос должен исходить из локальной панели")
        if (self.headers.get_content_type() != "application/x-www-form-urlencoded"
                or self.headers.get_all("Content-Length") != ["9"]
                or self.headers.get("Transfer-Encoding") is not None):
            return self.respond(400, "Неверный запрос")
        self.connection.settimeout(3)
        try:
            body = self.rfile.read(9)
        except TimeoutError:
            return self.respond(408, "Истекло время ожидания запроса")
        if body not in (b"enabled=1", b"enabled=0"):
            return self.respond(400, "Неверный режим Comet")
        try:
            save_comet_mode(self.server.comet_file, body == b"enabled=1")
        except OSError:
            return self.respond(500, "Не удалось сохранить режим Comet")
        self.respond(303, "", location="/")

    def read_only(self):
        self.respond(405, "Метод недоступен")

    do_PUT = read_only
    do_PATCH = read_only
    do_DELETE = read_only


def create_server(port, state_file):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.state_file = state_file
    server.comet_file = state_file.with_name("comet.json")
    actual_port = server.server_address[1]
    server.allowed_hosts = {f"{host}:{actual_port}" for host in ("localhost", "127.0.0.1")}
    if actual_port == 80:
        server.allowed_hosts.update(("localhost", "127.0.0.1"))
    return server


def main():
    parser = argparse.ArgumentParser(description="Локальная панель sing-box")
    parser.add_argument("--port", type=int, default=os.environ.get("CVPS_MONITOR_PORT", "7892"))
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port должен быть от 0 до 65535")
    default_dir = Path.home() / ".config" / "claude-vps" / "failover"
    path = Path(os.environ.get("CVPS_STATE_DIR", default_dir)) / "state.json"
    with create_server(args.port, path) as server:
        port = server.server_address[1]
        print(f"Панель sing-box доступна на http://127.0.0.1:{port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
