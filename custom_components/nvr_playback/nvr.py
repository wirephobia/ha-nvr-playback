"""Minimal Hikvision ISAPI client: device info, recording search and clip download."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from xml.sax.saxutils import escape

import httpx
from defusedxml import ElementTree as ET


class NvrError(Exception):
    """Error talking to the NVR."""


class NvrAuthError(NvrError):
    """The NVR refused the login."""


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1]


def _find_text(elem, name: str) -> str | None:
    for child in elem.iter():
        if _strip_ns(child.tag) == name:
            return (child.text or "").strip()
    return None


def _parse(xml_bytes: bytes):
    try:
        return ET.fromstring(xml_bytes)
    except Exception as err:  # noqa: BLE001 - report any parse failure
        raise NvrError(f"Could not parse NVR reply: {err}") from err


def isapi_time(when: datetime) -> str:
    """Format for ISAPI search: 2026-12-15T20:00:00Z (Hikvision treats it as NVR time)."""
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def rtsp_time(when: datetime) -> str:
    """Format for playback URIs: 20261215T200000Z."""
    return when.strftime("%Y%m%dT%H%M%SZ")


@dataclass
class DownloadResult:
    """Outcome of one clip download."""

    method: str
    status: int
    content_type: str | None
    ttfb_s: float | None
    seconds: float
    bytes: int
    first_bytes_hex: str
    truncated: bool
    attempts: list[dict[str, Any]] = field(default_factory=list)


class NvrClient:
    """Talks to one NVR over ISAPI with digest auth."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        host: str,
        port: int,
        use_ssl: bool,
        username: str,
        password: str,
    ) -> None:
        self._client = client
        self.host = host
        scheme = "https" if use_ssl else "http"
        self._base = f"{scheme}://{host}:{port}"
        self._auth = httpx.DigestAuth(username, password)

    async def _request(self, method: str, path: str, body: str | None = None, timeout: float = 20) -> httpx.Response:
        try:
            resp = await self._client.request(
                method,
                self._base + path,
                content=body.encode() if body else None,
                headers={"Content-Type": "application/xml"} if body else None,
                auth=self._auth,
                timeout=timeout,
            )
        except httpx.HTTPError as err:
            raise NvrError(f"{method} {path} failed: {err!r}") from err
        if resp.status_code == 401:
            raise NvrAuthError("The NVR rejected the username or password")
        return resp

    async def device_info(self) -> dict[str, str | None]:
        resp = await self._request("GET", "/ISAPI/System/deviceInfo")
        if resp.status_code != 200:
            raise NvrError(f"deviceInfo returned HTTP {resp.status_code}")
        root = _parse(resp.content)
        return {
            name: _find_text(root, name)
            for name in ("deviceName", "model", "serialNumber", "firmwareVersion")
        }

    async def channels(self) -> list[dict[str, str | int]]:
        """IP camera channels: id and name."""
        resp = await self._request("GET", "/ISAPI/ContentMgmt/InputProxy/channels")
        if resp.status_code != 200:
            raise NvrError(f"channels returned HTTP {resp.status_code}")
        root = _parse(resp.content)
        out = []
        for elem in root.iter():
            if _strip_ns(elem.tag) != "InputProxyChannel":
                continue
            cid = _find_text(elem, "id")
            if cid and cid.isdigit():
                out.append({"channel": int(cid), "name": _find_text(elem, "name") or f"Camera {cid}"})
        return out

    async def search(self, channel: int, stream: int, start: datetime, end: datetime, max_results: int = 200, max_pages: int = 10) -> list[dict[str, str | None]]:
        """List recording segments for a track in a time window (all pages)."""
        track = f"{channel}0{stream}"
        search_id = uuid.uuid4()
        items: list[dict[str, str | None]] = []
        for _ in range(max_pages):
            body = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<CMSearchDescription>"
                f"<searchID>{search_id}</searchID>"
                f"<trackList><trackID>{track}</trackID></trackList>"
                "<timeSpanList><timeSpan>"
                f"<startTime>{isapi_time(start)}</startTime>"
                f"<endTime>{isapi_time(end)}</endTime>"
                "</timeSpan></timeSpanList>"
                f"<maxResults>{max_results}</maxResults>"
                f"<searchResultPostion>{len(items)}</searchResultPostion>"
                "<metadataList><metadataDescriptor>//recordType.meta.std-cgi.com</metadataDescriptor></metadataList>"
                "</CMSearchDescription>"
            )
            resp = await self._request("POST", "/ISAPI/ContentMgmt/search", body)
            if resp.status_code != 200:
                raise NvrError(f"search returned HTTP {resp.status_code}: {resp.text[:300]}")
            root = _parse(resp.content)
            page = []
            for elem in root.iter():
                if _strip_ns(elem.tag) != "searchMatchItem":
                    continue
                kind = _find_text(elem, "metadataDescriptor") or ""
                page.append(
                    {
                        "start": _find_text(elem, "startTime"),
                        "end": _find_text(elem, "endTime"),
                        "playback_uri": _find_text(elem, "playbackURI"),
                        "type": kind.rsplit("/", 1)[-1] or None,
                    }
                )
            items.extend(page)
            status = (_find_text(root, "responseStatusStrg") or "").upper()
            if status != "MORE" or not page:
                break
        return items

    async def download(self, channel: int, stream: int, start: datetime, end: datetime, dest_path: str, max_bytes: int, timeout: float) -> DownloadResult:
        """Download a time range to dest_path, trying the request forms firmwares accept."""
        track = f"{channel}0{stream}"
        uri = (
            f"rtsp://{self.host}/Streaming/tracks/{track}/"
            f"?starttime={rtsp_time(start)}&endtime={rtsp_time(end)}"
        )
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<downloadRequest version="1.0" xmlns="http://www.isapi.org/ver20/XMLSchema">'
            f"<playbackURI>{escape(uri)}</playbackURI>"
            "</downloadRequest>"
        )
        attempts: list[dict[str, Any]] = []
        for method in ("GET", "POST"):
            result = await self._download_once(method, body, dest_path, max_bytes, timeout)
            attempts.append({"method": method, "status": result.status, "bytes": result.bytes})
            if result.status == 200 and result.bytes > 0:
                result.attempts = attempts
                return result
        result.attempts = attempts
        return result

    def _download_body(self, channel: int, stream: int, start: datetime, end: datetime) -> str:
        uri = (
            f"rtsp://{self.host}/Streaming/tracks/{channel}0{stream}/"
            f"?starttime={rtsp_time(start)}&endtime={rtsp_time(end)}"
        )
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<downloadRequest version="1.0" xmlns="http://www.isapi.org/ver20/XMLSchema">'
            f"<playbackURI>{escape(uri)}</playbackURI>"
            "</downloadRequest>"
        )

    async def peek(self, channel: int, stream: int, start: datetime, end: datetime, max_bytes: int = 256 * 1024) -> bytes:
        """The first bytes of a download, enough to read its first timestamp."""
        body = self._download_body(channel, stream, start, end)
        data = b""
        try:
            async with self._client.stream(
                "GET",
                self._base + "/ISAPI/ContentMgmt/download",
                content=body.encode(),
                headers={"Content-Type": "application/xml"},
                auth=self._auth,
                timeout=httpx.Timeout(15, connect=10),
            ) as resp:
                if resp.status_code != 200:
                    return b""
                async for chunk in resp.aiter_bytes(64 * 1024):
                    data += chunk
                    # Enough once a whole video PES header has arrived.
                    idx = data.find(b"\x00\x00\x01\xe0")
                    if len(data) >= max_bytes or (idx >= 0 and len(data) >= idx + 32):
                        break
        except httpx.HTTPError as err:
            raise NvrError(f"peek failed: {err!r}") from err
        return data

    async def _download_once(self, method: str, body: str, dest_path: str, max_bytes: int, timeout: float) -> DownloadResult:
        started = time.monotonic()
        ttfb = None
        total = 0
        head = b""
        truncated = False
        try:
            async with self._client.stream(
                method,
                self._base + "/ISAPI/ContentMgmt/download",
                content=body.encode(),
                headers={"Content-Type": "application/xml"},
                auth=self._auth,
                timeout=httpx.Timeout(timeout, connect=10),
            ) as resp:
                if resp.status_code == 401:
                    raise NvrAuthError("The NVR rejected the username or password")
                ctype = resp.headers.get("content-type")
                if resp.status_code != 200:
                    text = (await resp.aread())[:300]
                    return DownloadResult(method, resp.status_code, ctype, None, time.monotonic() - started, 0, text.hex()[:64], False)
                # File I/O off the event loop: Home Assistant flags blocking calls.
                fh = await asyncio.to_thread(open, dest_path, "wb")
                try:
                    async for chunk in resp.aiter_bytes(256 * 1024):
                        if ttfb is None:
                            ttfb = time.monotonic() - started
                        if len(head) < 16:
                            head += chunk[: 16 - len(head)]
                        await asyncio.to_thread(fh.write, chunk)
                        total += len(chunk)
                        if total >= max_bytes:
                            truncated = True
                            break
                finally:
                    await asyncio.to_thread(fh.close)
                return DownloadResult(method, resp.status_code, ctype, ttfb, time.monotonic() - started, total, head.hex(), truncated)
        except httpx.HTTPError as err:
            raise NvrError(f"download ({method}) failed after {time.monotonic() - started:.1f}s and {total} bytes: {err!r}") from err
