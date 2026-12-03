"""A stdlib HTTP front for ``Service``: ``POST /webhook`` and ``GET /healthz``. Nothing else.

Run it behind a TLS-terminating reverse proxy or tunnel; it binds to localhost by default.
"""

from __future__ import annotations

import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from patchwork.app.config import AppConfig
from patchwork.app.github import installation_client
from patchwork.app.service import Reply, Service

log = logging.getLogger("patchwork.app")


def make_handler(service: Service) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # seconds per socket read: a slow client cannot hold a thread forever
        server_version = "patchwork"
        sys_version = ""

        def _send(self, reply: Reply) -> None:
            data = json.dumps({"message": reply.message}).encode()
            self.send_response(reply.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self._send(Reply(200, "ok") if self.path == "/healthz" else Reply(404, "not found"))

        def do_POST(self) -> None:
            if self.path != "/webhook":
                return self._send(Reply(404, "not found"))
            try:
                length = int(self.headers.get("Content-Length", "-1"))
            except ValueError:
                length = -1
            if length < 0:
                return self._send(Reply(411, "Content-Length required"))
            if length > service.config.max_body_bytes:
                return self._send(Reply(413, "payload too large"))
            try:
                body = self.rfile.read(length)
                reply = service.handle_webhook(dict(self.headers.items()), body)
            except Exception as exc:  # TimeoutError, OSError from the store, ...
                log.error("webhook failed: %s", type(exc).__name__)
                reply = Reply(500, "internal error")
            self._send(reply)

        def log_message(self, format: str, *args: object) -> None:
            log.info("%s %s", self.command, self.path)  # no headers, no body

    return Handler


def build_service(config: AppConfig) -> Service:
    """Wire the production pieces. Live mode needs the GitHub App key; dry-run still reads refs."""
    from patchwork.app.runner import OrchestratorRunner
    from patchwork.repo import RepoCache

    if config.private_key_path is None:
        raise RuntimeError("PATCHWORK_PRIVATE_KEY_PATH is required (even dry-run reads refs)")
    key, app_id = config.private_key_path, config.app_id
    if not key.is_file():
        raise RuntimeError(f"private key file not found: {key}")
    if os.name == "posix" and key.stat().st_mode & 0o077:
        raise RuntimeError(f"{key} is readable by other users; chmod 600 it")
    cache = RepoCache(config.state_dir / "cache")
    pool = ThreadPoolExecutor(max_workers=1)  # one run at a time: Docker and budget safety
    return Service(
        config,
        client_factory=lambda inst, repo: installation_client(
            app_id=app_id, key_path=key, installation_id=inst, repo=repo
        ),
        runner=OrchestratorRunner(config.model),
        snapshots=lambda repo, sha: cache.export(repo, sha),
        submit=pool.submit,
    )


def serve(config: AppConfig) -> None:
    service = build_service(config)
    httpd = ThreadingHTTPServer((config.host, config.port), make_handler(service))
    mode = "DRY-RUN (writes to disk only)" if config.dry_run else "LIVE"
    print(f"patchwork app on {config.host}:{config.port}, {mode}, repos: "
          f"{', '.join(sorted(config.allowed_repos))}")  # fmt: skip
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        service.shutdown()
