#!/usr/bin/env python3
"""Short-lived unprivileged loopback relay (127.0.0.1:20128 -> test CID:20128) for Gateway Check 5.1."""

from __future__ import annotations

import asyncio
import ipaddress
import signal
import sys

PORT = 20128


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
    except OSError:
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except OSError:
            pass


async def _serve(target_ip: str) -> int:
    addr = ipaddress.ip_address(target_ip)
    if not isinstance(addr, ipaddress.IPv4Address) or not addr.is_private or addr.is_loopback:
        raise ValueError("Target must be a non-loopback private IPv4 bridge address.")

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    async def handle(client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter) -> None:
        try:
            up_r, up_w = await asyncio.wait_for(asyncio.open_connection(str(addr), PORT), timeout=5.0)
        except (OSError, TimeoutError):
            client_w.close()
            return
        await asyncio.gather(_pipe(client_r, up_w), _pipe(up_r, client_w))

    server = await asyncio.start_server(handle, host="127.0.0.1", port=PORT, reuse_address=True)
    async with server:
        await stop_event.wait()
    return 0


def main() -> int:
    if len(sys.argv) != 2:
        sys.stderr.write("Usage: gateway-check-relay.py <container-bridge-ipv4>\n")
        return 2
    try:
        return asyncio.run(_serve(sys.argv[1].strip()))
    except Exception as exc:
        sys.stderr.write(f"Relay error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
