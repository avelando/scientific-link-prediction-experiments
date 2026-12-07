"""Bounded, TLS-verified retrieval of explicitly permitted document locations."""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlunsplit

import httpx

from slpe.pdf.document_policy import safe_url


class DocumentFailure(Exception):
    def __init__(
        self,
        code,
        *,
        temporary=False,
        http_status=None,
        retry_after=None,
        defer_source=False,
        bytes_received=0,
        final_url=None,
    ):
        super().__init__(code)
        self.code = code
        self.temporary = temporary
        self.http_status = http_status
        self.retry_after = retry_after
        self.defer_source = defer_source
        self.bytes_received = bytes_received
        self.final_url = final_url


class StorageStop(RuntimeError):
    pass


@dataclass(frozen=True)
class Transfer:
    final_url: str
    http_status: int
    bytes_received: int
    content_type: str


def public_endpoint(host, resolve=socket.getaddrinfo):
    try:
        endpoints = resolve(host, 443, type=socket.SOCK_STREAM)
        addresses = {ipaddress.ip_address(item[4][0]) for item in endpoints}
    except (ValueError, OSError):
        raise DocumentFailure("dns_resolution_failed", temporary=True) from None
    if not addresses or any(
        not ip.is_global or ip.is_multicast or ip.is_reserved for ip in addresses
    ):
        raise DocumentFailure("non_public_dns_address")
    return min(addresses, key=lambda ip: (ip.version, int(ip)))


def retry_delay(value, now=None):
    if not value:
        return None
    if re.fullmatch(r"[0-9]{1,9}", value):
        return int(value)
    try:
        parsed = parsedate_to_datetime(value)
        return max(
            0.0,
            parsed.timestamp() - (datetime.now(timezone.utc).timestamp() if now is None else now),
        )
    except (ValueError, TypeError, OverflowError):
        return None


def make_client(user_agent):
    return httpx.Client(
        follow_redirects=False,
        trust_env=False,
        verify=True,
        timeout=30.0,
        headers={"User-Agent": user_agent},
        limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
    )


def retrieve(
    client,
    policy,
    location,
    target,
    *,
    max_bytes,
    before_request,
    check_space,
    resolve=socket.getaddrinfo,
):
    raw_url = location["url"]
    source = location["source"]
    mechanism = location["mechanism"]
    from slpe.pdf.document_adapters import XML, frontiers_doi

    xml = mechanism in XML
    metadata = mechanism == "pmc_cloud_metadata"
    expected_types = (
        {"application/xml", "text/xml", "application/octet-stream", ""}
        if xml
        else {"application/json", "application/octet-stream", ""}
        if metadata
        else {"application/pdf", "application/octet-stream", ""}
    )
    total = 0
    status = None
    for _hop in range(5):
        if not policy.route(raw_url, source, mechanism):
            raise DocumentFailure("destination_not_authorized", bytes_received=total)
        parsed = safe_url(raw_url)
        if parsed is None:
            raise DocumentFailure("destination_not_authorized", bytes_received=total)
        address = public_endpoint(parsed.hostname, resolve)
        authority = f"[{address}]" if address.version == 6 else str(address)
        endpoint = urlunsplit(("https", authority, parsed.path, parsed.query, ""))
        headers = {
            "Host": parsed.hostname,
            "Accept": "application/xml"
            if xml
            else "application/json"
            if metadata
            else "application/pdf",
            "Accept-Encoding": "gzip, deflate" if xml else "identity",
        }
        before_request(source)
        check_space(0)
        client.cookies.clear()
        try:
            with client.stream(
                "GET", endpoint, headers=headers, extensions={"sni_hostname": parsed.hostname}
            ) as response:
                status = response.status_code
                retry = retry_delay(response.headers.get("retry-after"))
                if status in {301, 302, 303, 307, 308}:
                    if mechanism.startswith(("arxiv_", "pmc_cloud_")):
                        raise DocumentFailure(
                            "versioned_route_redirect_refused",
                            http_status=status,
                            final_url=raw_url,
                        )
                    redirection = response.headers.get("location")
                    redirected = urljoin(raw_url, redirection) if redirection else None
                    if not redirected or not policy.route(redirected, source, mechanism):
                        raise DocumentFailure(
                            "redirect_destination_not_authorized",
                            http_status=status,
                            final_url=raw_url,
                        )
                    if mechanism == "frontiers_pdf" and frontiers_doi(parsed.path) != frontiers_doi(
                        safe_url(redirected).path
                    ):
                        raise DocumentFailure(
                            "redirect_changes_repository_identifier",
                            http_status=status,
                            final_url=raw_url,
                        )
                    if xml and safe_url(redirected).query != parsed.query:
                        raise DocumentFailure(
                            "redirect_changes_repository_identifier",
                            http_status=status,
                            final_url=raw_url,
                        )
                    raw_url = redirected
                    continue
                if status != 200:
                    temporary = status in {408, 425, 429, 500, 502, 503, 504}
                    code = "http_" + str(status)
                    raise DocumentFailure(
                        code,
                        temporary=temporary,
                        http_status=status,
                        retry_after=retry,
                        defer_source=status in {401, 403, 429, 503},
                        final_url=raw_url,
                    )
                mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                if mime not in expected_types:
                    raise DocumentFailure(
                        "unexpected_content_type", http_status=status, final_url=raw_url
                    )
                raw_length = response.headers.get("content-length", "")
                declared = int(raw_length) if re.fullmatch(r"[0-9]{1,18}", raw_length) else None
                if declared is not None and declared > max_bytes:
                    raise DocumentFailure(
                        "response_too_large", http_status=status, final_url=raw_url
                    )
                if (
                    not xml
                    and response.headers.get("content-encoding", "identity").lower() != "identity"
                ):
                    raise DocumentFailure(
                        "unexpected_pdf_encoding", http_status=status, final_url=raw_url
                    )
                with target.open("xb") as out:
                    for data in response.iter_bytes(chunk_size=65536):
                        total += len(data)
                        if total > max_bytes:
                            raise DocumentFailure(
                                "response_too_large",
                                http_status=status,
                                bytes_received=total,
                                final_url=raw_url,
                            )
                        check_space(total)
                        out.write(data)
                if declared is not None and not xml and declared != total:
                    raise DocumentFailure(
                        "incomplete_response",
                        temporary=True,
                        http_status=status,
                        bytes_received=total,
                        final_url=raw_url,
                    )
                return Transfer(raw_url, status, total, mime)
        except httpx.HTTPError:
            raise DocumentFailure(
                "http_transport_failed",
                temporary=True,
                http_status=status,
                bytes_received=total,
                final_url=raw_url,
            ) from None
        finally:
            client.cookies.clear()
    raise DocumentFailure("too_many_redirects", http_status=status, final_url=raw_url)
