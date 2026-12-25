"""Fixed-upstream TCP gateway. Only the gateway has an external network.

The audited application cannot select a destination: the deployment authorizes
one host/port and IP range per gateway. TLS is passed through unchanged.
"""

import argparse
import asyncio
import ipaddress
import json
import socket
from pathlib import Path


async def allowed_address(host, port, networks):
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = sorted({entry[4][0] for entry in infos})
    if not addresses:
        raise ValueError("empty upstream resolution")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if (
            ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
            or not any(ip.version == net.version and ip in net for net in networks)
        ):
            raise ValueError("forbidden upstream resolution")
        if ip.version == 6 and ip.ipv4_mapped and ip.ipv4_mapped.is_link_local:
            raise ValueError("forbidden mapped address")
    return addresses[0]


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    networks = [ipaddress.ip_network(x) for x in config["networks"]]
    address = await allowed_address(config["host"], config["port"], networks)
    if args.check:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(address, config["port"]), 5)
        writer.close()
        await writer.wait_closed()
        return
    semaphore = asyncio.Semaphore(32)

    async def handle(reader, writer):
        upstream = None
        try:
            async with semaphore:
                remote_reader, upstream = await asyncio.wait_for(
                    asyncio.open_connection(address, config["port"]), 5
                )

                async def pump(source, target):
                    while chunk := await asyncio.wait_for(source.read(65536), 30):
                        target.write(chunk)
                        await target.drain()
                    if target.can_write_eof():
                        target.write_eof()

                await asyncio.wait_for(
                    asyncio.gather(pump(reader, upstream), pump(remote_reader, writer)), 120
                )
        except (OSError, TimeoutError):
            pass
        finally:
            writer.close()
            if upstream:
                upstream.close()

    server = await asyncio.start_server(handle, "0.0.0.0", config["port"])
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
