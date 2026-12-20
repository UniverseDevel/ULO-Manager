#!/usr/bin/env python3
"""mistnet decoy FOTA server.

Stands in for the ULO camera's decommissioned firmware-update cloud. It answers
the version check and the per-component download lists, and serves firmware
files, exactly as the dead vendor host would have. Every request the camera
makes is logged so the FOTA conversation can be reconstructed.

Portable core: Python 3.11+ standard library only, no third-party packages.
Reads its behaviour from a TOML config (see config.example.toml). Contains no
network-specific values of its own.

Use only against a camera you own, on a network you are responsible for.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tomllib
import zlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


class Config:
    """Parsed, validated view of the TOML config."""

    def __init__(self, raw: dict, base_dir: Path):
        self.raw = raw
        self.base_dir = base_dir

        server = raw.get("server", {})
        self.bind = server.get("bind", "0.0.0.0")
        self.port = int(server.get("port", 8080))
        self.public_base = server.get("public_base", "").rstrip("/")
        self.firmware_dir = (base_dir / server.get("firmware_dir", "./firmware")).resolve()
        self.log_file = base_dir / server.get("log_file", "./logs/mistnet.log")

        dead = raw.get("dead_cloud", {})
        # Normalise to a path like "/ulo/index.php/s3" with no trailing slash.
        self.path_prefix = "/" + dead.get("path_prefix", "/ulo/index.php/s3").strip("/")

        self.versions = {str(k): str(v) for k, v in raw.get("versions", {}).items()}
        self.components = raw.get("components", {})

        # Map each configured list endpoint name -> component key, for routing.
        self.endpoint_to_component: dict[str, str] = {}
        for comp, spec in self.components.items():
            ep = spec.get("list_endpoint")
            if ep:
                self.endpoint_to_component[ep] = comp

    @classmethod
    def load(cls, path: Path) -> "Config":
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
        return cls(raw, base_dir=path.resolve().parent)


def _file_stats(path: Path) -> tuple[int, str, str]:
    """Return (size, md5_hex, crc32_hex) for a file, or (0, "", "") if absent."""
    if not path.is_file():
        return 0, "", ""
    md5 = hashlib.md5()
    crc = 0
    size = 0
    with open(path, "rb") as fh:
        while chunk := fh.read(65536):
            md5.update(chunk)
            crc = zlib.crc32(chunk, crc)
            size += len(chunk)
    return size, md5.hexdigest(), f"{crc & 0xFFFFFFFF:08x}"


class Handler(BaseHTTPRequestHandler):
    # Set by the server factory below.
    cfg: Config = None  # type: ignore[assignment]
    logln = staticmethod(lambda msg: None)

    # Identify ourselves plausibly; the camera does not care, but keep it clean.
    server_version = "mistnet/0.1"
    sys_version = ""

    # --- logging -------------------------------------------------------------

    def log_message(self, fmt, *args):  # silence the default stderr logger
        pass

    def _record(self, status: int, note: str):
        hdrs = "; ".join(f"{k}: {v}" for k, v in self.headers.items())
        self.logln(
            f"{datetime.now(timezone.utc).isoformat()} "
            f"{self.client_address[0]} {self.command} {self.path} "
            f"-> {status} [{note}] | {hdrs}"
        )

    # --- responses -----------------------------------------------------------

    def _send_json(self, obj: dict, status: int = 200, note: str = ""):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self._record(status, note or "json")

    def _component_url(self, filename: str) -> str:
        base = self.cfg.public_base or f"http://{self.headers.get('Host', 'localhost')}"
        return f"{base.rstrip('/')}/firmware/{filename}"

    def do_GET(self):
        path = urlparse(self.path).path
        prefix = self.cfg.path_prefix

        # Version check.
        if path == f"{prefix}/listAllObjects":
            data = {f"version_{k}": v for k, v in self.cfg.versions.items()}
            return self._send_json({"data": data}, note="listAllObjects")

        # Per-component download lists.
        if path.startswith(prefix + "/"):
            name = path[len(prefix) + 1:]
            comp = self.cfg.endpoint_to_component.get(name)
            if comp is not None:
                return self._send_component(comp, name)

        # Firmware file download.
        if path.startswith("/firmware/"):
            return self._serve_file(path[len("/firmware/"):])

        self._send_json({"error": "not found"}, status=404, note="unmatched")

    def _send_component(self, comp: str, endpoint: str):
        spec = self.cfg.components.get(comp, {})
        filename = spec.get("file", "")
        if not filename:
            # Component deliberately skipped.
            return self._send_json({"data": {}}, note=f"{endpoint}:skipped")

        fpath = (self.cfg.firmware_dir / filename).resolve()
        size, md5, crc32 = _file_stats(fpath)

        data = {"url": self._component_url(filename)}
        # Merge the operator-configured field set (the format experiment), filling
        # in computed values where the config left a blank/zero placeholder.
        for k, v in spec.get("fields", {}).items():
            if k == "size" and (v == 0 or v == ""):
                data[k] = size
            elif k == "md5" and v == "":
                data[k] = md5
            elif k == "crc32" and v == "":
                data[k] = crc32
            else:
                data[k] = v

        present = "file-present" if fpath.is_file() else "file-MISSING"
        return self._send_json({"data": data}, note=f"{endpoint}:{present}")

    def _serve_file(self, rel: str):
        # Guard against path traversal: resolved path must stay under firmware_dir.
        target = (self.cfg.firmware_dir / rel).resolve()
        try:
            target.relative_to(self.cfg.firmware_dir)
        except ValueError:
            return self._send_json({"error": "forbidden"}, status=403, note="traversal")
        if not target.is_file():
            return self._send_json({"error": "no such file"}, status=404, note="file-missing")

        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        self._record(200, f"file:{target.name}:{len(data)}B")


def make_logger(log_file: Path):
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fh = open(log_file, "a", buffering=1)

    def logln(msg: str):
        print(msg, flush=True)   # flush so `docker logs` shows requests live
        fh.write(msg + "\n")

    return logln


def main(argv=None):
    ap = argparse.ArgumentParser(description="mistnet decoy FOTA server")
    ap.add_argument("--config", default="config.toml", help="path to TOML config")
    ap.add_argument("--bind", help="override server.bind")
    ap.add_argument("--port", type=int, help="override server.port")
    args = ap.parse_args(argv)

    cfg_path = Path(args.config)
    if not cfg_path.is_file():
        ap.error(f"config not found: {cfg_path} (copy config.example.toml to config.toml)")
    cfg = Config.load(cfg_path)
    if args.bind:
        cfg.bind = args.bind
    if args.port:
        cfg.port = args.port

    logln = make_logger(cfg.log_file)
    Handler.cfg = cfg
    Handler.logln = staticmethod(logln)

    logln(
        f"# mistnet decoy starting on {cfg.bind}:{cfg.port} "
        f"prefix={cfg.path_prefix} firmware_dir={cfg.firmware_dir} "
        f"public_base={cfg.public_base or '(from Host header)'}"
    )
    if not cfg.firmware_dir.is_dir():
        logln(f"# WARNING: firmware_dir does not exist: {cfg.firmware_dir}")

    httpd = ThreadingHTTPServer((cfg.bind, cfg.port), Handler)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logln("# mistnet decoy stopping")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    sys.exit(main())
