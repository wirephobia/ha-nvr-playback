"""Read timestamps out of the NVR's MPEG program stream downloads.

The NVR hands out recordings in whole GOPs (a keyframe and the frames that
depend on it, about 8 s on these cameras), not cut at the second asked for.
The first video timestamp (PTS) of a download says which GOP it starts with.
"""

from __future__ import annotations

import mmap
from datetime import datetime

PTS_WRAP = 2**33 / 90000  # seconds


def _pes_pts(buf, i: int) -> float | None:
    """PTS in seconds of the PES packet whose start code is at i, if it has one."""
    if i + 14 > len(buf) or buf[i + 6] & 0xC0 != 0x80 or not buf[i + 7] & 0x80:
        return None
    b = buf[i + 9 : i + 14]
    pts = ((b[0] >> 1) & 7) << 30 | b[1] << 22 | (b[2] >> 1) << 15 | b[3] << 7 | b[4] >> 1
    return pts / 90000


def _is_key(buf, i: int, hevc: bool) -> bool:
    """Whether the video PES at i starts a keyframe (parameter sets or IRAP)."""
    start = i + 9 + buf[i + 8]
    nal = buf.find(b"\x00\x00\x01", start, start + 64)
    if nal < 0 or nal + 3 >= len(buf):
        return False
    byte = buf[nal + 3]
    if hevc:
        return ((byte >> 1) & 0x3F) in (16, 17, 18, 19, 20, 21, 32, 33, 34)
    return (byte & 0x1F) in (5, 7)


def keyframe_pts(buf, hevc: bool, limit: int = 2) -> list[float]:
    """PTS of the first `limit` keyframes in a buffer of program stream."""
    found: list[float] = []
    i = buf.find(b"\x00\x00\x01\xe0")
    while i >= 0 and len(found) < limit:
        pts = _pes_pts(buf, i)
        if pts is not None and _is_key(buf, i, hevc):
            found.append(pts)
        i = buf.find(b"\x00\x00\x01\xe0", i + 4)
    return found


def first_video_pts(buf) -> float | None:
    """PTS of the first video packet that carries one."""
    i = buf.find(b"\x00\x00\x01\xe0")
    while i >= 0:
        pts = _pes_pts(buf, i)
        if pts is not None:
            return pts
        i = buf.find(b"\x00\x00\x01\xe0", i + 4)
    return None


def file_keyframe_pts(path: str, hevc: bool, limit: int = 2) -> list[float]:
    with open(path, "rb") as fh:
        try:
            mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:  # empty file
            return []
        with mm:
            return keyframe_pts(mm, hevc, limit)


def pts_diff(a: float, b: float) -> float:
    """a - b, allowing for the 33-bit PTS counter wrapping."""
    d = (a - b) % PTS_WRAP
    return d - PTS_WRAP if d > PTS_WRAP / 2 else d


def _hik_psm_time(buf, i: int) -> datetime | None:
    """The camera's own clock in the Hikvision descriptor of the PSM at i.

    The program stream map before each keyframe carries a descriptor
    0x40 "HK" whose bytes 4-9 hold the frame's wall-clock time, packed as
    2 spare bits, year-2000 (6), month (4), day (5), hour (5), minute (6),
    second (6) and milliseconds (10). This is the time Hik-Connect shows.
    """
    end = min(len(buf), i + 6 + int.from_bytes(buf[i + 4 : i + 6], "big"))
    j = buf.find(b"\x40", i + 6, end)
    while 0 <= j < end - 12:
        if buf[j + 2 : j + 4] == b"HK" and buf[j + 1] >= 10:
            v = int.from_bytes(buf[j + 6 : j + 12], "big")
            ms = (v >> 4) & 0x3FF
            sec = (v >> 14) & 0x3F
            mi = (v >> 20) & 0x3F
            h = (v >> 26) & 0x1F
            d = (v >> 31) & 0x1F
            mo = (v >> 36) & 0xF
            y = 2000 + ((v >> 40) & 0x3F)
            try:
                return datetime(y, mo, d, h, mi, sec, min(ms, 999) * 1000)
            except ValueError:
                return None
        j = buf.find(b"\x40", j + 1, end)
    return None


def first_keyframe_time(buf) -> datetime | None:
    """Camera time of the first keyframe: from the last PSM before the first video packet."""
    first_video = buf.find(b"\x00\x00\x01\xe0")
    if first_video < 0:
        return None
    found = None
    i = buf.find(b"\x00\x00\x01\xbc", 0, first_video)
    while i >= 0:
        found = _hik_psm_time(buf, i) or found
        i = buf.find(b"\x00\x00\x01\xbc", i + 4, first_video)
    return found


def file_first_keyframe_time(path: str) -> datetime | None:
    with open(path, "rb") as fh:
        return first_keyframe_time(fh.read(1_000_000))
