from __future__ import annotations

import contextlib
import io
import socket
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from ssh_anywhere import TunnelError, open_tunnel
from ssh_anywhere.cli import main
from ssh_anywhere.tunnel import _probe_ssh, _sshd_args


@contextlib.contextmanager
def responder(*blocks: bytes):
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(3)

        def run():
            try:
                conn, _ = server.accept()
                with conn:
                    for block in blocks:
                        conn.sendall(block)
            except OSError:
                pass

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            yield server.getsockname()[1]
        finally:
            thread.join(timeout=3)


class PreflightTests(unittest.TestCase):
    def test_recognizes_ssh_after_preamble(self):
        with responder(b"preamble\r\nSS", b"H-2.0-OpenSSH\r\n") as port:
            self.assertTrue(_probe_ssh("127.0.0.1", port, 1))

    def test_rejects_http_before_spawning_cloudflared(self):
        with responder(b"HTTP/1.1 200 OK\r\n\r\nhello\n") as port:
            with self.assertRaisesRegex(TunnelError, "no SSH server identified"):
                with open_tunnel(port=port, cloudflared=sys.executable):
                    self.fail("must not expose a non-SSH service")

    def test_rejects_invalid_arguments(self):
        for kwargs in ({"host": "192.0.2.10"}, {"host": "localhost"}, {"host": "::1%1"},
                       {"port": 65536}, {"port": True}, {"timeout": float("inf")}, {"timeout": 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                with open_tunnel(**kwargs):
                    self.fail("must reject invalid settings")

    def test_missing_binary(self):
        with self.assertRaisesRegex(TunnelError, "cloudflared not found"):
            with open_tunnel(cloudflared="no-such-cloudflared-binary-for-test"):
                self.fail("must require a connector")

    def test_managed_sshd_refuses_other_listeners(self):
        result = subprocess.CompletedProcess([], 0, "listenaddress 0.0.0.0:2222\n", "")
        with patch("ssh_anywhere.tunnel.subprocess.run", return_value=result):
            with self.assertRaisesRegex(TunnelError, "listen only on 127.0.0.1:2222"):
                _sshd_args("sshd", Path("config"), "127.0.0.1", 2222)

    def test_managed_sshd_accepts_exact_ipv6_listener(self):
        result = subprocess.CompletedProcess([], 0, "listenaddress [::1]:2222\n", "")
        with patch("ssh_anywhere.tunnel.subprocess.run", return_value=result) as launch:
            args = _sshd_args("sshd", Path("config"), "::1", 2222)
        self.assertEqual(launch.call_args.args[0][1], "-T")
        self.assertEqual(args[:3], ["sshd", "-D", "-e"])
        self.assertEqual(args[-2:], ["-p", "2222"])


class LifecycleTests(unittest.TestCase):
    def fake_connector(self, code):
        def command(binary, config, endpoint):
            self.config = config
            self.assertEqual(config.read_text(encoding="utf-8"), "{}\n")
            self.assertRegex(endpoint, r"^127\.0\.0\.1:\d+$")
            return [sys.executable, "-u", "-c", code]

        return patch("ssh_anywhere.tunnel._cloudflared_args", side_effect=command)

    def test_ready_command_and_cleanup(self):
        script = """
import time
print('{"message":"|  https://random-test.trycloudflare.com  |"}')
print('{"message":"Registered tunnel connection"}')
time.sleep(30)
"""
        with self.fake_connector(script), responder(b"SSH-2.0-Test\r\n") as port:
            with open_tunnel(port=port, cloudflared=sys.executable, timeout=4) as tunnel:
                self.assertEqual(tunnel.hostname, "random-test.trycloudflare.com")
                self.assertEqual(tunnel.ssh_command("alice"),
                                 'ssh -o "ProxyCommand=cloudflared access ssh --hostname %h" '
                                 '-l alice random-test.trycloudflare.com')
                self.assertIsNone(tunnel._process.poll())
                with self.assertRaises(ValueError):
                    tunnel.ssh_command("alice; other")
                with self.assertRaises(ValueError):
                    tunnel.ssh_command("-F")
            self.assertIsNotNone(tunnel._process.poll())
            self.assertFalse(self.config.exists())

    def test_wait_fails_on_connector_exit(self):
        script = """
import time
print('https://good.trycloudflare.com')
print('Registered tunnel connection')
time.sleep(1)
raise SystemExit(9)
"""
        with self.fake_connector(script), responder(b"SSH-2.0-Test\r\n") as port:
            with open_tunnel(port=port, cloudflared=sys.executable, timeout=4) as tunnel:
                with self.assertRaisesRegex(TunnelError, "cloudflared stopped \\(exit 9\\)"):
                    tunnel.wait()

    def test_cleans_up_on_early_exit_and_reports_log(self):
        script = "print('{\"message\":\"failed to provision\",\"error\":\"rate limited\"}'); raise SystemExit(3)"
        with self.fake_connector(script), responder(b"SSH-2.0-Test\r\n") as port:
            with self.assertRaisesRegex(TunnelError, "failed to provision: rate limited"):
                with open_tunnel(port=port, cloudflared=sys.executable, timeout=4):
                    self.fail("must not yield on failed startup")
            self.assertFalse(self.config.exists())

    def test_requires_valid_hostname_and_registration(self):
        for lines in (["https://valid.trycloudflare.com"],
                      ["https://wrong.trycloudflare.com.evil.test", "Registered tunnel connection"]):
            script = f"import time; print({chr(10).join(lines)!r}); time.sleep(30)"
            with self.subTest(lines=lines), self.fake_connector(script), responder(b"SSH-2.0-Test\r\n") as port:
                with self.assertRaisesRegex(TunnelError, "did not register"):
                    with open_tunnel(port=port, cloudflared=sys.executable, timeout=0.6):
                        self.fail("must not yield before correct hostname and connection")
                self.assertFalse(self.config.exists())

    def test_cli_reports_failure_to_stderr(self):
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            status = main(["--user", "alice", "--host", "192.0.2.1"])
        self.assertEqual(status, 1)
        self.assertIn("loopback IP", output.getvalue())


if __name__ == "__main__":
    unittest.main()
