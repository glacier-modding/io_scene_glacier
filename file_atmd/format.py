"""
Reader/writer for ATMD files (ZAMDTake, animation take metadata): named tracks of timed
events that go with an MJBA, like footsteps, sounds and interactions.

The file is a BIN1 serialized ZAMDTake:

    ZAMDTake        TArray<ZAMDEventTrack> m_eventTracks, ZVariant m_customData,
                    int32 m_nSyncTrackIndex
    ZAMDEventTrack  ZString m_sName, TArray<ZAMDEvent> m_events
    ZAMDEvent       uint32 m_nEventID, float32 m_fStartFraction (0..1 of the take),
                    float32 m_fDuration (also a fraction), ZVariant m_customData

BIN1: "BIN1", 0, alignment, segment count, 0, big endian uint32 data size, 4 bytes, the
data, then the segments: uint32 id, uint32 size, contents. Pointers in the data are
offsets from its start. An array's elements come first and then, element by element,
what they point to. Arrays and strings are preceded by a uint32 count.

    0x12EBA5ED  uint32 count, the location of every pointer
    0x3989BF9F  uint32 count, the location of every variant type, in the order the
                variants are written, then uint32 count, the types: uint32 index,
                uint32 -1, uint32 size, name, 0, padded to 4
    0x64603664  uint32 count, the location of every resource pointer (ZResourcePtr)

This file doesn't depend on Blender.
"""

import struct

from .types import ENUMS, TYPES

RELOCATIONS, TYPE_IDS, RESOURCES = 0x12EBA5ED, 0x3989BF9F, 0x64603664
NULL = 0xFFFFFFFFFFFFFFFF


class AtmdError(ValueError):
    pass


class Event:
    def __init__(
        self, event_id=0, start=0.0, duration=0.0, data_type="void", values=None
    ):
        self.event_id = event_id
        self.start = start  # fraction of the take
        self.duration = duration
        self.data_type = data_type
        self.values = dict(values or {})  # field: int, float, or bytes (resource)


class Track:
    def __init__(self, name="", events=None):
        self.name = name
        self.events = list(events or [])


class Atmd:
    def __init__(self):
        self.tracks = []
        self.sync_track = 0

    # ------------------------------------------------------------------ reading

    @classmethod
    def load(cls, path):
        with open(path, "rb") as f:
            return cls.from_bytes(f.read())

    @classmethod
    def from_bytes(cls, data):
        try:
            return cls()._read(data)
        except (struct.error, IndexError, KeyError, UnicodeDecodeError) as error:
            raise AtmdError("Not a supported ATMD file (%s)" % error)

    def _read(self, data):
        if data[:4] != b"BIN1":
            raise AtmdError("Not a BIN1 file")
        (size,) = struct.unpack_from(">I", data, 8)
        body = data[16 : 16 + size]
        segments, position = {}, 16 + size
        while position + 8 <= len(data):
            sid, length = struct.unpack_from("<II", data, position)
            segments[sid] = data[position + 8 : position + 8 + length]
            position += 8 + length
        names = {}
        table = segments.get(TYPE_IDS, b"\0\0\0\0\0\0\0\0")
        (count,) = struct.unpack_from("<I", table)
        position = 4 + 4 * count
        (count,) = struct.unpack_from("<I", table, position)
        position += 4
        for _ in range(count):
            index, _, length = struct.unpack_from("<IiI", table, position)
            position += 12
            names[index] = table[position : position + length - 1].decode("utf-8")
            position = (position + length + 3) & ~3

        def string(offset):
            length, pointer = struct.unpack_from("<IxxxxQ", body, offset)
            length &= 0x3FFFFFFF
            return body[pointer : pointer + length].decode("utf-8")

        def array(offset, size):
            start, end, _ = struct.unpack_from("<QQQ", body, offset)
            return [start + size * i for i in range((end - start) // size)]

        for track_offset in array(0, 40):
            track = Track(string(track_offset))
            for event_offset in array(track_offset + 16, 32):
                event_id, start, duration = struct.unpack_from("<Iff", body, event_offset)
                type_index, pointer = struct.unpack_from("<QQ", body, event_offset + 16)
                data_type = names[type_index]
                values = {}
                if data_type != "void":
                    if data_type not in TYPES:
                        raise AtmdError("Unknown event data type %s" % data_type)
                    for field, kind, offset in TYPES[data_type][2]:
                        values[field] = _read_value(body, pointer + offset, kind)
                track.events.append(Event(event_id, start, duration, data_type, values))
            self.tracks.append(track)
        if names[struct.unpack_from("<Q", body, 24)[0]] != "void":
            raise AtmdError("Takes with custom data aren't supported")
        (self.sync_track,) = struct.unpack_from("<i", body, 40)
        return self

    # ------------------------------------------------------------------ writing

    def save(self, path):
        data = self.to_bytes()
        with open(path, "wb") as f:
            f.write(data)

    def to_bytes(self):
        body = bytearray()
        pointers, variants, resources, type_index = [], [], [], {}

        def align(size):
            body.extend(bytes(-len(body) % size))

        def pointer(at, value):
            pointers.append(at)
            struct.pack_into("<Q", body, at, value)

        def type_of(name, at):
            index = type_index.setdefault(name, len(type_index))
            variants.append(at)
            struct.pack_into("<Q", body, at, index)

        def array(at, items, size, alignment=8):
            if not items:
                for i in range(3):
                    pointer(at + 8 * i, NULL)
                return None
            body.extend(bytes((-(len(body) + 4)) % alignment))
            body.extend(struct.pack("<I", len(items)))
            start = len(body)
            body.extend(bytes(size * len(items)))
            end = len(body)
            pointer(at, start)
            pointer(at + 8, end)
            pointer(at + 16, end)
            return start

        def string(at, text):
            raw = text.encode("utf-8")
            align(4)
            body.extend(struct.pack("<I", len(raw) + 1))
            start = len(body)
            body.extend(raw + b"\0")
            struct.pack_into("<I", body, at, len(raw) | 0x40000000)
            pointer(at + 8, start)

        body.extend(bytes(48))
        struct.pack_into("<i", body, 40, self.sync_track)
        tracks = array(0, self.tracks, 40)
        for i, track in enumerate(self.tracks):
            at = tracks + 40 * i
            string(at, track.name)
            events = array(at + 16, track.events, 32)
            for j, event in enumerate(track.events):
                e = events + 32 * j
                struct.pack_into(
                    "<Iff", body, e, event.event_id, event.start, event.duration
                )
            for j, event in enumerate(track.events):
                e = events + 32 * j
                if event.data_type == "void":
                    type_of("void", e + 16)
                    pointer(e + 24, NULL)
                    continue
                size, alignment, fields = TYPES[event.data_type]
                align(alignment)
                start = len(body)
                body.extend(bytes(size))
                for field, kind, offset in fields:
                    _write_value(body, start + offset, kind, event.values.get(field))
                    if kind == "ZResourcePtr":
                        resources.append(start + offset)
                type_of(event.data_type, e + 16)
                pointer(e + 24, start)
        type_of("void", 24)
        pointer(32, NULL)

        segments = [(RELOCATIONS, _counted(sorted(pointers)))]
        table = _counted(variants) + struct.pack("<I", len(type_index))
        for name, index in sorted(type_index.items(), key=lambda item: item[1]):
            raw = name.encode("utf-8") + b"\0"
            table += bytes(-len(table) % 4)  # between names, not after the last
            table += struct.pack("<IiI", index, -1, len(raw)) + raw
        segments.append((TYPE_IDS, table))
        if resources:
            segments.append((RESOURCES, _counted(resources)))
        out = bytearray(b"BIN1\0\x08")
        out += struct.pack(">BxI4x", len(segments), len(body))
        out += body
        for sid, content in segments:
            out += struct.pack("<II", sid, len(content)) + content
        return bytes(out)


def _counted(values):
    return struct.pack("<I%dI" % len(values), len(values), *values)


def _read_value(body, at, kind):
    if kind == "float32":
        return struct.unpack_from("<f", body, at)[0]
    if kind == "ZResourcePtr":
        return bytes(body[at : at + 8])
    return struct.unpack_from("<i", body, at)[0]  # enums


def _write_value(body, at, kind, value):
    if kind == "float32":
        struct.pack_into("<f", body, at, value or 0.0)
    elif kind == "ZResourcePtr":
        body[at : at + 8] = value if value is not None else b"\xff" * 8
    else:
        struct.pack_into("<i", body, at, value or 0)


def enum_items(kind):
    return ENUMS.get(kind, [])
