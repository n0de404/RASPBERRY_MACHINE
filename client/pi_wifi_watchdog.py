#!/usr/bin/env python3
"""Watch the production LAN and reconnect a saved NetworkManager Wi-Fi profile."""

import argparse
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time
from urllib.parse import urlsplit
from uuid import UUID


NAME = "raspberry-machine-wifi"
CONFIG = Path("/etc") / f"{NAME}.json"
STATE = Path("/var/lib") / NAME / "state.json"
SCRIPT = Path("/usr/local/lib/raspberry-machine/pi_wifi_watchdog.py")
UNITS = Path("/etc/systemd/system")
FAILURES_BEFORE_RECONNECT = 3
RECONNECT_COOLDOWN_SECONDS = 60
RECONNECTS_BEFORE_REBOOT = 2
DEFAULT_PING_HOST = "192.168.10.1"

SERVICE = f"""[Unit]
Description=Raspberry Machine Wi-Fi watchdog
After=NetworkManager.service
Requires=NetworkManager.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 {SCRIPT} --config {CONFIG}
StateDirectory={NAME}
TimeoutStartSec=90
"""

TIMER = f"""[Unit]
Description=Check the Raspberry Machine Wi-Fi connection

[Timer]
OnBootSec=45s
OnUnitInactiveSec=30s
AccuracySec=1s
RandomizedDelaySec=8s
Unit={NAME}.service

[Install]
WantedBy=timers.target
"""


def run(*command, timeout=5):
    return subprocess.run(
        command, capture_output=True, text=True, timeout=timeout, check=True,
        env={**os.environ, "LC_ALL": "C"},
    ).stdout.strip()


def active_profile(interface):
    rows = run("nmcli", "-t", "-f", "UUID,DEVICE", "connection", "show", "--active")
    for row in rows.splitlines():
        profile, _, device = row.partition(":")
        if device == interface:
            return str(UUID(profile))
    return ""


def server_reachable(host, port):
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False


def ping_reachable(host):
    try:
        run("ping", "-n", "-c", "1", "-W", "3", host, timeout=5)
    except subprocess.CalledProcessError as error:
        if error.returncode == 1 or (
            error.returncode == 2
            and any(reason in (error.stderr or "") for reason in (
                "Network is unreachable", "No route to host", "Network is down",
            ))
        ):
            return False
        raise
    return True


def reconnect(config, current_profile):
    profile = config["profile"]
    if current_profile:
        try:
            run("nmcli", "--wait", "8", "connection", "down", "uuid", profile, timeout=10)
        except subprocess.SubprocessError as error:
            print(f"Could not deactivate the saved Wi-Fi profile: {error}", flush=True)
    try:
        run("nmcli", "--wait", "18", "connection", "up", "uuid", profile,
            "ifname", config["interface"], timeout=20)
    except subprocess.SubprocessError as error:
        print(f"Could not activate the saved Wi-Fi profile: {error}", flush=True)


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {}


def save_state(state):
    temporary = STATE.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(state, stream)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(STATE)
    if os.name == "posix":
        directory = os.open(STATE.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def check_connection(config, check_only):
    ping_host = config.get("ping_host", DEFAULT_PING_HOST)
    radio_on = run("nmcli", "radio", "wifi") == "enabled"
    if check_only:
        result = "reachable" if ping_reachable(ping_host) else "unreachable"
        print(f"Wi-Fi radio: {'enabled' if radio_on else 'disabled'}; ping {ping_host}: {result}")
        return

    if not radio_on:
        print("Wi-Fi radio is off. Turning it on.", flush=True)
        run("nmcli", "radio", "wifi", "on", timeout=8)
        if not active_profile(config["interface"]):
            reconnect(config, "")
    state = load_state()
    if ping_reachable(ping_host):
        if state:
            save_state({})
            print(f"Ping to {ping_host} recovered.", flush=True)
        return

    state["failures"] = min(FAILURES_BEFORE_RECONNECT, int(state.get("failures", 0)) + 1)
    now = time.time()
    ready = state["failures"] >= FAILURES_BEFORE_RECONNECT
    cooling_down = now - state.get("attempt_at", float("-inf")) < RECONNECT_COOLDOWN_SECONDS
    if not ready or cooling_down:
        save_state(state)
        return

    if ping_reachable(ping_host):
        save_state({})
        return
    profile = config["profile"]
    current_profile = active_profile(config["interface"])
    if current_profile and current_profile != profile:
        state["failures"] = 0
        save_state(state)
        return
    state["attempt_at"] = now
    save_state(state)
    print(f"No ping reply from {ping_host}. Reconnecting {config['interface']}.", flush=True)
    reconnect(config, current_profile)
    # Allow the new connection a little time to obtain an address and route.
    for _ in range(3):
        if ping_reachable(ping_host):
            save_state({})
            print(f"Ping to {ping_host} recovered.", flush=True)
            return
        time.sleep(2)
    state["failed_reconnects"] = min(RECONNECTS_BEFORE_REBOOT, state.get("failed_reconnects", 0) + 1)
    save_state(state)
    if state["failed_reconnects"] < RECONNECTS_BEFORE_REBOOT or state.get("reboot_requested"):
        return
    if server_reachable(config["host"], config["port"]):
        print("Dashboard is reachable. Skipping reboot despite the failed ping.", flush=True)
        return
    if ping_reachable(ping_host):
        save_state({})
        return
    # Persist the latch before requesting reboot. Only a good ping resets it.
    state["reboot_requested"] = True
    save_state(state)
    print(f"Ping to {ping_host} and dashboard connection still fail. Rebooting this Pi once.", flush=True)
    run("systemctl", "--no-block", "reboot", timeout=8)


def make_config(server_url, interface, profile, ping_host):
    url = urlsplit(server_url)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
        raise ValueError("Provide the client's HTTP or HTTPS dashboard URL.")
    host = IPv4Address(url.hostname)
    if host.is_loopback or host.is_unspecified:
        raise ValueError("Use the dashboard's LAN address.")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", interface):
        raise ValueError("Provide a Linux wireless interface such as wlan0.")
    return {
        "host": str(host),
        "port": url.port or (443 if url.scheme == "https" else 80),
        "interface": interface,
        "profile": str(UUID(profile)) if profile else "",
        "ping_host": str(IPv4Address(ping_host)),
    }


def install(config):
    if os.geteuid() != 0:
        raise ValueError("Run --install with sudo.")
    if run("systemctl", "is-active", "NetworkManager.service") != "active":
        raise ValueError("NetworkManager must be active.")
    if run("nmcli", "-g", "GENERAL.TYPE", "device", "show", config["interface"]) != "wifi":
        raise ValueError("Choose a NetworkManager Wi-Fi device.")
    config["profile"] = config["profile"] or active_profile(config["interface"])
    if not config["profile"]:
        raise ValueError("Connect the intended Wi-Fi profile before installing, or specify its UUID with --profile.")
    if run("nmcli", "-g", "connection.type", "connection", "show", "uuid", config["profile"]) not in {
        "802-11-wireless", "wifi",
    }:
        raise ValueError("The selected profile must be a saved Wi-Fi profile.")
    if not ping_reachable(config["ping_host"]):
        raise ValueError(f"The ping target {config['ping_host']} must respond before installation.")
    SCRIPT.parent.mkdir(parents=True, exist_ok=True)
    staged_script = SCRIPT.with_suffix(".tmp")
    staged_script.write_bytes(Path(__file__).read_bytes())
    staged_script.chmod(0o644)
    staged_script.replace(SCRIPT)
    CONFIG.write_text(json.dumps(config) + "\n", encoding="utf-8")
    (UNITS / f"{NAME}.service").write_text(SERVICE, encoding="utf-8")
    (UNITS / f"{NAME}.timer").write_text(TIMER, encoding="utf-8")
    run("systemctl", "daemon-reload", timeout=15)
    run("systemctl", "enable", "--now", f"{NAME}.timer", timeout=15)
    print(f"{NAME}.timer enabled for {config['interface']}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--install", action="store_true", help="Install and enable the systemd timer")
    mode.add_argument("--check", action="store_true", help="Report the current connection without changing it")
    parser.add_argument("--interface", default="wlan0")
    parser.add_argument("--server-url", help="Dashboard URL with its LAN IPv4 address")
    parser.add_argument("--ping-host", default=DEFAULT_PING_HOST, help="IPv4 address to ping")
    parser.add_argument("--profile", help="NetworkManager Wi-Fi profile UUID. Defaults to the active profile.")
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args()

    try:
        if args.install and not args.server_url:
            parser.error("--install requires --server-url")
        if args.server_url:
            if not (args.install or args.check):
                parser.error("--server-url requires --install or --check")
            config = make_config(args.server_url, args.interface, args.profile, args.ping_host)
        else:
            config = json.loads(args.config.read_text(encoding="utf-8"))
        if args.install:
            install(config)
        else:
            check_connection(config, args.check)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Wi-Fi watchdog: {error}\n")


if __name__ == "__main__":
    main()
