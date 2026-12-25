"""Supported loopback-only service entry point."""

import argparse
import ipaddress
import os


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=os.getenv("LOCAL_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("LOCAL_PORT", "8000")))
    args = parser.parse_args(argv)
    try:
        if args.host != "localhost" and not ipaddress.ip_address(args.host).is_loopback:
            parser.error("local service must bind a loopback address")
    except ValueError:
        parser.error("local service must bind a loopback address")
    if not 1 <= args.port <= 65535:
        parser.error("invalid local port")
    os.environ["LOCAL_HOST"] = args.host
    os.environ["LOCAL_PORT"] = str(args.port)
    os.environ["LOCAL_ALLOWED_ORIGINS"] = (
        '["http://127.0.0.1:'
        + str(args.port)
        + '","http://localhost:'
        + str(args.port)
        + '","http://[::1]:'
        + str(args.port)
        + '"]'
    )
    import uvicorn

    uvicorn.run("app.main:app", host=args.host, port=args.port, proxy_headers=False)


if __name__ == "__main__":
    main()
