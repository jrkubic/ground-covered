"""A tiny FIT encoder for tests: just enough of the protocol (file_id, record, session, activity)
to make activity files that real readers accept, without committing anyone's watch data."""
from __future__ import annotations

import struct
from datetime import datetime, timezone

FIT_EPOCH = datetime(1989, 12, 31, tzinfo=timezone.utc)
_CRC = [0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
        0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400]

# base types: (code, struct format, invalid value)
ENUM, UINT8, UINT16, SINT32, UINT32 = (0x00, "B", 0xFF), (0x02, "B", 0xFF), (0x84, "H", 0xFFFF), \
    (0x85, "i", 0x7FFFFFFF), (0x86, "I", 0xFFFFFFFF)

MESSAGES = {  # global number, [(field number, name, base type, scale, offset)]
    "file_id": (0, [(0, "type", ENUM, 1, 0), (1, "manufacturer", UINT16, 1, 0), (4, "time_created", UINT32, 1, 0)]),
    "record": (20, [(253, "timestamp", UINT32, 1, 0), (0, "lat", SINT32, 1, 0), (1, "lon", SINT32, 1, 0),
                    (2, "altitude", UINT16, 5, 500), (3, "heart_rate", UINT8, 1, 0), (4, "cadence", UINT8, 1, 0),
                    (5, "distance", UINT32, 100, 0)]),
    "session": (18, [(253, "timestamp", UINT32, 1, 0), (2, "start_time", UINT32, 1, 0), (5, "sport", ENUM, 1, 0),
                     (6, "sub_sport", ENUM, 1, 0), (7, "total_elapsed_time", UINT32, 1000, 0),
                     (8, "total_timer_time", UINT32, 1000, 0), (9, "total_distance", UINT32, 100, 0),
                     (16, "avg_heart_rate", UINT8, 1, 0), (17, "max_heart_rate", UINT8, 1, 0),
                     (22, "total_ascent", UINT16, 1, 0)]),
    "activity": (34, [(253, "timestamp", UINT32, 1, 0), (5, "local_timestamp", UINT32, 1, 0)]),
}
SPORTS = {"running": 1, "cycling": 2, "walking": 11, "training": 10}
FILE_TYPES = {"activity": 4, "monitoring": 32}


def _crc(data: bytes, crc: int = 0) -> int:
    for byte in data:
        for nib in (byte & 0xF, byte >> 4):
            tmp = _CRC[crc & 0xF]
            crc = ((crc >> 4) & 0x0FFF) ^ tmp ^ _CRC[nib]
    return crc


def fit_time(dt: datetime) -> int:
    return int((dt - FIT_EPOCH).total_seconds())


def semicircles(deg: float) -> int:
    return int(round(deg * 2 ** 31 / 180))


class FitWriter:
    def __init__(self):
        self.body = bytearray()
        self.local = {}

    def write(self, msg: str, **values) -> None:
        gnum, fields = MESSAGES[msg]
        if msg not in self.local:
            lt = self.local[msg] = len(self.local)
            self.body += struct.pack("<BBBHB", 0x40 | lt, 0, 0, gnum, len(fields))
            for num, _, (code, fmt, _inv), *_ in fields:
                self.body += struct.pack("<BBB", num, struct.calcsize(fmt), code)
        self.body.append(self.local[msg])
        for _, name, (code, fmt, inv), scale, offset in fields:
            v = values.get(name)
            raw = inv if v is None else int(round((v + offset) * scale))
            self.body += struct.pack("<" + fmt, raw)

    def bytes(self) -> bytes:
        header = struct.pack("<BBHI4s", 14, 0x20, 2132, len(self.body), b".FIT")
        header += struct.pack("<H", _crc(header))
        data = header + bytes(self.body)
        return data + struct.pack("<H", _crc(data))


def make_activity(start: datetime, points: list[tuple[float, float]], *, sport="running", step_s=1,
                  hr=150, utc_offset_s=-5 * 3600, file_type="activity", altitude=200.0, gps=True) -> bytes:
    """An activity FIT file: one record per point, ``step_s`` apart, with distance from the points.
    ``gps=False`` leaves positions out, like a treadmill run measured by a footpod."""
    import math
    w = FitWriter()
    w.write("file_id", type=FILE_TYPES[file_type], manufacturer=255, time_created=fit_time(start))
    dist = 0.0
    prev = None
    for i, (lat, lon) in enumerate(points):
        if prev:
            dist += 6_371_008.8 * math.radians(1) * math.hypot(lat - prev[0], (lon - prev[1]) * math.cos(math.radians(lat)))
        prev = (lat, lon)
        w.write("record", timestamp=fit_time(start) + i * step_s,
                lat=semicircles(lat) if gps else None, lon=semicircles(lon) if gps else None,
                altitude=altitude + 0.05 * i, heart_rate=hr, cadence=85, distance=dist)
    end = fit_time(start) + (len(points) - 1) * step_s
    w.write("session", timestamp=end, start_time=fit_time(start), sport=SPORTS[sport], sub_sport=0,
            total_elapsed_time=end - fit_time(start), total_timer_time=end - fit_time(start),
            total_distance=dist, avg_heart_rate=hr, max_heart_rate=hr + 10, total_ascent=12)
    w.write("activity", timestamp=end, local_timestamp=end + utc_offset_s)
    return w.bytes()
