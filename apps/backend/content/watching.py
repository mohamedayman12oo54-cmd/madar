"""Watched time, as opposed to the furthest point reached. Ranges are [start, end] seconds."""
MAX_RANGES_PER_REPORT = 50


def merge(ranges, duration):
    """Clamp to the video, sort, and join overlapping or touching ranges."""
    clean = sorted([max(0.0, round(float(s), 1)), round(min(float(e), duration), 1)] for s, e in ranges)
    out = []
    for start, end in clean:
        if end <= start:
            continue
        if out and start <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return out


def seconds(ranges):
    return int(round(sum(e - s for s, e in ranges)))


def percent(ranges, duration):
    return min(100, round(seconds(ranges) * 100 / duration)) if duration else 0
