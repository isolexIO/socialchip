"""Run the scheduler and its single-merchant dashboard."""

import base64
import binascii
from contextlib import contextmanager
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import threading
from urllib.parse import urlsplit

from providers import DemoPublisher, LivePublisher
from scheduler import RequestError, Scheduler


ROOT = Path(__file__).resolve().parent
STATIC = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/styles.css": ("styles.css", "text/css"),
}
POST = r"/api/posts/([0-9a-f]{32})"
MAX_REQUEST_BYTES = 48_000
LOG = logging.getLogger("social_scheduler")


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, _format, *_args):
        # The URL may contain merchant data supplied by a client.
        return

    def send_content(self, status, content, media_type, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", f"{media_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
        )
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def json_response(self, status, body, extra_headers=None):
        self.send_content(status, json.dumps(body).encode(), "application/json", extra_headers)

    def authorized(self):
        expected = self.server.credentials
        if expected is None:
            return True
        scheme, _, value = self.headers.get("Authorization", "").partition(" ")
        if scheme.lower() == "basic":
            try:
                if hmac.compare_digest(base64.b64decode(value, validate=True), expected):
                    return True
            except (ValueError, binascii.Error):
                pass
        self.json_response(
            401, {"error": "Sign in to Social Scheduler."},
            {"WWW-Authenticate": 'Basic realm="Social Scheduler", charset="UTF-8"'},
        )
        return False

    def body_json(self):
        if self.headers.get("X-Scheduler-Request") != "1":
            raise RequestError("This request must come from the scheduler dashboard.", 403)
        if self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/json":
            raise RequestError("Send an application/json body.", 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise RequestError("Invalid request length.") from None
        if not 0 < length <= MAX_REQUEST_BYTES:
            raise RequestError("The request body is empty or too large.", 413)
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            # Reject isolated surrogate code points anywhere in the request.
            json.dumps(body, ensure_ascii=False).encode("utf-8")
        except (ValueError, RecursionError):
            raise RequestError("Enter a valid JSON object.") from None
        if not isinstance(body, dict):
            raise RequestError("Enter a valid JSON object.")
        return body

    def handle_request(self):
        if not self.authorized():
            return
        try:
            path = urlsplit(self.path).path
            scheduler = self.server.scheduler
            if self.command in ("GET", "HEAD"):
                if path in STATIC:
                    name, mime = STATIC[path]
                    self.send_content(200, (ROOT / "static" / name).read_bytes(), mime)
                    return
                if path == "/api/state":
                    self.json_response(200, scheduler.state())
                    return
            if self.command == "POST" and path == "/api/posts":
                post_id = scheduler.save(self.body_json())
                self.json_response(201, {"id": post_id})
                return
            match = re.fullmatch(POST, path)
            if self.command == "PUT" and match:
                post_id = scheduler.save(self.body_json(), match[1])
                self.json_response(200, {"id": post_id})
                return
            match = re.fullmatch(POST + r"/cancel", path)
            if self.command == "POST" and match:
                self.body_json()
                scheduler.cancel(match[1])
                self.json_response(200, {"id": match[1]})
                return
            match = re.fullmatch(POST + r"/deliveries/(x|facebook|instagram)/(retry|resolve)", path)
            if self.command == "POST" and match:
                scheduler.manage_delivery(match[1], match[2], match[3], self.body_json())
                self.json_response(200, {"id": match[1]})
                return
            raise RequestError("Page not found.", 404)
        except RequestError as error:
            self.json_response(error.status, {"error": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as error:
            LOG.error("Dashboard request failed (%s).", type(error).__name__)
            self.json_response(500, {"error": "The scheduler could not finish this request. Reload and check its status."})

    do_GET = handle_request
    do_HEAD = handle_request
    do_POST = handle_request
    do_PUT = handle_request


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    timeout = 0.5

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(15)
        return connection, address


@contextmanager
def worker_lock(path):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another scheduler process is using this database.") from None
        yield


def work(scheduler, stopped):
    while not stopped.is_set():
        try:
            if scheduler.publish_next():
                continue
        except Exception as error:
            LOG.error("Could not save worker state (%s), restarting worker recovery.", type(error).__name__)
            # Any in-flight request whose result could not be recorded is ambiguous.
            while not stopped.wait(2):
                try:
                    scheduler.recover_interrupted()
                    break
                except Exception:
                    LOG.error("Could not recover the delivery yet.")
        stopped.wait(1)


def main():
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    mode = os.environ.get("SCHEDULER_MODE", "demo")
    if mode not in ("demo", "live"):
        raise SystemExit("SCHEDULER_MODE must be demo or live.")
    host = os.environ.get("SCHEDULER_HOST", "127.0.0.1")
    if mode == "demo" and (host != "localhost" and not is_loopback(host)):
        raise SystemExit("Demo mode requires a loopback host.")
    port = int(os.environ.get("SCHEDULER_PORT", "8080"))
    path = Path(os.environ.get("SCHEDULER_DB", str(ROOT / "data" / "scheduler.sqlite3"))).resolve()

    password = os.environ.get("SCHEDULER_PASSWORD", "")
    username = os.environ.get("SCHEDULER_USER", "merchant")
    if mode == "live" and not password:
        raise SystemExit("Set SCHEDULER_PASSWORD to use live mode.")
    if not username or ":" in username:
        raise SystemExit("SCHEDULER_USER must be nonempty and contain no colon.")
    credentials = f"{username}:{password}".encode() if password else None

    with worker_lock(path):
        publisher = DemoPublisher(path) if mode == "demo" else LivePublisher.from_environment()
        scheduler = Scheduler(path, mode, publisher)
        if not scheduler.channels:
            raise SystemExit("Configure at least one channel before running in live mode.")
        scheduler.recover_interrupted()
        with DashboardServer((host, port), DashboardHandler) as server:
            server.credentials = credentials
            server.scheduler = scheduler
            stopped = threading.Event()
            worker = threading.Thread(target=work, args=(scheduler, stopped), daemon=True)
            worker.start()
            LOG.info("Social Scheduler (%s) running on http://%s:%s", mode, host, server.server_port)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                stopped.set()
                worker.join(timeout=3)


def is_loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback and ":" not in host
    except ValueError:
        return False


if __name__ == "__main__":
    main()
