"""``python -m avm.web``: run the admin app on 127.0.0.1 (no authentication in v1)."""

from __future__ import annotations

import argparse
import ipaddress
import sys

import uvicorn

from avm.web.app import create_app, default_allowed_hosts


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m avm.web", description="AVM admin web app")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--data-root", default=None, help="data root (default $AVM_DATA_ROOT, else avm_data in the project folder)")
    ap.add_argument("--allow-remote", action="store_true",
                    help="allow a non-loopback --host (the app has no authentication)")
    ap.add_argument("--allowed-host", action="append", default=[], metavar="HOST[:PORT]",
                    help="extra Host header value the app answers (repeatable; with --allow-remote, "
                         "e.g. the name users type for this machine)")
    args = ap.parse_args(argv)
    if not _is_loopback(args.host) and not args.allow_remote:
        print(f"refusing to bind to {args.host}: the app has no authentication. "
              "Use --allow-remote only behind an authenticating proxy.", file=sys.stderr)
        return 2
    allowed = default_allowed_hosts(args.host, args.port) + list(args.allowed_host)
    app = create_app(data_root=args.data_root, allowed_hosts=allowed)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
