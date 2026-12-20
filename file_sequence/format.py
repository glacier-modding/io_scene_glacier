"""
Sequences (ZSequenceEntity) in QuickEntity JSON (.entity.json, as used by GlacierKit and
the Simple Mod Framework).

A sequence has tracks and groups (m_aTracksAndGroups). A group (ZEntityGroup) animates
the entity in m_targetEntity with its tracks, a track holds items that play from
m_startTime for m_duration (ZGameTime, 2^20 ticks a second):

    ZMorphemeBoneTrack          ZMorphemeBoneSource: an animation (MJBA) of the bones
    ZMorphemeTrajectoryTrack,
    ZTrajectoryTrack            ZMorphemeTrajectorySource: the root motion of an MJBA
                                ZEulerAngleTrajectorySource: curves, meters and degrees
    ZEntityPropertyTrack        a property (m_sPropertyName), like m_fFovYDeg of a
                                camera: ZMorphemeFovSource (the field of view of a
                                camera MJBA), ZFloatCurveSource
    ZRenderDestinationTrack     ZSingleActiveCameraSource: the camera that is shown
    ZEventTrack                 ZEventTrackItem: fires an output pin

A curve (ZCurve) is a list of keys [time 0..1 of the item, value, c5, c4, c3, c2, c1, c0]:
until the next key, value = c5 u^5 + c4 u^4 + c3 u^3 + c2 u^2 + c1 u + c0, where u goes
from 0 to 1.

Euler angles are in degrees, applied X first, then Y, then Z (Blender's XYZ). Cameras
look along -Z with Y up, like Blender cameras.

This file doesn't depend on Blender.
"""

import json
import random

TICKS = 1 << 20  # per second


def factory(entity):
    """The class of an entity: zsequenceentity, zmorphemebonesource, ..."""
    return entity.get("factory", "").split("/")[-1].split(".")[0].split("]")[0].lower()


def prop(entity, name, default=None):
    value = (entity.get("properties") or {}).get(name)
    return default if value is None else value.get("value", default)


def set_prop(entity, name, value, kind=None):
    properties = entity.setdefault("properties", {})
    if name in properties:
        properties[name]["value"] = value
    else:
        properties[name] = {"type": kind, "value": value}


def ticks(value):
    if isinstance(value, dict):
        return int(value.get("m_nTicks", 0))
    return int(value or 0)


def ref_key(ref):
    """A hashable key for an entity reference (local id or external reference)"""
    if isinstance(ref, dict):
        return json.dumps(ref, sort_keys=True)
    return ref


def evaluate(data, t):
    """The value of a ZCurve at t (0..1)"""
    if not data:
        return 0.0
    if t <= data[0][0]:
        return float(data[0][1])
    for key, following in zip(data, data[1:]):
        if t < following[0]:
            span = following[0] - key[0]
            u = (t - key[0]) / span if span > 0 else 0.0
            c5, c4, c3, c2, c1, c0 = key[2:8]
            return ((((c5 * u + c4) * u + c3) * u + c2) * u + c1) * u + c0
    return float(data[-1][1])


def slopes(data, index):
    """dvalue/du at the start and at the end of a segment"""
    c5, c4, c3, c2, c1, _ = data[index][2:8]
    return c1, 5 * c5 + 4 * c4 + 3 * c3 + 2 * c2 + c1


def from_keys(keys):
    """
    Keys [(t, value, slope out, slope in of the next key)] (slopes in value per u of the
    segment) to ZCurve data, with a cubic for every segment.
    """
    data = []
    for i, (t, value, out_slope, _) in enumerate(keys):
        if i + 1 < len(keys):
            end_value, in_slope = keys[i + 1][1], keys[i][3]
            # Hermite: p(u) with p(0) = value, p(1) = end, p'(0) = out, p'(1) = in
            c3 = 2 * value - 2 * end_value + out_slope + in_slope
            c2 = -3 * value + 3 * end_value - 2 * out_slope - in_slope
            data.append([t, value, 0, 0, c3, c2, out_slope, value])
        else:
            data.append([t, value, 0, 0, 0, 0, 0, value])
    return data


class Item:
    def __init__(self, entity_id, entity):
        self.id, self.entity = entity_id, entity
        self.kind = factory(entity)

    @property
    def start(self):
        return ticks(prop(self.entity, "m_startTime")) / TICKS

    @property
    def duration(self):
        return ticks(prop(self.entity, "m_duration")) / TICKS

    def set_time(self, start, duration):
        set_prop(
            self.entity,
            "m_startTime",
            {"m_nTicks": int(round(start * TICKS))},
            "ZGameTime",
        )
        set_prop(
            self.entity,
            "m_duration",
            {"m_nTicks": int(round(duration * TICKS))},
            "ZGameTime",
        )

    @property
    def resource(self):
        value = prop(self.entity, "m_animationResourceID")
        return value.get("resource") if isinstance(value, dict) else value


class Track:
    def __init__(self, entity_id, entity, items):
        self.id, self.entity, self.items = entity_id, entity, items
        self.kind = factory(entity)
        self.property_name = prop(entity, "m_sPropertyName")


class Group:
    def __init__(self, entity_id, entity, target, tracks, groups):
        self.id, self.entity = entity_id, entity
        self.name = entity.get("name", entity_id)
        self.target, self.tracks, self.groups = target, tracks, groups

    def all_items(self, *kinds):
        return [i for t in self.tracks for i in t.items if not kinds or i.kind in kinds]


class Sequence:
    def __init__(self, document, sequence_id):
        self.document = document
        self.entities = document["entities"]
        self.id = sequence_id
        self.entity = self.entities[sequence_id]
        self.name = self.entity.get("name", sequence_id)
        self.groups, self.tracks = self._children(self.entity)

    @staticmethod
    def list(document):
        return [
            (key, entity.get("name", key))
            for key, entity in document.get("entities", {}).items()
            if factory(entity) == "zsequenceentity"
        ]

    @property
    def duration(self):
        return ticks(prop(self.entity, "m_duration")) / TICKS

    def set_duration(self, seconds):
        set_prop(
            self.entity,
            "m_duration",
            {"m_nTicks": int(round(seconds * TICKS))},
            "ZGameTime",
        )

    @property
    def origin(self):
        """The m_mTransform of the sequence origin (when it is in this file)"""
        ref = prop(self.entity, "m_sequenceOrigin")
        entity = self.entities.get(ref) if isinstance(ref, str) else None
        return prop(entity, "m_mTransform") if entity else None

    def _children(self, entity):
        groups, tracks = [], []
        for ref in prop(entity, "m_aTracksAndGroups", []) or []:
            child = self.entities.get(ref) if isinstance(ref, str) else None
            if child is None:
                continue
            if factory(child) == "zentitygroup":
                sub_groups, sub_tracks = self._children(child)
                groups.append(
                    Group(
                        ref, child, prop(child, "m_targetEntity"), sub_tracks, sub_groups
                    )
                )
            else:
                items = [
                    Item(i, self.entities[i])
                    for i in prop(child, "m_aItems", []) or []
                    if isinstance(i, str) and i in self.entities
                ]
                tracks.append(Track(ref, child, items))
        return groups, tracks

    def all_groups(self):
        out, pending = [], list(self.groups)
        while pending:
            group = pending.pop(0)
            out.append(group)
            pending += group.groups
        return out

    def camera_cuts(self):
        return [
            i for t in self.tracks if t.kind == "zrenderdestinationtrack" for i in t.items
        ]

    def event_items(self):
        return [i for t in self.tracks if t.kind == "zeventtrack" for i in t.items]

    def new_entity_id(self):
        while True:
            key = "cafe%012x" % random.getrandbits(48)
            if key not in self.entities:
                return key

    def set_camera_cuts(self, cuts):
        """cuts: [(start seconds, duration seconds, camera reference)]"""
        track = next(
            (t for t in self.tracks if t.kind == "zrenderdestinationtrack"), None
        )
        if track is None:
            raise ValueError("The sequence has no camera track (ZRenderDestinationTrack)")
        items = list(track.items)
        if not items and cuts:
            raise ValueError("The camera track has no item to copy")
        refs = []
        for n, (start, duration, camera) in enumerate(cuts):
            if n < len(items):
                item = items[n]
            else:
                key = self.new_entity_id()
                entity = json.loads(json.dumps(items[-1].entity))
                entity["name"] = "%s%02d" % (items[0].entity.get("name", "Camera"), n)
                self.entities[key] = entity
                item = Item(key, entity)
            item.set_time(start, duration)
            set_prop(item.entity, "m_pCamera", camera, "SEntityTemplateReference")
            refs.append(item.id)
        for item in items[len(cuts) :]:
            self.entities.pop(item.id, None)
        set_prop(track.entity, "m_aItems", refs)
        track.items = [Item(r, self.entities[r]) for r in refs]


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def is_pretty(path):
    """Whether a file is indented, to save it the same way"""
    with open(path, encoding="utf-8") as f:
        start = f.read(3)
    return start.startswith("{\n") or start.startswith("{\r")


def save(document, path, pretty=False):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        if pretty:
            json.dump(document, f, indent="\t", ensure_ascii=False)
        else:
            json.dump(document, f, separators=(",", ":"), ensure_ascii=False)
