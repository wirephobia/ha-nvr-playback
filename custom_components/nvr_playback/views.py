"""HTTP API used by the NVR Playback card. All views need a logged-in user;
the card reaches the clip view through a signed path (auth/sign_path)."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.util import dt as dt_util

from .clips import ALLOWED_SECONDS, NoRecording, parse_naive
from .const import DOMAIN
from .nvr import NvrError

_LOGGER = logging.getLogger(__name__)

CHUNK_SECONDS = {1: 60, 2: 180}
STAMP_RE = re.compile(r"^\d{8}T\d{6}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _runtime(hass: HomeAssistant):
    """The first (only) NVR: (client, clips, cameras)."""
    entries = hass.data.get(DOMAIN, {}).get("entries", {})
    if not entries:
        raise web.HTTPServiceUnavailable(text="No NVR is set up")
    return next(iter(entries.values()))


def _int(value: str, lo: int, hi: int) -> int:
    try:
        num = int(value)
    except ValueError as err:
        raise web.HTTPBadRequest(text="bad number") from err
    if not lo <= num <= hi:
        raise web.HTTPBadRequest(text="number out of range")
    return num


class InfoView(HomeAssistantView):
    url = "/api/nvr_playback/info"
    name = "api:nvr_playback:info"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass = request.app["hass"]
        rt = _runtime(hass)
        try:
            internal = get_url(hass, allow_external=False, allow_cloud=False)
        except NoURLAvailableError:
            internal = None
        return self.json(
            {
                "cameras": rt.cameras,
                "internal_url": internal,
                "chunk_seconds": CHUNK_SECONDS,
                "time_zone": hass.config.time_zone,
            }
        )


class TimelineView(HomeAssistantView):
    url = "/api/nvr_playback/timeline/{channel}/{stream}/{date}"
    name = "api:nvr_playback:timeline"
    requires_auth = True

    async def get(self, request: web.Request, channel: str, stream: str, date: str) -> web.Response:
        hass = request.app["hass"]
        rt = _runtime(hass)
        ch = _int(channel, 1, 64)
        st = _int(stream, 1, 2)
        if not DATE_RE.match(date):
            raise web.HTTPBadRequest(text="bad date")
        day = datetime.strptime(date, "%Y-%m-%d")
        try:
            items = await rt.client.search(ch, st, day, day + timedelta(hours=23, minutes=59, seconds=59))
        except NvrError as err:
            _LOGGER.warning("timeline search failed: %s", err)
            return self.json_message(str(err), 502)
        spans = []
        for item in items:
            a, b = parse_naive(item["start"]), parse_naive(item["end"])
            if a and b and b > a:
                spans.append([a, b, item.get("type")])
        spans.sort(key=lambda s: s[0])
        merged: list[list] = []
        for a, b, kind in spans:
            if merged and (a - merged[-1][1]).total_seconds() <= 2:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b, kind])
        # The recording being written now is not listed until it closes:
        # show it as running from the last closed one (or midnight) to now.
        now = dt_util.now().replace(tzinfo=None)
        if day.date() == now.date():
            tail_from = merged[-1][1] if merged else None
            if tail_from is not None and tail_from < now:
                if (now - tail_from).total_seconds() <= 2:
                    merged[-1][1] = now
                else:
                    merged.append([tail_from, now, "recording"])
        fmt = "%Y-%m-%dT%H:%M:%S"
        return self.json(
            {"segments": [{"start": a.strftime(fmt), "end": b.strftime(fmt), "type": k} for a, b, k in merged]}
        )


class PrepareView(HomeAssistantView):
    url = "/api/nvr_playback/prepare/{channel}/{stream}/{start}/{seconds}"
    name = "api:nvr_playback:prepare"
    requires_auth = True

    async def get(self, request: web.Request, channel: str, stream: str, start: str, seconds: str) -> web.Response:
        hass = request.app["hass"]
        rt = _runtime(hass)
        ch = _int(channel, 1, 64)
        st = _int(stream, 1, 2)
        secs = _int(seconds, 1, 3600)
        if secs not in ALLOWED_SECONDS or not STAMP_RE.match(start):
            raise web.HTTPBadRequest(text="bad chunk")
        when = datetime.strptime(start, "%Y%m%dT%H%M%S")
        try:
            meta = await rt.clips.prepare(ch, st, when, secs)
        except NoRecording:
            return self.json_message("no_recording", 404)
        except NvrError as err:
            _LOGGER.warning("clip %s ch%s s%s failed: %s", start, ch, st, err)
            return self.json_message(str(err), 502)
        return self.json({**meta, "path": f"/api/nvr_playback/clip/{meta['file']}"})


class ClipView(HomeAssistantView):
    url = "/api/nvr_playback/clip/{name}"
    name = "api:nvr_playback:clip"
    requires_auth = True

    async def get(self, request: web.Request, name: str) -> web.StreamResponse:
        hass = request.app["hass"]
        rt = _runtime(hass)
        path = rt.clips.clip_path(name)
        if path is None:
            raise web.HTTPNotFound()
        exists = await hass.async_add_executor_job(_isfile, path)
        if not exists:
            raise web.HTTPNotFound()
        # FileResponse answers Range requests, which is what lets phones scrub.
        return web.FileResponse(path, headers={"Cache-Control": "private, max-age=3600"})


def _isfile(path: str) -> bool:
    import os

    return os.path.isfile(path)


ALL_VIEWS = (InfoView, TimelineView, PrepareView, ClipView)
