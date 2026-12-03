"""Bounded public-HTTP client. No login, cookies, or access-control bypass."""
import http.client
import ipaddress
import json
import socket
import ssl
import time
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

USER_AGENT = "LcuActivityEvidenceAgent/0.1"


class ToolError(Exception):
    """A short non-sensitive error code suitable for a saved tool log."""


def request_target(url: str) -> str:
    parts = urlsplit(url)
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="=&/?@:!$'()*+,;%-._~[]")
    return path + ("?" + query if query else "")


def public_target(url: str) -> tuple[str, str, int, str]:
    if any(ord(c) < 32 for c in url) or len(url) > 6000:
        raise ToolError("invalid_url")
    try:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise ToolError("invalid_url") from exc
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise ToolError("public_http_url_required")
    if port not in {80, 443}:
        raise ToolError("port_not_allowed")
    host = parts.hostname.encode("idna").decode("ascii")
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ToolError("dns_failed") from exc
    # Some resolvers return a mix of usable public records and special-use
    # addresses (for example, a synthetic AAAA record). Never connect to a
    # non-public result, but do not discard a valid public result because a
    # different address in the same DNS answer is unusable. The selected IP is
    # pinned below, so the HTTP/TLS connection cannot re-resolve to a private
    # address between validation and connect.
    ips = list(dict.fromkeys(
        a[4][0] for a in addresses
        if ipaddress.ip_address(a[4][0]).is_global
    ))
    if not ips:
        raise ToolError("non_public_address_blocked")
    # IPv4优先；首次TCP连接失败时，连接类会尝试其他公网地址。
    ips.sort(key=lambda value: ipaddress.ip_address(value).version)
    return parts.scheme, host, port, ips[0]


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self.ip = ip

    def _connect_socket(self):
        # Only retry TCP establishment: no HTTP request has been sent yet.
        try:
            return socket.create_connection((self.ip, self.port), self.timeout)
        except OSError as first_error:
            try:
                records = socket.getaddrinfo(
                    self.host, self.port, type=socket.SOCK_STREAM
                )
            except OSError:
                raise first_error

            alternatives = list(dict.fromkeys(
                row[4][0] for row in records
                if ipaddress.ip_address(row[4][0]).is_global
                and row[4][0] != self.ip
            ))
            alternatives.sort(key=lambda value: ipaddress.ip_address(value).version)
            last_error = first_error
            for address in alternatives[:3]:
                try:
                    return socket.create_connection(
                        (address, self.port), self.timeout
                    )
                except OSError as exc:
                    last_error = exc
            raise last_error

    def connect(self):
        self.sock = self._connect_socket()


class _PinnedHTTPS(_PinnedHTTP):
    def connect(self):
        sock = self._connect_socket()
        try:
            self.sock = ssl.create_default_context().wrap_socket(
                sock, server_hostname=self.host
            )
        except Exception:
            sock.close()
            raise


@dataclass
class Response:
    url: str
    headers: dict
    body: bytes

    def text(self) -> str:
        import re
        content_type = self.headers.get("content-type", "")
        match = re.search(r"charset\s*=\s*[\"']?([\w-]+)", content_type, re.I)
        enc = match.group(1) if match else "utf-8"
        if not match:
            # Honor common HTML charset declarations when HTTP omits charset.
            meta = re.search(br"charset\s*=\s*[\"']?([a-zA-Z0-9_-]+)", self.body[:4096])
            if meta:
                enc = meta.group(1).decode("ascii")
        try:
            return self.body.decode(enc, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


class HttpClient:
    def __init__(self, timeout: int, interval: float, max_requests: int = 100):
        self.timeout, self.interval = timeout, interval
        self.max_requests, self.request_count = max_requests, 0
        self.last_request = 0.0

    def get(self, url: str, *, max_bytes=2_000_000, headers=None, before_request=None) -> Response:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if (
            parts.scheme == "http"
            and (host == "lcu.edu.cn" or host.endswith(".lcu.edu.cn"))
            and parts.username is None
            and parts.password is None
            and parts.port in {None, 80}
        ):
            # 官方目录和报道中的旧HTTP链接，统一使用同域HTTPS入口。
            url = parts._replace(scheme="https", netloc=host).geturl()
        return self.request(
            url, max_bytes=max_bytes, headers=headers,
            before_request=before_request,
        )

    def post_json(self, url: str, payload: dict, *, headers=None) -> Response:
        return self.request(url, method="POST", data=json.dumps(payload).encode("utf-8"),
                            headers={"Content-Type": "application/json", **(headers or {})})

    def request(self, url: str, *, method="GET", data=None, headers=None, max_bytes=2_000_000, before_request=None) -> Response:
        for redirect in range(4):
            t_dns = time.monotonic()
            print(f"[diag] DNS解析开始: {url}", flush=True)
            scheme, host, port, ip = public_target(url)
            print(
                f"[diag] DNS解析完成: host={host} ip={ip} "
                f"用时={time.monotonic() - t_dns:.2f}s",
                flush=True,
            )
            if before_request:
                before_request(url)
            if self.request_count >= self.max_requests:
                raise ToolError("http_budget_exhausted")
            delay = self.interval - (time.monotonic() - self.last_request)
            if delay > 0:
                time.sleep(delay)
            self.last_request = time.monotonic()
            self.request_count += 1
            cls = _PinnedHTTPS if scheme == "https" else _PinnedHTTP
            conn = cls(host, port, ip, self.timeout)
            parts = urlsplit(url)
            path = request_target(url)
            t_conn = time.monotonic()
            print(f"[diag] 连接并发送请求: {scheme}://{host}:{port}{path}", flush=True)
            try:
                conn.request(method, path, body=data, headers={
                    "User-Agent": USER_AGENT, "Accept-Encoding": "identity", **(headers or {})})
                response = conn.getresponse()
                print(
                    f"[diag] 收到响应: status={response.status} "
                    f"用时={time.monotonic() - t_conn:.2f}s",
                    flush=True,
                )
                response_headers = {k.lower(): v for k, v in response.getheaders()}
                if response.status in {301, 302, 303, 307, 308}:
                    if method != "GET":
                        raise ToolError("api_redirect_not_allowed")
                    location = response_headers.get("location")
                    if not location:
                        raise ToolError("redirect_without_location")
                    # Revalidate every redirect. Never forward secrets to another origin.
                    url = urljoin(url, location)
                    headers = None
                    continue
                if response.status < 200 or response.status >= 300:
                    raise ToolError(f"http_{response.status}")
                content = response.read(max_bytes + 1)
                if len(content) > max_bytes:
                    raise ToolError("response_too_large")
                return Response(url, response_headers, content)
            except ToolError:
                raise
            except (OSError, http.client.HTTPException) as exc:
                print(
                    f"[diag] 连接/请求异常: {type(exc).__name__}: {exc} "
                    f"用时={time.monotonic() - t_conn:.2f}s",
                    flush=True,
                )
                raise ToolError("http_connection_failed") from exc
            except UnicodeError as exc:
                raise ToolError("http_request_encoding_failed") from exc
            finally:
                conn.close()
        raise ToolError("too_many_redirects")
