"""Elevated helper entry point for adding Qanun Windows Firewall rules."""

from __future__ import annotations

import argparse
import sys

import firewall


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="Qanun firewall helper")
    parser.add_argument("--firewall-helper", action="store_true",
                        help=argparse.SUPPRESS)
    parser.add_argument("--tcp-port", type=int, default=firewall.DEFAULT_TCP_PORT)
    parser.add_argument("--udp-port", type=int, default=firewall.DEFAULT_UDP_PORT)
    parser.add_argument("--profiles", default=firewall.DEFAULT_PROFILES)
    parser.add_argument("--program", default=None)
    return parser.parse_args(argv)


def main(argv=None):
    """Add the requested rules and return a process exit code for UAC caller."""
    args = parse_args(argv)
    result = firewall.add_firewall_rules(
        tcp_port=args.tcp_port,
        udp_port=args.udp_port,
        profiles=args.profiles,
        program=args.program,
    )
    # The helper runs in an elevated child process; any failure is reported
    # through the exit code so the parent can fall back to local-only mode.
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
