"""Chunked clips: fetch a stretch of recording from the NVR and keep it as a
phone-friendly MP4 in a small disk cache.

All times here are "naive local": the NVR's own clock, which matches Home
Assistant's time zone. A chunk is named by its start and length, and the
browser asks for chunks aligned to the length, so neighbours hit the cache.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .nvr import NvrClient, NvrError
from .psinfo import file_first_keyframe_time, file_keyframe_pts, first_video_pts, pts_diff

_LOGGER = logging.getLogger(__name__)

# The NVR returns whole GOPs (about 8 s here) whose keyframe falls inside the
# range asked for. Fetch from a little more than a GOP before the chunk so the
# clip covers its start, and past its end so neighbouring chunks overlap.
LEAD_PAD_S = 10
TAIL_PAD_S = 12
# Bump when the cached clip layout or timing changes, so old chunks are ignored.
CACHE_GEN = "g4"
CACHE_MAX_BYTES = 2 * 1024**3
CACHE_MAX_AGE_S = 3 * 3600
# A chunk that ends this close to "now" may still be recording: rebuild it later.
FRESH_S = 30
MAX_DOWNLOAD_BYTES = 400 * 1024 * 1024
DOWNLOAD_TIMEOUT = 120

ALLOWED_SECONDS = (30, 60, 120, 180, 300)
NAME_RE = re.compile(r"^[a-z0-9_]+\.mp4$")


class NoRecording(Exception):
    """The NVR has nothing for that chunk."""


def parse_naive(text: str | None) -> datetime | None:
    if not text:
        return None
    text = text.strip().rstrip("Z").replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _duration_s(ffmpeg_stderr: str) -> float | None:
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", ffmpeg_stderr)
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


class ClipManager:
    """Builds and caches chunk MP4s; one build per chunk at a time."""

    def __init__(self, hass: HomeAssistant, client: NvrClient, ffmpeg_binary: str, cache_dir: str) -> None:
        self._hass = hass
        self._client = client
        self._ffmpeg = ffmpeg_binary
        self.cache_dir = cache_dir
        self._tasks: dict[str, asyncio.Task] = {}
        # The NVR serves a couple of downloads well; more just slows each one.
        self._sem = asyncio.Semaphore(2)

    async def async_init(self) -> None:
        await self._hass.async_add_executor_job(lambda: os.makedirs(self.cache_dir, exist_ok=True))

    def clip_path(self, name: str) -> str | None:
        if not NAME_RE.match(name):
            return None
        return os.path.join(self.cache_dir, name)

    async def prepare(self, channel: int, stream: int, start: datetime, seconds: int) -> dict:
        key = f"{CACHE_GEN}_c{channel}_s{stream}_{start:%Y%m%d%H%M%S}_{seconds}"
        meta = await self._hass.async_add_executor_job(self._read_meta, key)
        if meta and not (meta.get("partial") and time.time() - meta.get("built", 0) > FRESH_S):
            return meta
        task = self._tasks.get(key)
        if task is None or task.done():
            task = self._hass.async_create_background_task(
                self._build(key, channel, stream, start, seconds), f"nvr_playback build {key}"
            )
            self._tasks[key] = task
            task.add_done_callback(lambda _t, k=key: self._tasks.pop(k, None))
        return await asyncio.shield(task)

    def _read_meta(self, key: str) -> dict | None:
        meta_path = os.path.join(self.cache_dir, key + ".json")
        mp4_path = os.path.join(self.cache_dir, key + ".mp4")
        if not (os.path.exists(meta_path) and os.path.exists(mp4_path)):
            return None
        try:
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            return None
        os.utime(mp4_path)  # keep recently used chunks in the cache
        return meta

    async def _run_ffmpeg(self, *args: str) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(
            self._ffmpeg, "-hide_banner", *args,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        return proc.returncode, err.decode(errors="replace")

    async def _build(self, key: str, channel: int, stream: int, start: datetime, seconds: int) -> dict:
        end = start + timedelta(seconds=seconds)
        fetch_from = start - timedelta(seconds=LEAD_PAD_S)
        fetch_to = end + timedelta(seconds=TAIL_PAD_S)
        now = dt_util.now().replace(tzinfo=None)  # the NVR runs on HA's local time

        async with self._sem:
            t0 = time.monotonic()
            segments = await self._client.search(channel, stream, fetch_from, end)
            spans = [
                (parse_naive(s["start"]), parse_naive(s["end"])) for s in segments
            ]
            spans = [(a, b) for a, b in spans if a and b and b > fetch_from and a < fetch_to]
            # The NVR lists a recording only once it is closed, so the file
            # being written now is missing from the search. Up to "now" we
            # assume recording carries on and let the download decide.
            known_end = max((b for _, b in spans), default=None)
            if known_end is not None and known_end >= end:
                covered_end = end
            elif start < now:
                covered_end = min(end, now)
            else:
                raise NoRecording
            if covered_end <= start:
                raise NoRecording

            raw_path = os.path.join(self.cache_dir, key + ".raw")
            out_tmp = os.path.join(self.cache_dir, key + ".part.mp4")
            out_path = os.path.join(self.cache_dir, key + ".mp4")
            try:
                dl = await self._client.download(
                    channel, stream, fetch_from, min(fetch_to, max(covered_end, now)),
                    raw_path, MAX_DOWNLOAD_BYTES, DOWNLOAD_TIMEOUT,
                )
                if dl.status != 200 or dl.bytes == 0:
                    raise NoRecording
                t_dl = time.monotonic() - t0

                _, probe_in = await self._run_ffmpeg("-i", raw_path)
                hevc = "Video: hevc" in probe_in
                tag = ["-tag:v", "hvc1"] if hevc else []
                keys = await self._hass.async_add_executor_job(file_keyframe_pts, raw_path, hevc, 2)
                cam_time = await self._hass.async_add_executor_job(file_first_keyframe_time, raw_path)
                code, err = await self._run_ffmpeg(
                    "-y", "-fflags", "+genpts", "-i", raw_path,
                    "-map", "0:v:0", "-c:v", "copy", *tag, "-an",
                    "-movflags", "+faststart", "-f", "mp4", out_tmp,
                )
                if code != 0:
                    raise NvrError(f"remux failed: {err[-300:]}")
                _, probe_out = await self._run_ffmpeg("-i", out_tmp)
                duration = _duration_s(probe_out)
                if not duration:
                    raise NvrError("could not read the clip length")
                await self._hass.async_add_executor_job(os.replace, out_tmp, out_path)
            finally:
                await self._hass.async_add_executor_job(_remove_quiet, raw_path, out_tmp)

        # The clip starts at the first keyframe at or after fetch_from (or
        # where the recording begins, after a gap). Its own time, as the
        # camera stamped it (what Hik-Connect shows), is in the stream; only
        # without that, ask the NVR which second it filed the keyframe under.
        first_known = min((a for a, _ in spans), default=None)
        lo = max(fetch_from, first_known.replace(microsecond=0)) if first_known else fetch_from
        located, probes = None, 0
        if cam_time is not None and abs((cam_time - fetch_from).total_seconds()) > 120:
            _LOGGER.debug("camera time %s of %s is far from the NVR's; ignoring it", cam_time, key)
            cam_time = None
        if cam_time is None and keys:
            gop = pts_diff(keys[1], keys[0]) if len(keys) > 1 else 12.0
            span = int(min(30, max(2, gop + 2)))
            try:
                located, probes = await self._locate(channel, stream, lo, keys[0], span)
            except NvrError as err:
                _LOGGER.debug("could not locate the first keyframe of %s: %s", key, err)
        if located is None and cam_time is None:
            _LOGGER.debug("keyframe of %s not located; assuming it is at %s", key, lo)
        clip_start = cam_time or located or lo
        meta = {
            "file": key + ".mp4",
            "chunk_start": start.strftime("%Y-%m-%dT%H:%M:%S"),
            "seconds": seconds,
            "lead": round((start - clip_start).total_seconds(), 3),
            "duration": round(duration, 3),
            "partial": end > now - timedelta(seconds=FRESH_S),
            "built": time.time(),
            "build_s": round(time.monotonic() - t0, 2),
            "download_s": round(t_dl, 2),
            "megabytes": round(dl.bytes / 1e6, 2),
            "clip_start": clip_start.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3],
            "located": located is not None,
            "time_source": "camera" if cam_time else ("nvr_index" if located else "guess"),
            "probes": probes,
        }
        await self._hass.async_add_executor_job(self._write_meta, key, meta)
        self._hass.async_create_background_task(self._cleanup(), "nvr_playback cache cleanup")
        _LOGGER.debug("built %s: %s", key, meta)
        return meta

    async def _locate(self, channel: int, stream: int, lo: datetime, k_pts: float, span: int) -> tuple[datetime | None, int]:
        """Find the second in [lo, lo + span) holding the keyframe whose PTS is k_pts.

        A download of [a, b) starts with that keyframe exactly when the
        keyframe lies in [a, b), so halving the window narrows it to a second.
        """
        probes = 0

        async def holds(a: datetime, b: datetime) -> bool:
            nonlocal probes
            probes += 1
            pts = first_video_pts(await self._client.peek(channel, stream, a, b))
            return pts is not None and abs(pts_diff(pts, k_pts)) < 0.05

        hi = lo + timedelta(seconds=span)
        while (hi - lo).total_seconds() > 1:
            mid = lo + timedelta(seconds=int((hi - lo).total_seconds()) // 2)
            if await holds(lo, mid):
                hi = mid
            else:
                lo = mid
        if not await holds(lo, lo + timedelta(seconds=1)):
            return None, probes
        return lo + timedelta(seconds=0.5), probes

    def _write_meta(self, key: str, meta: dict) -> None:
        with open(os.path.join(self.cache_dir, key + ".json"), "w", encoding="utf-8") as fh:
            json.dump(meta, fh)

    async def _cleanup(self) -> None:
        await self._hass.async_add_executor_job(self._cleanup_sync)

    def _cleanup_sync(self) -> None:
        try:
            entries = []
            for name in os.listdir(self.cache_dir):
                path = os.path.join(self.cache_dir, name)
                if name.endswith(".mp4") and not name.endswith(".part.mp4"):
                    st = os.stat(path)
                    entries.append((st.st_mtime, st.st_size, name))
            entries.sort()
            total = sum(size for _, size, _ in entries)
            cutoff = time.time() - CACHE_MAX_AGE_S
            for mtime, size, name in entries:
                if mtime >= cutoff and total <= CACHE_MAX_BYTES:
                    break
                key = name[: -len(".mp4")]
                _remove_quiet(
                    os.path.join(self.cache_dir, name),
                    os.path.join(self.cache_dir, key + ".json"),
                )
                total -= size
        except OSError as err:
            _LOGGER.debug("cache cleanup failed: %s", err)


def _remove_quiet(*paths: str) -> None:
    for path in paths:
        try:
            os.remove(path)
        except OSError:
            pass
