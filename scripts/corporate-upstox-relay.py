#!/usr/bin/env python3
"""Ephemeral read-only Upstox HTTPS relay for corporate Windows/WSL2 SSPI proxies.

Forwards ONLY read-only GET requests to https://api.upstox.com and https://assets.upstox.com
via Windows native curl.exe (--proxy-negotiate -U :) using --config - on stdin so Bearer
tokens never appear in process arguments. Hard-blocks POST/PUT/DELETE, login, and order paths.
"""

from __future__ import annotations

import argparse
import os
import re
import socketserver
import ssl
import subprocess
import sys

ALLOWED_HOSTS = {"api.upstox.com", "assets.upstox.com"}
BLOCKED_PREFIXES = (
    "/v2/order",
    "/v3/order",
    "/v2/login",
    "/v3/login",
    "/v2/logout",
    "/v2/user/kill-switch",
)
ALLOWED_PREFIXES = (
    "/v2/",
    "/v3/",
    "/market-quote/instruments/exchange/",
)
META_RE = re.compile(r"__CURL_META__:(\d{3})\|([^\r\n]*)")


def _read_http_head(sock) -> bytes:
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > 32768:
            raise ValueError("HTTP header block too large")
    return bytes(buf)


def _parse_request(raw: bytes) -> tuple[str, str, dict[str, str]]:
    head, _, _ = raw.partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1").split("\r\n")
    if not lines or not lines[0]:
        raise ValueError("Empty HTTP request")
    parts = lines[0].split(" ")
    if len(parts) != 3:
        raise ValueError("Malformed HTTP request line")
    method, target, _ = parts
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return method, target, headers


class _ThreadedServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class _ThreadedUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def _dispatch_tls_request(tls_sock, *, default_host: str | None, corporate_proxy: str, win_curl: str) -> None:
    tls_sock.settimeout(30)
    inner_raw = _read_http_head(tls_sock)
    if not inner_raw:
        return
    req_method, req_path, req_headers = _parse_request(inner_raw)
    host = default_host or req_headers.get("host", "").split(":", 1)[0].strip().lower()
    if (
        host not in ALLOWED_HOSTS
        or req_method != "GET"
        or not req_path.startswith(ALLOWED_PREFIXES)
        or req_path.startswith(BLOCKED_PREFIXES)
        or ".." in req_path
        or any(ch in req_path for ch in ('"', "\r", "\n", "\x00", " "))
    ):
        tls_sock.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
        return

    cfg = [
        "silent",
        "show-error",
        "globoff",
        "ssl-revoke-best-effort",
        "max-time = 25",
        f'url = "https://{host}{req_path}"',
        'write-out = "%{stderr}\\n__CURL_META__:%{http_code}|%{content_type}\\n"',
    ]
    if corporate_proxy:
        cfg.extend([
            f'proxy = "{corporate_proxy}"',
            "proxy-negotiate",
            'proxy-user = ":"',
        ])
    else:
        cfg.append('noproxy = "*"')
    for key, canonical in (
        ("accept", "Accept"),
        ("authorization", "Authorization"),
        ("api-version", "Api-Version"),
    ):
        val = req_headers.get(key)
        if val:
            if any(ch in val for ch in ('"', "\r", "\n", "\x00")):
                tls_sock.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
                return
            cfg.append(f'header = "{canonical}: {val}"')

    proc = subprocess.run(
        [win_curl, "-q", "--config", "-"],
        input=("\n".join(cfg) + "\n").encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
    )
    err_text = proc.stderr.decode("utf-8", errors="replace")
    match = META_RE.search(err_text)
    status_code = int(match.group(1)) if match else 0
    content_type = (match.group(2).strip() if match else "") or "application/json"
    if status_code < 100:
        clean_err = META_RE.sub("", err_text).strip().splitlines()
        hint = f": {clean_err[-1][:120]}" if clean_err else ""
        sys.stderr.write(f"relay upstream transport failure (curl exit {proc.returncode}{hint})\n")
        tls_sock.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        return
    body = proc.stdout
    resp_head = (
        f"HTTP/1.1 {status_code} OK\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("iso-8859-1")
    tls_sock.sendall(resp_head + body)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uds", default="")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18128)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--corporate-proxy", default="")
    parser.add_argument("--win-curl", required=True)
    args = parser.parse_args()

    ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ssl_ctx.load_cert_chain(certfile=args.cert, keyfile=args.key)

    if args.uds:
        if os.path.exists(args.uds):
            os.unlink(args.uds)

        class UnixRelayHandler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                try:
                    with ssl_ctx.wrap_socket(self.request, server_side=True) as tls_sock:
                        _dispatch_tls_request(
                            tls_sock,
                            default_host=None,
                            corporate_proxy=args.corporate_proxy,
                            win_curl=args.win_curl,
                        )
                except Exception as exc:  # noqa: BLE001
                    sys.stderr.write(f"relay uds connection error ({type(exc).__name__})\n")

        with _ThreadedUnixServer(args.uds, UnixRelayHandler) as server:
            os.chmod(args.uds, 0o666)
            server.serve_forever()
        return 0

    class RelayHandler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            self.request.settimeout(30)
            try:
                connect_raw = _read_http_head(self.request)
                if not connect_raw:
                    return
                method, authority, _ = _parse_request(connect_raw)
                host, sep, port = authority.partition(":")
                if method != "CONNECT" or sep != ":" or port != "443" or host not in ALLOWED_HOSTS:
                    self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                    return
                self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                with ssl_ctx.wrap_socket(self.request, server_side=True) as tls_sock:
                    _dispatch_tls_request(
                        tls_sock,
                        default_host=host,
                        corporate_proxy=args.corporate_proxy,
                        win_curl=args.win_curl,
                    )
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write(f"relay connection error ({type(exc).__name__})\n")

    with _ThreadedServer((args.bind, args.port), RelayHandler) as server:
        server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
