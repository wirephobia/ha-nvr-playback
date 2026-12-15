"""NVR Playback: fast, phone-friendly playback of Hikvision NVR recordings.

Version 0.1 is a speed test only: it fetches one clip from the NVR, times it,
turns it into an ordinary MP4 and saves it to the Media folder.
"""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
import time
from datetime import datetime, timedelta

import voluptuous as vol

from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.httpx_client import get_async_client

from .const import (
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DOMAIN,
    DOWNLOAD_TIMEOUT,
    MAX_DOWNLOAD_BYTES,
    MAX_TEST_SECONDS,
    MEDIA_SUBDIR,
    SERVICE_SPEED_TEST,
)
from .nvr import NvrClient, NvrError

SPEED_TEST_SCHEMA = vol.Schema(
    {
        vol.Optional("channel", default=1): vol.All(vol.Coerce(int), vol.Range(min=1, max=32)),
        vol.Required("start"): cv.string,
        vol.Optional("seconds", default=60): vol.All(vol.Coerce(int), vol.Range(min=5, max=MAX_TEST_SECONDS)),
        vol.Optional("stream", default=1): vol.All(vol.Coerce(int), vol.In([1, 2])),
        vol.Optional("keep_file", default=True): cv.boolean,
    }
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    data = entry.data
    client = NvrClient(
        get_async_client(hass, verify_ssl=data[CONF_VERIFY_SSL]),
        data[CONF_HOST],
        data[CONF_PORT],
        data[CONF_USE_SSL],
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
    )
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = client

    if not hass.services.has_service(DOMAIN, SERVICE_SPEED_TEST):

        async def _speed_test(call: ServiceCall) -> ServiceResponse:
            clients = list(hass.data.get(DOMAIN, {}).values())
            if not clients:
                raise HomeAssistantError("No NVR is set up")
            return await _run_speed_test(hass, clients[0], call.data)

        hass.services.async_register(
            DOMAIN,
            SERVICE_SPEED_TEST,
            _speed_test,
            schema=SPEED_TEST_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if not hass.data.get(DOMAIN):
        hass.services.async_remove(DOMAIN, SERVICE_SPEED_TEST)
    return True


def _parse_start(text: str) -> datetime:
    text = text.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise HomeAssistantError("start must look like 2026-12-15 20:00:00 (NVR local time)")


def _ffmpeg_summary(stderr: str) -> dict:
    duration = re.search(r"Duration: ([0-9:.]+)", stderr)
    streams = [line.strip() for line in stderr.splitlines() if line.strip().startswith("Stream #")]
    inp = re.search(r"Input #0, ([^,]+)", stderr)
    return {
        "container": inp.group(1) if inp else None,
        "duration": duration.group(1) if duration else None,
        "streams": streams[:6],
    }


async def _ffmpeg(binary: str, *args: str) -> tuple[int, str, float]:
    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        binary, "-hide_banner", *args,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, err = await proc.communicate()
    return proc.returncode, err.decode(errors="replace"), time.monotonic() - started


async def _run_speed_test(hass: HomeAssistant, client: NvrClient, opts: dict) -> dict:
    channel = opts["channel"]
    stream = opts["stream"]
    seconds = opts["seconds"]
    start = _parse_start(opts["start"])
    end = start + timedelta(seconds=seconds)
    result: dict = {
        "request": {"channel": channel, "stream": stream, "start": str(start), "end": str(end), "seconds": seconds},
    }

    # 1. Which recordings does the NVR have around that time?
    t0 = time.monotonic()
    try:
        segments = await client.search(channel, stream, start - timedelta(minutes=30), end + timedelta(minutes=30))
        result["search"] = {"seconds": round(time.monotonic() - t0, 2), "count": len(segments), "segments": segments[:8]}
    except NvrError as err:
        result["search"] = {"error": str(err)}

    # 2. Download the clip at the NVR's full speed.
    raw_fd, raw_path = await hass.async_add_executor_job(tempfile.mkstemp, ".bin", "nvrpb_")
    await hass.async_add_executor_job(os.close, raw_fd)
    try:
        try:
            dl = await client.download(channel, stream, start, end, raw_path, MAX_DOWNLOAD_BYTES, DOWNLOAD_TIMEOUT)
        except NvrError as err:
            result["download"] = {"error": str(err)}
            return result
        mb = dl.bytes / 1_000_000
        result["download"] = {
            "method": dl.method,
            "http_status": dl.status,
            "content_type": dl.content_type,
            "first_byte_s": round(dl.ttfb_s, 2) if dl.ttfb_s is not None else None,
            "total_s": round(dl.seconds, 2),
            "megabytes": round(mb, 2),
            "megabytes_per_s": round(mb / dl.seconds, 2) if dl.seconds else None,
            "x_realtime": round(seconds / dl.seconds, 1) if dl.seconds else None,
            "first_bytes_hex": dl.first_bytes_hex,
            "hit_size_cap": dl.truncated,
            "attempts": dl.attempts,
        }
        if dl.status != 200 or dl.bytes == 0:
            return result

        # 3. Turn it into a phone-friendly MP4 (no re-encode, index at the front).
        binary = get_ffmpeg_manager(hass).binary
        media_dir = hass.config.media_dirs.get("local") or hass.config.path("media")
        out_dir = os.path.join(media_dir, MEDIA_SUBDIR)
        await hass.async_add_executor_job(lambda: os.makedirs(out_dir, exist_ok=True))
        out_name = f"ch{channel}_s{stream}_{start:%Y%m%d_%H%M%S}_{seconds}s.mp4"
        out_path = os.path.join(out_dir, out_name)
        # Apple only plays HEVC in MP4 when it is tagged hvc1 (ffmpeg's default is hev1).
        _, probe_in, _ = await _ffmpeg(binary, "-i", raw_path)
        tag = ["-tag:v", "hvc1"] if "Video: hevc" in probe_in else []
        code, err, took = await _ffmpeg(
            binary, "-y", "-fflags", "+genpts", "-i", raw_path,
            "-map", "0:v:0", "-c:v", "copy", *tag, "-an",
            "-movflags", "+faststart", out_path,
        )
        result["remux"] = {
            "ok": code == 0,
            "seconds": round(took, 2),
            "input": _ffmpeg_summary(err),
        }
        if code != 0:
            result["remux"]["error_tail"] = err[-800:]
            return result
        _, probe_err, _ = await _ffmpeg(binary, "-i", out_path)
        size = await hass.async_add_executor_job(os.path.getsize, out_path)
        result["remux"]["output"] = {**_ffmpeg_summary(probe_err), "megabytes": round(size / 1_000_000, 2)}
        result["total_ready_s"] = round(dl.seconds + took, 2)
        if opts["keep_file"]:
            result["media_file"] = f"My media / {MEDIA_SUBDIR} / {out_name}"
        else:
            await hass.async_add_executor_job(os.remove, out_path)
        return result
    finally:
        await hass.async_add_executor_job(lambda: os.path.exists(raw_path) and os.remove(raw_path))
