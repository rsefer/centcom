#!/usr/bin/env python3
"""Where to reach a host when <host>.local does not resolve: its Tailscale address.

Used by the workstation scripts that SSH to hosts. The fallback applies only when the
.local name cannot be resolved and Tailscale is connected here. SSH still checks the
host key saved for <host>.local.

    hostaddr.py <host>    print the Tailscale address to use, or nothing
"""
import functools
import json
import shutil
import socket
import subprocess
import sys

MAC_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


def resolves(name):
    try:
        socket.getaddrinfo(name, 22)
    except OSError:
        return False
    return True


def tailscale_ip(host):
    """The host's IPv4 tailnet address, or None when Tailscale is off or does not know it."""
    try:
        done = subprocess.run([shutil.which("tailscale") or MAC_CLI, "status", "--json"],
                              capture_output=True, text=True, timeout=10)
        status = json.loads(done.stdout)
        if status.get("BackendState") != "Running":
            return None
        for peer in (status.get("Peer") or {}).values():
            # The first DNS label is the unique machine name; HostName is whatever it reports.
            if peer.get("DNSName", "").split(".")[0].lower() == host.lower():
                return next((ip for ip in peer.get("TailscaleIPs", []) if "." in ip), None)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


@functools.lru_cache(maxsize=None)
def fallback(host):
    """The address to use instead of <host>.local, or None to connect as usual."""
    if resolves(f"{host}.local"):
        return None
    ip = tailscale_ip(host)
    if ip:
        print(f"{host}.local not found; using Tailscale ({ip})", file=sys.stderr)
    return ip


def ssh_options(host):
    """ssh options for the fallback; empty when <host>.local is fine."""
    ip = fallback(host)
    return ["-o", f"HostName={ip}", "-o", f"HostKeyAlias={host}.local"] if ip else []


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: hostaddr.py <host>")
    print(fallback(sys.argv[1].removesuffix(".local")) or "")
