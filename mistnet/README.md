# mistnet

A local stand-in for the ULO camera's dead firmware-update (FOTA) cloud.

The ULO is an owl-shaped camera whose vendor (Mu Design) is gone and whose update
server (`34.232.121.46`) was decommissioned years ago. A unit in the field still
"calls out" for updates on every boot and gets nothing back. **mistnet** answers that
call: it stands up a local server that plays the role of the vendor cloud, so a camera
*you own* can be served crafted update responses and community firmware instead of
talking to a host that no longer exists.

The name is the ornithologist's *mist net* — the fine net used to catch an owl. The
camera calls; mistnet catches the call and answers.

---

# ⚠️ WARNING — THESE TOOLS CAN PERMANENTLY BRICK YOUR CAMERA ⚠️

## Any action taken with mistnet — serving updates, redirecting traffic, and **above all the firmware download/install steps — can leave your ULO in an unrecoverable state.**

The firmware-**install** path (`camera install` / `fotaInstallFirmware`) has been
observed to **wedge the camera's head MCU**: the head stops working, boots into an
endless update/recovery loop, and **cannot be recovered over the network — only a
hardware (SWD/UART) reflash of the STM32 can bring it back.** A power-cycle does **not**
fix it. See [What we learned](#what-we-learned).

**Use only on a device you own and are fully prepared to lose. You accept all risk.**

---

> **Status: WORKING.** The decoy server, camera driver, redirect backend and firmware
> tools are built and have been exercised end-to-end against a real ULO: a camera on an
> isolated VLAN was served a crafted version check, downloaded a full firmware image from
> the decoy, and reached the "ready to install" state. The flashing (install) step is
> implemented but is the known-fragile part — see [What we learned](#what-we-learned).
> Nothing runs against a network or device until you invoke it deliberately.

---

## Purpose and scope

Give any ULO owner the tooling to run their own FOTA lab against **their own camera on
their own network**, in order to:

1. **Discover / confirm the update response format** the camera requires — the version
   check (`listAllObjects`) and the per-component download lists (`listStmObjects`,
   `listApkObjects`, `listApqObjects`). The vendor server is dead, so the *camera itself*
   is the only remaining authority on what a valid response looks like; mistnet lets you
   serve candidate responses and observe what the camera accepts or rejects.
2. **Serve community firmware** to a camera over the same path the vendor used, as a step
   toward community-maintained firmware for an abandoned device.

### Out of scope / non-goals

- **Not** a tool for touching devices you do not own, or networks you are not responsible
  for. See [Safety and legal](#safety-and-legal).
- **Not** an attack on live vendor infrastructure — the vendor host is gone; mistnet only
  ever talks to a camera you control.
- **Not** a universal router configurator. The redirect step depends on each person's
  network gear; mistnet automates one reference case (Linux + iptables over SSH) and
  documents the rest as manual steps (see [Redirect backend](#redirect-backend)).
- Hardware access paths (UART, EDL, JTAG, SD-boot) are a separate concern, documented
  elsewhere in this repository.

---

## Requirements

### Functional

- **F1** Serve the FOTA version-check response with configurable component versions.
- **F2** Serve the per-component download-list responses (STM / APK / APQ), with
  configurable field sets, so the required "kitchen-sink" format can be found by
  experiment.
- **F3** Serve firmware/APK files for download by the camera.
- **F4** Log every request the camera makes to a local file, so the FOTA conversation can
  be reconstructed.
- **F5** Drive the camera's own FOTA API (login, trigger version check, start/stop
  download, poll status, install) so a run can be exercised from the network.
- **F6** Redirect a chosen camera's traffic for the dead cloud host to the local server,
  and undo that redirect, on demand.

### Hard constraints

- **C1 — Configurable.** No network address, MAC, hostname, port, or path is hard-coded.
  Everything comes from a config file and/or command-line arguments.
- **C2 — Operator details never reach the repository.** mistnet is built so you can run it,
  and contribute back to it, without your own network details ever leaking into version
  control. The repo ships `config.example.toml` with placeholders only; your real
  addresses, MACs, credentials and keys live in git-ignored files or are supplied at
  runtime, and are never written to a tracked file.
- **C3 — Fully reversible, on-demand on/off.** Arming and disarming are explicit, single
  commands. After disarming, the router's packet-filter is byte-for-byte what it was
  before. mistnet can *prove* this (see
  [Reversibility](#reversibility-and-the-verify-contract)). Nothing is persisted on the
  router; a router reboot alone clears anything mistnet added.
- **C4 — Portable / reusable.** Another person with a different ULO, a different router,
  and a different host can run mistnet by supplying their own values. What genuinely
  cannot be generalised is isolated behind a documented interface, not baked in.
- **C5 — Host-safe.** The local server runs in a container. The host's own networking is
  not modified (no host firewall edits, no host DHCP, no host forwarding).

### Safety

- **S1** Operates only against a single, explicitly named camera and the single dead
  vendor host. No broad or LAN-wide interception.
- **S2** The destructive step (flashing firmware) is strictly separate from the safe step
  (discovering the response format). They are different commands with different warnings.

---

## How it works

On boot (and on demand via its API) the camera requests updates from the vendor cloud at
a hard-coded IP over **plain HTTP on port 80**. That host is dead, so the request goes
nowhere.

mistnet inserts two things:

1. **A decoy server** — a local HTTP server that answers as the vendor cloud would:
   returns the version-check JSON, the component download lists, and the firmware files.
2. **A redirect** — a narrowly-scoped rule that sends *only* that one camera's traffic for
   *only* the dead vendor IP on *only* port 80 to the decoy server. Everything else on the
   network is untouched.

The camera cannot be pointed anywhere by hand (it takes all its network settings from the
Wi-Fi it joins, via DHCP) and it talks to an IP literal (so DNS tricks do not apply), and
it ignores unsolicited ARP. The only clean lever is therefore the router, which both
serves the camera DHCP and routes it. mistnet applies the redirect there as an **ephemeral
rule that is never written to the router's saved configuration**.

### Two topologies

The exact rules depend on where the decoy lives relative to the camera:

- **cross-subnet** — the camera is on an isolated VLAN/segment and the decoy runs on a
  different subnet (e.g. the camera on an IoT VLAN, the decoy on the LAN). The return path
  already goes through the router, so a **single DNAT rule** is enough; the router's
  forward policy accepts the DNAT'd connection. In this case the *download URL the decoy
  advertises* must be the **dead-host address**, so the camera's file fetch also rides the
  same DNAT (the camera usually cannot reach the decoy's real address across the VLAN
  boundary).
- **same-subnet** — the camera and the decoy sit on one subnet. A plain redirect would
  make the decoy's replies bypass the router and reach the camera directly, which the
  camera rejects. mistnet therefore pairs the DNAT with a return-path **SNAT (hairpin
  MASQUERADE)** so the redirected flow goes back through the router and is correctly
  un-translated. Here the advertised download URL can be the decoy's own LAN address.

`mistnet redirect` auto-detects which case applies by comparing the camera and decoy /24s;
you can force either with `mode` in the config.

---

## Architecture

mistnet separates a **portable core** (identical for everyone) from a **router-specific
redirect step** (the only part that depends on a person's specific gear).

```
mistnet/
  README.md                 this document
  config.example.toml       placeholder config (committed)
  .gitignore                keeps real config, firmware, logs, captures out of git
  mistnet                   CLI entry point (serve / redirect / camera / crc / patch)
  server/
    fota_server.py          the decoy FOTA server (portable core, stdlib only)
  container/
    Dockerfile              python:3.13-alpine image for the decoy
    docker-compose.yml      manual-start lifecycle (never auto-starts)
  camera/
    camera.py               camera FOTA driver over the camera's HTTP API (stdlib only)
  redirect/
    redirect.py             redirect backend: arm/disarm/verify/print, over SSH to router
  firmware_tools/
    stm32_crc.py            verify STM32 head-firmware CRC-32
    stm32_patch.py          patch an STM32 head image and fix its CRC
```

### Portable core

- **Decoy server** (`server/fota_server.py`) — stdlib-only HTTP server. Config-driven
  responses for the version check (`listAllObjects`) and the component lists
  (`listStmObjects` / `listApkObjects` / `listApqObjects`), plus a firmware file directory
  with a path-traversal guard. The download URL, per-component field set, versions, and
  file names all come from the config. It auto-fills `size` / `md5` / `crc32` from the real
  file when you leave them blank. Every request is logged to stdout (unbuffered, so it
  shows live in `docker logs`) and to a file.
- **Container** (`container/`) — the server runs in an Alpine + Python container with a
  published port (`8080`). `restart: "no"` and no auto-start: it only runs when you start
  it, and stopping it is the off switch for the server half. The host firewall is not
  touched.
- **Camera driver** (`camera/camera.py`) — a client that logs in to the camera's local
  **HTTP API** and drives the FOTA sequence (version check → start/stop download → poll
  status → install). The ULO exposes no SSH, ADB or Telnet, so the HTTP API is the only way
  to drive it from the network. Camera address comes from config/args; credentials come
  from `--user`/`$ULO_USER` + `$ULO_PASSWORD`, the git-ignored config, or an interactive
  prompt — never from a tracked file, and the token is held in memory only, never printed.
- **firmware_tools** — STM32 CRC-32 verify and a binary patcher that recomputes the CRC.

### Redirect backend

`redirect/redirect.py` implements a small contract over SSH to the router:

- **`print`** — print the exact rules it would apply (no SSH, no changes), for review or to
  run by hand on a router mistnet cannot drive.
- **`arm`** — snapshot the router's current packet-filter as a baseline, then insert the
  scoped rules (tagged with a `mistnet` comment, added with `-I`).
- **`disarm`** — remove exactly the tagged rules it added (`-D`), then re-verify against the
  baseline.
- **`verify`** — diff a normalised dump of the router's ruleset (counters and comments
  stripped) against the pre-arm baseline and report whether it is identical.

It generates **iptables** rules (the validated reference path — this is what OpenWrt/fw3
and most consumer Linux firmwares still use) and can also emit an **nftables** variant. All
specifics — router SSH target, SSH key path, camera IP, dead-host IP, decoy endpoint,
ingress interface — are config values or arguments. The rules are runtime-only: they are
never written to the router's saved config and are not referenced by any startup script,
so reloading the firewall or rebooting the router also clears them.

> **Reference case validated:** a GL-iNet-class router running OpenWrt with the legacy
> **iptables/fw3** firewall. On fw3 the `FORWARD` chain auto-accepts DNAT'd connections
> (`-m conntrack --ctstate DNAT -j ACCEPT`), which is why the cross-subnet case needs only
> the single DNAT rule.

### When the router is not Linux (or you'd rather not touch it)

> Ideation, not yet built. These sketch how an operator on non-Linux or locked-down
> networking gear can still reach the same outcome. The key realisation: the decoy server
> and the camera driver do not care *how* the camera's traffic arrives — they only need the
> camera's requests for the dead host (over port 80) to land on a Linux box running the
> decoy, with a working return path. So the job on a non-Linux router shrinks to **"send
> this one camera's dead-host traffic toward a Linux helper"**, which even basic routers can
> often do. In rough order of how little the router has to support:

1. **Static route to a Linux helper.** If the router can add a static route, point the dead
   host (`<dead-ip>/32`) at a Linux box (e.g. the host running the mistnet container) as
   next hop. That Linux helper then does the DNAT + decoy locally — the non-Linux router
   contributes a single route and nothing else. *Reversibility: operator removes the one
   static route; it is persistent config, so it is the operator's to track (not the
   ephemeral, self-clearing kind the iptables backend uses).*
2. **Isolate the camera on a network gated by a Linux box.** If the router can make a guest
   network / separate SSID or VLAN, put the camera on it and set that segment's gateway to a
   Linux helper (or let the helper serve DHCP for it). The helper becomes the camera's
   gateway and does everything. *Bonus: when the helper is the real gateway there is no
   same-subnet "hairpin", so no return-path SNAT is needed — the cleanest topology.*
3. **Redirect to the container itself.** Give the mistnet container its own address on the
   LAN (e.g. a macvlan interface) so it can act as the camera's gateway or route target
   directly, without a separate helper. Same no-hairpin benefit as (2) when it is the
   gateway.
4. **Inline / standalone Linux device.** Where the main router cannot help at all, place a
   small Linux device (a spare single-board computer, a travel router flashed with a Linux
   firmware, etc.) in the path — either as a dedicated AP the camera joins, or bridged
   inline — and run the redirect backend plus the decoy there. The production router is
   never touched.
5. **DNS redirect — noted but not applicable to ULO.** On devices that reach their cloud by
   *hostname*, pointing that name at a Linux helper via the router's DNS is often the
   simplest lever. The ULO uses a hard-coded **IP literal** for FOTA, so DNS does not help
   *here* — recorded so the technique, and why it is excluded for this device, are explicit.

Approaches (2)–(4) turn the Linux helper into the camera's gateway, which both removes the
hairpin/SNAT complication and keeps all interception off the production router. Approaches
(1)–(2) involve persistent router config the operator applies and reverts themselves;
mistnet's `verify` "nothing changed" guarantee covers only the backend it drives directly.

---

## Configuration

All configuration is placeholder-only in the repo. Copy `config.example.toml` to
`config.toml` (git-ignored) and fill in your own values. The example file documents every
field; the essentials:

```toml
[camera]
host = "CAMERA_IP"              # your ULO's current LAN address
# user / password: optional, for the admin-only FOTA ops. If set here, config.toml
# stays git-ignored and local. Otherwise supply via $ULO_USER / $ULO_PASSWORD or prompt.

[dead_cloud]
host = "34.232.121.46"          # the vendor's decommissioned FOTA host (public, documented)
port = 80
path_prefix = "/ulo/index.php/s3"

[server]
bind = "0.0.0.0"
port = 8080
# The URL the camera uses to DOWNLOAD files:
#   same-subnet  -> the decoy's own LAN address, e.g. http://10.0.0.5:8080
#   cross-subnet -> the DEAD-CLOUD address, so the fetch also rides the redirect
public_base = "http://DECOY_HOST:8080"
firmware_dir = "./firmware"
log_file = "./logs/mistnet.log"

[versions]                      # advertised in the version check; higher than the camera's
stm = "99"                      # forces that component's update path
apq = "99"
apk = "99"

[components.stm]                # per component: which list endpoint, which file, what fields
list_endpoint = "listStmObjects"
file = "ulo_stm.bin"
[components.stm.fields]
version = "99"
size = 0                        # 0 / "" = let the server fill in the real value
md5 = ""
crc32 = ""

[redirect]
mode = "auto"                   # auto | same-subnet | cross-subnet
# IOT_INTERFACE: the router interface for the isolated IoT network. Leave empty if unsure.
in_interface = ""
decoy_target = "DECOY_HOST:8080"  # the decoy's REAL reachable host:port (NOT public_base)
```

### Secrets handling

- Camera credentials: supplied by environment variable, interactive prompt, or the
  git-ignored config; never written to a tracked file, never printed, never logged.
- Router access: the user's own SSH key, referenced by path given as an argument
  (`--router-ssh` / `--router-key`); never stored in config.
- `.gitignore` in this folder excludes `config.toml`, `*.env`, the `firmware/` contents,
  any key/keystore, run logs, and captured requests.

---

## Usage

```bash
# 1. Start the decoy server (container)
cd container && docker compose up -d       # start; prints the local endpoint on :8080
docker compose logs -f decoy               # watch the camera's requests live
docker compose down                        # stop; leaves nothing running

# 2. Arm the redirect for your camera (SSH to the router)
./mistnet redirect print    --config config.toml     # show the rules, change nothing
./mistnet redirect arm      --router-ssh root@ROUTER --router-key ~/.ssh/key --camera CAMERA_IP
./mistnet redirect verify   --router-ssh root@ROUTER --router-key ~/.ssh/key
./mistnet redirect disarm   --router-ssh root@ROUTER --router-key ~/.ssh/key   # remove + re-verify

# 3. Exercise FOTA on the camera (camera HTTP API)
./mistnet camera state                     # no auth; current status
./mistnet camera check                     # login + trigger the cloud version check
./mistnet camera download                  # start download; poll status
./mistnet camera status                    # poll fota status / count / install-available
./mistnet camera install                   # DANGER: flash the downloaded image (see below)

# Firmware helpers
./mistnet crc   firmware/ulo_stm.bin       # verify an STM32 head image's CRC-32
./mistnet patch ...                        # patch an image and fix its CRC
```

### Field-set discovery workflow

The practical way to find the response format the camera demands, using the camera as the
oracle that replaced the dead server:

1. Serve a known-good ("kitchen-sink") component-list response.
2. Power-cycle the camera, then trigger the version check and a download, and confirm the
   camera accepts it.
3. Remove or alter one field at a time and re-run, bisecting toward the minimal accepted
   set. **Each iteration needs a power-cycle** — see below.
4. Record which fields are required. The server logs and camera status make each outcome
   observable.

This whole workflow is **safe** — it serves responses and reads status. It does **not**
flash anything. Flashing is a separate, clearly-marked command.

---

## What we learned

Validated against a real ULO (version `10.1308` = APQ:10 / APK:13 / STM:08) on an isolated
IoT VLAN, decoy on the LAN, iptables/fw3 router:

- **The response format works.** The camera accepts `listAllObjects` returning the advertised
  versions, and a component list returning `{"data": {"url": ..., "version": ..., "size": ...,
  "md5": ..., "crc32": ...}}`. A full firmware image downloaded successfully and the camera
  reached `isInstall: 0` ("ready to install").
- **The version check fires once per boot.** `CheckVersionOnCloud` only re-queries the cloud
  on a fresh boot; re-calling the API afterwards is a no-op. So each discovery iteration
  needs a **power-cycle** of the camera.
- **The download must be triggered explicitly.** After the version check, start the fetch
  with `fotaStartDownload?download=start` (`mistnet camera download`); it does not begin on
  its own.
- **Cross-subnet needs the dead-host download URL.** Because the camera on the isolated VLAN
  cannot reach the decoy's real LAN address, the URL the decoy advertises must point at the
  dead host so the file fetch rides the same DNAT. (`server.public_base` =
  `http://34.232.121.46`, while `redirect.decoy_target` is the decoy's real address — the
  two are deliberately different here.)
- **Install is the fragile step.** `fotaInstallFirmware` (`mistnet camera install`) is the
  real remaining blocker: the camera can stop responding during/after the apply and need a
  **power-cycle to recover**. This is the frontier of the work, not a solved path — treat it
  as experimental and only ever against a unit you are willing to recover by hand.

---

## Reversibility and the verify contract

Reversibility is a feature of the tool, not a promise to remember by hand:

- The redirect rules are **ephemeral and tagged** (a `mistnet` comment). They are additive —
  inserted with `-I`, never editing existing router rules or saved config.
- `arm` snapshots the router's packet-filter first; `disarm` removes exactly the tagged
  rules it added and re-checks.
- `verify` captures a normalised dump of the router's ruleset (counters and comments
  stripped) **before arming** and **after disarming**, and reports whether they are
  identical — the demonstrable form of "nothing ever changed". A router reboot alone also
  clears everything, since nothing was written to saved config.
- The server half leaves nothing on the host: a container with a published port, stopped on
  `docker compose down`.

---

## Safety and legal

- Use mistnet **only against a ULO you own, on a network you are responsible for.** Probing
  or redirecting a device or network you do not own is unlawful in most jurisdictions, and
  the offence turns on authorisation, not on technique.
- mistnet never contacts live third-party infrastructure; it stands in for a host that no
  longer exists and talks only to your camera.
- Flashing firmware carries risk up to and including bricking the device. mistnet keeps the
  safe discovery workflow and the flashing step as separate, clearly-labelled operations.
- This project is not affiliated with Mu Design. "ULO" is used only to identify the device
  the tool works with. No vendor code or firmware is redistributed here.

---

## Roadmap

1. ~~Spec.~~ done
2. ~~Portable core: decoy server + container + example config.~~ done
3. ~~Redirect backend (iptables reference, nftables variant, print/arm/disarm/verify).~~ done
4. ~~Camera driver (HTTP API).~~ done
5. ~~Field-set discovery against a live owned camera; confirm the response format.~~ done
6. **Flashing path.** The install step is implemented but unreliable (camera hangs, needs a
   power-cycle). Understanding and stabilising `fotaInstallFirmware` is the open work.
7. Community firmware: once install is reliable, document a reproducible flash of a
   community image.
