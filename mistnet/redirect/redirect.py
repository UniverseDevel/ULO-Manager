#!/usr/bin/env python3
"""mistnet redirect — send one camera's dead-cloud traffic to the decoy.

One tool, two ways to use it:

  * print   - emit the firewall rules (and teardown + verify) for you to apply
              by hand on any router. Automates nothing.
  * arm / disarm / verify
            - drive a router you can SSH into, applying the rules as runtime-only
              entries and removing them again, with a before/after proof that the
              router's ruleset is unchanged.

Two firewall tools are supported for the generated rules:

  * iptables  (default) - for routers whose firewall is iptables/fw3
  * nft                 - for routers whose firewall is nftables/fw4

Two network topologies are supported:

  * same-subnet  (default; the common case) - camera and decoy on one subnet.
                 Needs DNAT + a return-path SNAT (hairpin), or the decoy's
                 replies would bypass the router and the camera would reject them.
  * cross-subnet - camera and decoy on different subnets (e.g. the camera on an
                 isolated IoT VLAN). Return traffic already goes through the
                 router, so only DNAT is needed.

The automated path never writes to the router's saved configuration. Rules are
added at runtime and removed again; a firewall reload or reboot also clears them.

Standard library only, Python 3.11+. No operator values are baked in; everything
comes from the TOML config or the command line.
"""

from __future__ import annotations

import argparse
import ipaddress
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlparse

COMMENT = "mistnet"  # tags every rule we add, so it can be found and removed exactly


# --------------------------------------------------------------------------- #
# Parameters
# --------------------------------------------------------------------------- #

def _host_port(value: str, default_port: int) -> tuple[str, int]:
    """Accept 'http://host:port', 'host:port' or 'host' -> (host, port)."""
    if not value:
        return "", default_port
    if "://" in value:
        u = urlparse(value)
        return u.hostname or "", u.port or default_port
    if ":" in value:
        h, _, p = value.partition(":")
        return h, int(p or default_port)
    return value, default_port


def _same_subnet(a: str, b: str) -> bool:
    """Best-effort: treat two IPv4 addresses as same subnet if their /24 matches."""
    try:
        na = ipaddress.ip_network(a + "/24", strict=False)
        nb = ipaddress.ip_network(b + "/24", strict=False)
        return na == nb
    except ValueError:
        return False


class Params:
    def __init__(self, args):
        cfg = {}
        if args.config and Path(args.config).is_file():
            with open(args.config, "rb") as fh:
                cfg = tomllib.load(fh)
        camera = cfg.get("camera", {})
        dead = cfg.get("dead_cloud", {})
        server = cfg.get("server", {})
        redirect = cfg.get("redirect", {})

        self.camera_ip = args.camera_ip or camera.get("host", "")
        self.dead_ip = args.dead_ip or dead.get("host", "")
        self.dead_port = int(args.dead_port or dead.get("port", 80))
        # DNAT target = the decoy's REAL reachable address (where the router sends
        # the redirected traffic). This is distinct from server.public_base, which
        # is only the URL the camera uses to download files (and in cross-subnet
        # setups must be the dead host so the file fetch also rides the redirect).
        self.decoy_ip, self.decoy_port = _host_port(
            args.decoy or redirect.get("decoy_target", ""), 8080
        )
        # IOT_INTERFACE represents the router interface for the isolated IoT network.
        self.in_iface = args.in_iface or redirect.get("in_interface", "")

        mode = (args.mode or redirect.get("mode", "auto")).lower()
        if mode == "auto":
            mode = "same-subnet" if _same_subnet(self.camera_ip, self.decoy_ip) else "cross-subnet"
        if mode not in ("same-subnet", "cross-subnet"):
            raise SystemExit(f"invalid mode: {mode}")
        self.mode = mode

        missing = [k for k in ("camera_ip", "dead_ip", "decoy_ip") if not getattr(self, k)]
        if missing:
            raise SystemExit(
                "missing required values: " + ", ".join(missing)
                + "\nset them in the config or via --camera-ip/--dead-ip/--decoy"
            )


# --------------------------------------------------------------------------- #
# Rule model (shared by print and the automated path)
# --------------------------------------------------------------------------- #

def iptables_specs(p: Params) -> list[list[str]]:
    """Return iptables rule bodies (without the leading 'iptables'/'-I'/'-D' verb)
    that together form the redirect. Each is a list of args after '-t nat'."""
    iface = ["-i", p.in_iface] if p.in_iface else []
    dnat = [
        "PREROUTING", *iface,
        "-s", p.camera_ip, "-d", p.dead_ip, "-p", "tcp", "--dport", str(p.dead_port),
        "-m", "comment", "--comment", COMMENT,
        "-j", "DNAT", "--to-destination", f"{p.decoy_ip}:{p.decoy_port}",
    ]
    specs = [dnat]
    if p.mode == "same-subnet":
        # Hairpin: make the redirected flow return via the router.
        snat = [
            "POSTROUTING",
            "-s", p.camera_ip, "-d", p.decoy_ip, "-p", "tcp", "--dport", str(p.decoy_port),
            "-m", "comment", "--comment", COMMENT,
            "-j", "MASQUERADE",
        ]
        specs.append(snat)
    return specs


def iptables_cmd(spec: list[str], verb: str) -> str:
    """verb is '-I' (arm) or '-D' (disarm)."""
    return "iptables -t nat " + verb + " " + " ".join(spec)


def nft_text(p: Params, action: str) -> str:
    iface = f'iifname "{p.in_iface}" ' if p.in_iface else ""
    if action == "arm":
        chains = [
            "    chain prerouting {",
            "        type nat hook prerouting priority dstnat; policy accept;",
            f"        {iface}ip saddr {p.camera_ip} ip daddr {p.dead_ip} "
            f"tcp dport {p.dead_port} dnat to {p.decoy_ip}:{p.decoy_port}",
            "    }",
        ]
        if p.mode == "same-subnet":
            chains += [
                "    chain postrouting {",
                "        type nat hook postrouting priority srcnat; policy accept;",
                f"        ip saddr {p.camera_ip} ip daddr {p.decoy_ip} "
                f"tcp dport {p.decoy_port} masquerade",
                "    }",
            ]
        body = "\n".join(chains)
        return f"nft -f - <<'EOF'\ntable ip {COMMENT} {{\n{body}\n}}\nEOF"
    return f"nft delete table ip {COMMENT}"


# --------------------------------------------------------------------------- #
# print
# --------------------------------------------------------------------------- #

def cmd_print(p: Params, tool: str):
    print(f"# mistnet redirect ({p.mode}) for camera {p.camera_ip} "
          f"-> decoy {p.decoy_ip}:{p.decoy_port} (standing in for {p.dead_ip}:{p.dead_port})")
    if p.mode == "cross-subnet":
        print("# cross-subnet: only DNAT is needed (return traffic goes via the router).")
    else:
        print("# same-subnet: DNAT plus a return-path SNAT (hairpin) so replies go via the router.")
    print()
    if tool in ("iptables", "both"):
        print("# --- iptables (fw3). Arm: -I, Disarm: -D ---")
        for spec in iptables_specs(p):
            print(iptables_cmd(spec, "-I"))
        print("# undo:")
        for spec in iptables_specs(p):
            print(iptables_cmd(spec, "-D"))
        print("# note: on fw3 a DNAT (port forward) is auto-accepted through the forward")
        print("#       chain (conntrack ctstate DNAT), so no extra forward rule is needed.")
        print()
    if tool in ("nft", "both"):
        print("# --- nftables (fw4). Self-contained table; delete it to undo everything ---")
        print(nft_text(p, "arm"))
        print("# undo:")
        print(nft_text(p, "disarm"))
        print()
    print("# --- verify 'nothing changed' (run on the router) ---")
    print("#   before arming:  iptables-save > /tmp/mistnet.before   (or: nft list ruleset)")
    print("#   after disarming: iptables-save > /tmp/mistnet.after")
    print("#   diff <(grep -v '^#' /tmp/mistnet.before) <(grep -v '^#' /tmp/mistnet.after) && echo UNCHANGED")


# --------------------------------------------------------------------------- #
# automated path (SSH)
# --------------------------------------------------------------------------- #

def ssh_base(args) -> list[str]:
    if not args.router_ssh:
        raise SystemExit("arm/disarm/verify need --router-ssh user@host")
    cmd = ["ssh", "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
    if args.router_key:
        cmd += ["-i", args.router_key]
    if args.router_known_hosts:
        cmd += ["-o", f"UserKnownHostsFile={args.router_known_hosts}"]
    cmd.append(args.router_ssh)
    return cmd


def ssh_run(args, remote: str) -> str:
    res = subprocess.run(ssh_base(args) + ["--", remote],
                         capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"ssh failed ({res.returncode}): {res.stderr.strip()}")
    return res.stdout


_COUNTER = re.compile(r"\[\d+:\d+\]")


def _normalise(save: str) -> str:
    """Strip comments and packet/byte counters so a diff reflects rules only."""
    out = []
    for line in save.splitlines():
        if line.startswith("#"):
            continue
        out.append(_COUNTER.sub("[0:0]", line))
    return "\n".join(out)


def snapshot_path(args) -> Path:
    return Path(args.snapshot or "./logs/redirect-baseline.snapshot")


def cmd_arm(p: Params, args):
    if args.tool != "iptables":
        raise SystemExit("the automated arm/disarm path currently drives iptables only; "
                         "for nft routers use 'print' and apply by hand")
    snap = snapshot_path(args)
    snap.parent.mkdir(parents=True, exist_ok=True)
    before = ssh_run(args, "iptables-save")
    snap.write_text(before)
    print(f"# baseline saved to {snap}")
    for spec in iptables_specs(p):
        ssh_run(args, iptables_cmd(spec, "-I"))
    present = ssh_run(args, f"iptables-save | grep -c -- '--comment {COMMENT}' || true").strip()
    print(f"# armed: {present} mistnet rule(s) now present on the router ({p.mode})")


def cmd_disarm(p: Params, args):
    if args.tool != "iptables":
        raise SystemExit("the automated arm/disarm path currently drives iptables only")
    for spec in iptables_specs(p):
        # Deleting is idempotent-ish: try, ignore 'No chain/target/match' on repeat.
        res = subprocess.run(ssh_base(args) + ["--", iptables_cmd(spec, "-D")],
                             capture_output=True, text=True)
        if res.returncode != 0 and "does a matching rule exist" not in res.stderr.lower():
            print(f"# warning while removing a rule: {res.stderr.strip()}", file=sys.stderr)
    after = ssh_run(args, "iptables-save")
    remaining = sum(1 for ln in after.splitlines() if f"--comment {COMMENT}" in ln)
    print(f"# disarmed: {remaining} mistnet rule(s) remain (expected 0)")
    snap = snapshot_path(args)
    if snap.is_file():
        if _normalise(snap.read_text()) == _normalise(after):
            print("# VERIFY: ruleset is identical to the pre-arm baseline (nothing changed).")
        else:
            print("# VERIFY: ruleset DIFFERS from baseline - inspect before trusting:")
            _print_diff(_normalise(snap.read_text()), _normalise(after))
    else:
        print(f"# (no baseline snapshot at {snap}; cannot prove unchanged)")


def cmd_verify(p: Params, args):
    after = ssh_run(args, "iptables-save")
    snap = snapshot_path(args)
    mist = [ln for ln in after.splitlines() if f"--comment {COMMENT}" in ln]
    print(f"# {len(mist)} mistnet rule(s) currently on the router")
    for ln in mist:
        print("#   " + ln)
    if snap.is_file():
        same = _normalise(snap.read_text()) == _normalise(after)
        print("# vs baseline:", "IDENTICAL" if same else "DIFFERS")


def _print_diff(a: str, b: str):
    import difflib
    for line in difflib.unified_diff(a.splitlines(), b.splitlines(),
                                     "baseline", "current", lineterm=""):
        print("#   " + line)


# --------------------------------------------------------------------------- #

def main(argv=None):
    ap = argparse.ArgumentParser(description="mistnet redirect")
    ap.add_argument("action", choices=["print", "arm", "disarm", "verify"])
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--camera-ip")
    ap.add_argument("--dead-ip")
    ap.add_argument("--dead-port", type=int)
    ap.add_argument("--decoy", help="decoy address (host:port or URL)")
    ap.add_argument("--in-iface", dest="in_iface", metavar="IOT_INTERFACE",
                    help="router interface for the isolated IoT network")
    ap.add_argument("--mode", choices=["auto", "same-subnet", "cross-subnet"])
    ap.add_argument("--tool", choices=["iptables", "nft", "both"], default="iptables")
    ap.add_argument("--router-ssh", help="user@host of the router (arm/disarm/verify)")
    ap.add_argument("--router-key", help="SSH key path for the router")
    ap.add_argument("--router-known-hosts", help="known_hosts file for the router")
    ap.add_argument("--snapshot", help="local baseline snapshot path "
                                       "(default ./logs/redirect-baseline.snapshot)")
    args = ap.parse_args(argv)

    p = Params(args)
    if args.action == "print":
        cmd_print(p, args.tool)
    elif args.action == "arm":
        cmd_arm(p, args)
    elif args.action == "disarm":
        cmd_disarm(p, args)
    elif args.action == "verify":
        cmd_verify(p, args)


if __name__ == "__main__":
    main()
