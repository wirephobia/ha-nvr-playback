"""Read timestamps out of the NVR's MPEG program stream downloads.

The NVR hands out recordings in whole GOPs (a keyframe and the frames that
depend on it, about 8 s on these cameras), not cut at the second asked for.
The first video timestamp (PTS) of a download says which GOP it starts with.
"""

from __future__ import annotations

import mmap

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
