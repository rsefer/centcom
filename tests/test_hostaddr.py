"""Falling back to Tailscale when <host>.local does not resolve (scripts/hostaddr.py)."""
import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hostaddr", ROOT / "scripts" / "hostaddr.py")
hostaddr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hostaddr)


def status(state="Running"):
    return subprocess.CompletedProcess([], 0, json.dumps({"BackendState": state, "Peer": {"k": {
        "DNSName": "eastcom.example.ts.net.", "TailscaleIPs": ["100.1.2.3", "fd7a::1"]}}}), "")


class FallbackTests(unittest.TestCase):
    def options(self, host="eastcom", resolves=False, state="Running"):
        hostaddr.fallback.cache_clear()
        with patch.object(hostaddr, "resolves", return_value=resolves), \
                patch.object(hostaddr.subprocess, "run", return_value=status(state)), \
                patch("sys.stderr"):
            return hostaddr.ssh_options(host)

    def test_tailscale_is_used_only_when_the_local_name_fails(self):
        self.assertEqual(self.options(), ["-o", "HostName=100.1.2.3", "-o", "HostKeyAlias=eastcom.local"])
        self.assertEqual(self.options(resolves=True), [])

    def test_nothing_changes_without_tailscale_or_for_an_unknown_host(self):
        self.assertEqual(self.options(state="Stopped"), [])
        self.assertEqual(self.options(host="farcom"), [])


if __name__ == "__main__":
    unittest.main()
