"""Stdlib HTTP backend for the interactive ADC-015 diagnostic workbench.

Run with ``python3 -m adc015 --workbench`` (or ``python3 -m adc015.web``).
The frontend is a dependency-free single-page app in ``adc015/webapp/``;
all diagnosis state lives in :class:`adc015.workbench.DiagnosisSession`
in this process.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from .workbench import (CONSTRAINT_IDS, DiagnosisSession, Dataset,
                        load_dataset, list_datasets, performance_comparison)

WEBAPP_DIR = Path(__file__).resolve().parent / "webapp"

STATIC_TYPES = {".html": "text/html; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".svg": "image/svg+xml",
                ".json": "application/json; charset=utf-8"}


class SessionRegistry:
    """In-process session store shared by request threads."""

    def __init__(self) -> None:
        self._sessions: dict[str, DiagnosisSession] = {}
        self._lock = threading.Lock()

    def create(self, dataset_id: str) -> DiagnosisSession:
        dataset = load_dataset(dataset_id)
        session = DiagnosisSession(dataset)
        with self._lock:
            self._sessions[session.id] = session
        return session

    def get(self, session_id: str) -> DiagnosisSession:
        with self._lock:
            session = self._sessions.get(session_id)
        if session is None:
            raise KeyError(session_id)
        return session

    def all_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._sessions)


def build_handler(registry: SessionRegistry):
    class WorkbenchHandler(BaseHTTPRequestHandler):
        server_version = "adc015-workbench/1.0"

        # -- helpers ---------------------------------------------------------
        def _send_json(self, payload, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_static(self, relative: str) -> None:
            candidate = (WEBAPP_DIR / relative).resolve()
            if not str(candidate).startswith(str(WEBAPP_DIR.resolve())) or not candidate.is_file():
                self._send_json({"error": f"static asset not found: {relative}"}, 404)
                return
            body = candidate.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type",
                             STATIC_TYPES.get(candidate.suffix, "application/octet-stream"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ValueError(f"invalid JSON body: {exc}") from exc
            if not isinstance(data, dict):
                raise ValueError("request body must be a JSON object")
            return data

        def log_message(self, fmt, *args):  # quiet by default; keep errors visible
            if os_environ_bool():
                super().log_message(fmt, *args)

        # -- routing ---------------------------------------------------------
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query)
            try:
                if path == "/" or path == "/index.html":
                    self._send_static("index.html")
                elif path in ("/app.js", "/styles.css", "/favicon.ico"):
                    if path == "/favicon.ico":
                        self.send_response(204)
                        self.end_headers()
                    else:
                        self._send_static(path.lstrip("/"))
                elif path == "/api/health":
                    self._send_json({"ok": True, "service": "adc015-workbench"})
                elif path == "/api/datasets":
                    self._send_json({"datasets": list_datasets(),
                                     "constraints": [
                                         {"id": cid} for cid in CONSTRAINT_IDS]})
                elif path == "/api/performance":
                    scale = int(query.get("scale", ["1000"])[0])
                    runs = int(query.get("runs", ["7"])[0])
                    self._send_json(performance_comparison(scale=scale, runs=runs))
                elif path.startswith("/api/sessions/"):
                    self._handle_session_get(path)
                else:
                    self._send_json({"error": "not found", "path": path}, 404)
            except KeyError:
                self._send_json({"error": "session not found"}, 404)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, 400)
            except Exception as exc:  # pragma: no cover - defensive API boundary
                self._send_json({"error": f"{type(exc).__name__}: {exc}"}, 500)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/")
            try:
                body = self._read_json_body()
                if path == "/api/sessions":
                    dataset_id = body.get("dataset", "public")
                    session = registry.create(dataset_id)
                    self._send_json({"session": session.options()}, 201)
                    return
                if path.startswith("/api/sessions/"):
                    self._handle_session_post(path, body)
                    return
                self._send_json({"error": "not found", "path": path}, 404)
            except KeyError:
                self._send_json({"error": "session not found"}, 404)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, 400)
            except Exception as exc:  # pragma: no cover - defensive API boundary
                self._send_json({"error": f"{type(exc).__name__}: {exc}"}, 500)

        # -- session endpoints -----------------------------------------------
        def _session_from_path(self, path: str) -> DiagnosisSession:
            parts = path.split("/")
            # /api/sessions/<id>[/<action>]
            if len(parts) < 4:
                raise KeyError(path)
            return registry.get(parts[3])

        def _handle_session_get(self, path: str) -> None:
            parts = path.split("/")
            session = self._session_from_path(path)
            if len(parts) == 4:
                self._send_json({"session": session.to_dict()})
            elif len(parts) == 5 and parts[4] == "export":
                payload = json.dumps(session.to_dict(), ensure_ascii=False, indent=2)
                body = payload.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Disposition",
                                 f'attachment; filename="{session.id}.json"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._send_json({"error": f"unknown session resource {path}"}, 404)

        def _handle_session_post(self, path: str, body: dict) -> None:
            parts = path.split("/")
            session = self._session_from_path(path)
            if len(parts) != 5:
                self._send_json({"error": f"unknown session action {path}"}, 404)
                return
            action = parts[4]

            if action == "step":
                step = session.run_step(
                    node=body.get("node") or None,
                    window=body.get("window") or None,
                    constraints=body.get("constraints") or None,
                    hypothesis=body.get("hypothesis") or None)
                self._send_json({"step": step, "session": session.to_dict()})

            elif action == "hypothesis":
                hypothesis = session.add_hypothesis(
                    text=str(body.get("text", "")).strip(),
                    seq=body.get("seq"),
                    status=body.get("status", "open"))
                self._send_json({"hypothesis": hypothesis,
                                 "hypotheses": session.hypotheses})

            elif action == "hypothesis-status":
                hypothesis = session.update_hypothesis_status(
                    body["hypothesis_id"], body.get("status", "confirmed"))
                self._send_json({"hypothesis": hypothesis,
                                 "hypotheses": session.hypotheses})

            elif action == "correction":
                mode = body.get("mode", "manual")
                if mode == "source":
                    proposal = session.auto_source_correction(
                        reason=body.get("reason"))
                elif mode == "constraint":
                    proposal = session.auto_constraint_correction(
                        reason=body.get("reason"))
                elif mode == "manual":
                    from .snapshots import Snapshot
                    raw_replacements = body.get("replacements") or []
                    replacements = tuple(
                        Snapshot(item["node"], item["window"],
                                 int(item["requests"]),
                                 int(item["latency_total_ms"]),
                                 tuple(item["cumulative"]))
                        for item in raw_replacements)
                    proposal = session.apply_correction(
                        replacements, reason=str(body.get("reason", "")),
                        strategy="manual",
                        evidence_step_seqs=body.get("evidence_step_seqs"))
                else:
                    raise ValueError(f"unknown correction mode {mode!r}")
                self._send_json({"correction": proposal,
                                 "session": session.to_dict()})

            elif action == "evidence":
                performance = None
                if body.get("with_performance"):
                    performance = performance_comparison(
                        scale=int(body.get("scale", 1000)),
                        runs=int(body.get("runs", 7)))
                evidence = session.build_evidence(performance=performance,
                                                   title=body.get("title"))
                self._send_json({"evidence": evidence,
                                 "session": session.to_dict()})

            else:
                self._send_json({"error": f"unknown session action {action!r}"}, 404)

    return WorkbenchHandler


def os_environ_bool() -> bool:
    import os
    return os.environ.get("ADC015_WORKBENCH_ACCESS_LOG", "") in ("1", "true", "yes")


def build_server(host: str = "127.0.0.1", port: int = 8765,
                 registry: SessionRegistry | None = None) -> ThreadingHTTPServer:
    registry = registry or SessionRegistry()
    server = ThreadingHTTPServer((host, port), build_handler(registry))
    server.adapter = "adc015-workbench"  # type: ignore[attr-defined]
    server.registry = registry  # type: ignore[attr-defined]
    return server


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    server = build_server(host, port)
    actual_host, actual_port = server.server_address[:2]
    print(f"ADC-015 交互诊断台已启动: http://{actual_host}:{actual_port}/", flush=True)
    print("按 Ctrl+C 停止；API: /api/datasets /api/sessions /api/performance", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="ADC-015 interactive diagnostic workbench")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    serve(args.host, args.port)
