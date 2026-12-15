"""NVR Playback: fast, phone-friendly playback of Hikvision NVR recordings.

The integration fetches recordings from the NVR in short chunks, turns them
into ordinary MP4 files and serves them to the NVR Playback card, which plays,
scrubs and speeds them up in any browser, including iPhones. It also keeps
the speed_test action used to measure the NVR.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import voluptuous as vol

from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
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
from .clips import ClipManager
from .nvr import NvrClient, NvrError
from .views import ALL_VIEWS

_LOGGER = logging.getLogger(__name__)

STATIC_URL = "/nvr_playback_static"
CARD_VERSION = "0.3.0"


@dataclass
class Runtime:
    """What one configured NVR needs at run time."""

    client: NvrClient
    clips: ClipManager
    cameras: list[dict]

SPEED_TEST_SCHEMA = vol.Schema(
    {
        vol.Optional("channel", default=1): vol.All(vol.Coerce(int), vol.Range(min=1, max=32)),
        vol.Required("start"): cv.string,
        vol.Optional("seconds", default=60): vol.All(vol.Coerce(int), vol.Range(min=1, max=MAX_TEST_SECONDS)),
        vol.Optional("stream", default=1): vol.All(vol.Coerce(int), vol.In([1, 2])),
        vol.Optional("keep_file", default=True): cv.boolean,
        vol.Optional("analyse", default=False): cv.boolean,
        # Seconds into the clip to save a still of, for checking the camera's
        # on-screen clock. Saved under www with a random name for 5 minutes.
        vol.Optional("frames"): [vol.All(vol.Coerce(float), vol.Range(min=0, max=MAX_TEST_SECONDS))],
    }
)


async def _async_setup_shared(hass: HomeAssistant) -> None:
    """Views, the card's static files and the speed test: once per HA run."""
    domain_data = hass.data.setdefault(DOMAIN, {"entries": {}})
    if domain_data.get("shared_ready"):
        return
    domain_data["shared_ready"] = True
    for view in ALL_VIEWS:
        hass.http.register_view(view())
    await hass.http.async_register_static_paths(
        [StaticPathConfig(STATIC_URL, str(Path(__file__).parent / "frontend"), False)]
    )

    async def _speed_test(call: ServiceCall) -> ServiceResponse:
        entries = hass.data.get(DOMAIN, {}).get("entries", {})
        if not entries:
            raise HomeAssistantError("No NVR is set up")
        return await _run_speed_test(hass, next(iter(entries.values())).client, call.data)

    hass.services.async_register(
        DOMAIN,
        SERVICE_SPEED_TEST,
        _speed_test,
        schema=SPEED_TEST_SCHEMA,
        supports_response=SupportsResponse.ONLY,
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
    try:
        cameras = await client.channels()
    except NvrError as err:
        raise ConfigEntryNotReady(f"NVR not reachable: {err}") from err

    cache_dir = os.path.join(tempfile.gettempdir(), "nvr_playback_cache")
    clips = ClipManager(hass, client, get_ffmpeg_manager(hass).binary, cache_dir)
    await clips.async_init()

    await _async_setup_shared(hass)
    hass.data[DOMAIN]["entries"][entry.entry_id] = Runtime(client, clips, cameras)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.get(DOMAIN, {}).get("entries", {}).pop(entry.entry_id, None)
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


def _pes_pts(buf: bytes, i: int) -> float | None:
    """PTS in seconds of the PES packet whose start code is at i, if it has one."""
    if i + 14 > len(buf) or buf[i + 6] & 0xC0 != 0x80 or not buf[i + 7] & 0x80:
        return None
    b = buf[i + 9 : i + 14]
    pts = ((b[0] >> 1) & 7) << 30 | b[1] << 22 | (b[2] >> 1) << 15 | b[3] << 7 | b[4] >> 1
    return round(pts / 90000, 4)


def _analyse_raw(path: str) -> dict:
    """Describe the start of an NVR download: header, packet types, timestamps."""
    with open(path, "rb") as f:
        buf = f.read(3_000_000)
    counts: dict[str, int] = {}
    samples: dict[str, list[str]] = {}
    video: list[dict] = []
    i = buf.find(b"\x00\x00\x01")
    while 0 <= i < len(buf) - 6:
        sid = buf[i + 3]
        if sid >= 0xB9:
            key = f"{sid:02x}"
            counts[key] = counts.get(key, 0) + 1
            if sid in (0xBC, 0xBD, 0xBE, 0xBF) or 0xF0 <= sid <= 0xFF:
                length = int.from_bytes(buf[i + 4 : i + 6], "big")
                if len(samples.setdefault(key, [])) < 4:
                    samples[key].append(buf[i : i + min(6 + length, 96)].hex())
            elif 0xE0 <= sid <= 0xEF and len(video) < 40:
                pts = _pes_pts(buf, i)
                if pts is not None:
                    # Each PES carries NAL units; HEVC IRAP types 16-21 are keyframes.
                    hdr_end = i + 9 + buf[i + 8]
                    nal = buf.find(b"\x00\x00\x01", hdr_end, hdr_end + 64)
                    nal_type = (buf[nal + 3] >> 1) & 0x3F if nal >= 0 else None
                    video.append({"offset": i, "pts": pts, "nal": nal_type})
        i = buf.find(b"\x00\x00\x01", i + 4)
    return {"head_hex": buf[:96].hex(), "start_codes": counts, "samples": samples, "video_pes": video}


async def _save_frames(hass: HomeAssistant, binary: str, clip: str, offsets: list[float]) -> list[dict]:
    import secrets

    out_dir = hass.config.path("www", "nvr_playback_tmp")
    await hass.async_add_executor_job(lambda: os.makedirs(out_dir, exist_ok=True))
    saved = []
    for off in offsets[:6]:
        name = f"{secrets.token_hex(12)}.jpg"
        path = os.path.join(out_dir, name)
        code, err, _ = await _ffmpeg(
            binary, "-y", "-ss", f"{off:.3f}", "-i", clip, "-frames:v", "1",
            "-vf", "scale=1600:-2", "-q:v", "4", path,
        )
        saved.append({"offset": off, "url": f"/local/nvr_playback_tmp/{name}" if code == 0 else None})

    def _remove_all() -> None:
        for item in os.listdir(out_dir):
            os.remove(os.path.join(out_dir, item))

    hass.loop.call_later(300, lambda: hass.async_add_executor_job(_remove_all))
    return saved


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
        if opts.get("analyse"):
            result["analysis"] = await hass.async_add_executor_job(_analyse_raw, raw_path)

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
        if opts.get("frames"):
            result["frames"] = await _save_frames(hass, binary, out_path, opts["frames"])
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
