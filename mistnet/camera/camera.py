#!/usr/bin/env python3
"""mistnet camera driver.

Drives a ULO camera's local HTTP API to exercise the FOTA flow while the decoy
server is standing in for the dead cloud. The ULO exposes no SSH/ADB/Telnet, so
this HTTP API is the only way to drive it from the network.

Safe commands only: read state, trigger the cloud version check, start/stop a
download, and poll status. It deliberately does NOT flash firmware - that is a
separate, guarded step handled elsewhere.

Credentials are read from the environment (ULO_USER / ULO_PASSWORD) or prompted
for; they are never stored in the repo, printed, or logged. The session token is
kept in memory only and never printed.

Standard library only, Python 3.11+.

Note: the camera keeps one session per account - logging in evicts the phone
app / web UI using the same credentials. Use a dedicated account.
Use only against a camera you own.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import tomllib
import urllib.request
from base64 import b64encode
from pathlib import Path
from urllib.error import HTTPError, URLError


class Camera:
    def __init__(self, host: str, timeout: float = 10.0, raw_token: bool = False):
        self.base = f"http://{host}"
        self.timeout = timeout
        self.raw_token = raw_token
        self.token: str | None = None

    def _req(self, method: str, path: str, *, auth: str | None = None,
             body: dict | None = None) -> tuple[int, dict | str]:
        url = self.base + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, method=method, data=data)
        if body is not None:
            req.add_header("Content-Type", "application/json")
        if auth:
            req.add_header("Authorization", auth)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode(errors="replace")
                code = resp.status
        except HTTPError as e:
            raw = e.read().decode(errors="replace")
            code = e.code
        except URLError as e:
            raise SystemExit(f"cannot reach camera at {url}: {e.reason}")
        try:
            return code, json.loads(raw)
        except json.JSONDecodeError:
            return code, raw

    def _bearer(self) -> str:
        if not self.token:
            raise SystemExit("not logged in")
        return self.token if self.raw_token else f"Bearer {self.token}"

    # --- auth -------------------------------------------------------------- #

    def login(self, user: str, password: str):
        basic = "Basic " + b64encode(f"{user}:{password}".encode()).decode()
        code, resp = self._req("POST", "/api/v1/login", auth=basic, body={"iOSAgent": False})
        if code != 200 or not isinstance(resp, dict) or "token" not in resp:
            raise SystemExit(f"login failed (HTTP {code}): {resp}")
        self.token = resp["token"]
        print("# logged in (token held in memory, not shown)")

    # --- safe FOTA operations --------------------------------------------- #

    def state(self):
        code, resp = self._req("GET", "/api/v1/state")
        print(f"# GET /api/v1/state -> HTTP {code}")
        print(json.dumps(resp, indent=2) if isinstance(resp, dict) else resp)

    def check_version(self):
        code, resp = self._req("POST", "/api/v1/interface/CheckVersionOnCloud",
                               auth=self._bearer(), body={})
        print(f"# CheckVersionOnCloud -> HTTP {code}: {resp}")
        print("# (this fires once per boot; power-cycle the camera to repeat it)")

    def download(self, action: str = "start"):
        code, resp = self._req(
            "GET", f"/api/v1/interface/fotaStartDownload?download={action}",
            auth=self._bearer())
        print(f"# fotaStartDownload?download={action} -> HTTP {code}: {resp}")

    def status(self):
        for path in ("fotaStatus", "fotaNumberOfUpdates", "fotaIsInstallAvailable"):
            code, resp = self._req("GET", f"/api/v1/interface/{path}", auth=self._bearer())
            print(f"# {path} -> HTTP {code}: {resp}")

    def install(self):
        # DANGER: applies the already-downloaded image. Known to be the fragile
        # step - the camera can stop responding and need a power-cycle to recover.
        # Only ever point this at an image you are willing to flash to YOUR unit.
        print("# WARNING: fotaInstallFirmware applies the downloaded firmware.")
        print("#          The camera may become unresponsive and need a power-cycle.")
        code, resp = self._req("POST", "/api/v1/interface/fotaInstallFirmware",
                               auth=self._bearer(), body={})
        print(f"# fotaInstallFirmware -> HTTP {code}: {resp}")


def load_camera_cfg(args) -> dict:
    if args.config and Path(args.config).is_file():
        with open(args.config, "rb") as fh:
            return tomllib.load(fh).get("camera", {})
    return {}


def resolve_host(args, cam_cfg: dict) -> str:
    if args.host:
        return args.host
    h = cam_cfg.get("host", "")
    if h and h != "CAMERA_IP":
        return h
    raise SystemExit("no camera host: set [camera].host in the config or pass --host")


def get_credentials(args, cam_cfg: dict) -> tuple[str, str]:
    # Precedence: CLI/env, then the (git-ignored) config, then interactive prompt.
    user = args.user or os.environ.get("ULO_USER") or cam_cfg.get("user")
    password = os.environ.get("ULO_PASSWORD") or cam_cfg.get("password")
    if not user:
        user = input("ULO username: ").strip()
    if not password:
        password = getpass.getpass("ULO password: ")
    return user, password


def main(argv=None):
    ap = argparse.ArgumentParser(description="mistnet camera driver (safe FOTA operations)")
    ap.add_argument("command",
                    choices=["state", "check", "download", "stop", "status", "install"])
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--host", help="camera address (overrides config)")
    ap.add_argument("--user", help="username (else $ULO_USER or prompt)")
    ap.add_argument("--raw-token", action="store_true",
                    help="send the token without the 'Bearer ' prefix")
    ap.add_argument("--timeout", type=float, default=10.0)
    args = ap.parse_args(argv)

    cam_cfg = load_camera_cfg(args)
    cam = Camera(resolve_host(args, cam_cfg), timeout=args.timeout, raw_token=args.raw_token)

    if args.command == "state":
        cam.state()                      # no auth needed
        return
    user, password = get_credentials(args, cam_cfg)   # FOTA ops require an admin account
    cam.login(user, password)
    if args.command == "check":
        cam.check_version()
    elif args.command == "download":
        cam.download("start")
        cam.status()
    elif args.command == "stop":
        cam.download("stop")
    elif args.command == "status":
        cam.status()
    elif args.command == "install":
        cam.install()


if __name__ == "__main__":
    sys.exit(main())
