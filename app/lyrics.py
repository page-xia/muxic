"""Timed lyric parsing shared by the player and its tests."""
import bisect
import re

_TIME_TAG = re.compile(r"\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]")
_OFFSET_TAG = re.compile(r"\[offset:([+-]?\d+)\]", re.IGNORECASE)


def parse_lrc(text: str | None) -> list[dict]:
    if not text or text.strip().upper() in {"NULL", "N/A"}:
        return []
    normalized = text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    offset_ms = 0
    offset_match = _OFFSET_TAG.search(normalized)
    if offset_match:
        offset_ms = int(offset_match.group(1))

    grouped: dict[int, list[str]] = {}
    for raw in normalized.splitlines():
        matches = list(_TIME_TAG.finditer(raw))
        if not matches:
            continue
        lyric = raw[matches[-1].end():].strip()
        if not lyric:
            continue
        for match in matches:
            minutes, seconds = int(match.group(1)), int(match.group(2))
            fraction = match.group(3) or "0"
            fraction_seconds = int(fraction) / (10 ** len(fraction))
            time_ms = max(0, minutes * 60_000 + seconds * 1_000 + round(fraction_seconds * 1_000) + offset_ms)
            lines = grouped.setdefault(time_ms, [])
            if lyric not in lines:
                lines.append(lyric)

    return [
        {"time": ms / 1_000, "text": " / ".join(grouped[ms])}
        for ms in sorted(grouped)
    ]


def active_line_index(lines: list[dict], current_time: float) -> int:
    """Return the latest lyric timestamp not later than the playback position."""
    if not lines:
        return -1
    starts = [float(line["time"]) for line in lines]
    return bisect.bisect_right(starts, max(0.0, float(current_time or 0))) - 1
