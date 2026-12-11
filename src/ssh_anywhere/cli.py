from __future__ import annotations

import argparse
import getpass
import sys

from .tunnel import TunnelError, _validate_username, open_tunnel


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ssh-anywhere",
        description="Expose a local SSH server via a public, temporary Cloudflare Quick Tunnel.",
    )
    parser.add_argument("--user", help="SSH login name (default: current OS username)")
    parser.add_argument("--port", type=int, default=22, help="local SSH port (default: 22)")
    parser.add_argument("--host", default="127.0.0.1", help="loopback IP (default: 127.0.0.1)")
    parser.add_argument("--cloudflared", default="cloudflared", help="cloudflared binary or path")
    parser.add_argument("--timeout", type=float, default=60, help="tunnel startup seconds (default: 60)")
    parser.add_argument("--sshd-config", help="launch an OpenSSH server with this existing config")
    parser.add_argument("--sshd", default="sshd", help="sshd binary or path for --sshd-config")
    parser.add_argument("-v", "--verbose", action="store_true", help="show cloudflared logs on stderr")
    args = parser.parse_args(argv)
    try:
        username = args.user if args.user is not None else getpass.getuser()
        _validate_username(username)
        with open_tunnel(
            host=args.host,
            port=args.port,
            cloudflared=args.cloudflared,
            timeout=args.timeout,
            sshd_config=args.sshd_config,
            sshd=args.sshd,
            verbose=args.verbose,
        ) as tunnel:
            print("Copy this command to a client with ssh and cloudflared:\n", file=sys.stderr)
            print(tunnel.ssh_command(username), flush=True)
            print(
                "\nAnyone with the hostname can reach SSH authentication. "
                "Keep this session running; press Ctrl+C (or interrupt the cell) to stop. "
                "If it does not connect immediately, wait a few seconds and retry.",
                file=sys.stderr,
                flush=True,
            )
            tunnel.wait()
    except KeyboardInterrupt:
        return 130
    except (TunnelError, ValueError, OSError) as exc:
        print(f"ssh-anywhere: {exc}", file=sys.stderr)
        return 1
    return 0
