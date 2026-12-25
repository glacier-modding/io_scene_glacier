"""
Sequences (ZSequenceEntity) in QuickEntity JSON (.entity.json, as used by GlacierKit and
the Simple Mod Framework). Files of QuickEntity 3.2 (GlacierKit 2 and version 3 of the
framework) and of 3.1 (the versions before) are read, and keep their version when a
sequence is exported to them. New files are of 3.2.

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

Euler angles are in degrees, applied X first, then Y, then Z (Blender's XYZ), but turning
the other way: the game's angles are Blender's negated. That holds for the curves and for
QuickEntity rotations. Cameras look along -Z with Y up, like Blender cameras. Curves move
an entity in the world, whatever their coordinate space says: the game leaves the
sequence's origin out of them.

This file doesn't depend on Blender.
"""

import hashlib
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


def entities_of(document):
    """The entities of a file, which QuickEntity 3.2 renamed"""
    return document.get("subEntities", document.get("entities", {}))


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
        return value.get("id", value.get("resource")) if isinstance(value, dict) else value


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
        self.entities = entities_of(document)
        self.id = sequence_id
        self.entity = self.entities[sequence_id]
        self.name = self.entity.get("name", sequence_id)
        self.groups, self.tracks = self._children(self.entity)

    @staticmethod
    def list(document):
        return [
            (key, entity.get("name", key))
            for key, entity in entities_of(document).items()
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
        refs = []
        for n, (start, duration, camera) in enumerate(cuts):
            if n < len(items):
                item = items[n]
            elif items:
                key = self.new_entity_id()
                entity = json.loads(json.dumps(items[-1].entity))
                entity["name"] = "%s%02d" % (items[0].entity.get("name", "Camera"), n)
                self.entities[key] = entity
                item = Item(key, entity)
            else:
                key = self.new_entity_id()
                entity = new_entity(
                    "ActiveCameraItem%02d" % n, track.id, "zsingleactivecamerasource"
                )
                self.entities[key] = entity
                item = Item(key, entity)
            item.set_time(start, duration)
            set_prop(item.entity, "m_pCamera", camera, "SEntityTemplateReference")
            refs.append(item.id)
        for item in items[len(cuts) :]:
            self.entities.pop(item.id, None)
        set_prop(track.entity, "m_aItems", refs)
        track.items = [Item(r, self.entities[r]) for r in refs]


# Making new sequences

def module_entity(name):
    """The factory and blueprint of an entity of an engine class, like zcameraentity"""
    return (
        "[modules:/%s.class].pc_entitytype" % name,
        "[modules:/%s.class].pc_entityblueprint" % name,
    )


def new_entity(name, parent, kind, properties=None):
    factory_path, blueprint_path = module_entity(kind)
    return {
        "parent": parent,
        "name": name,
        "factory": factory_path,
        "blueprint": blueprint_path,
        "properties": properties or {},
    }


def reference(value):
    return {"type": "SEntityTemplateReference", "value": value, "postInit": True}


def references(values):
    return {"type": "TArray<SEntityTemplateReference>", "value": list(values), "postInit": True}


def game_time(seconds):
    return {"type": "ZGameTime", "value": {"m_nTicks": int(round(seconds * TICKS))}}


def curve(data):
    return {"type": "ZCurve", "value": {"data": data}}


def transform(rotation=(0, 0, 0), position=(0, 0, 0)):
    """An SMatrix43: rotation in degrees (X, then Y, then Z), position in meters"""
    return {
        "type": "SMatrix43",
        "value": {
            "rotation": dict(zip("xyz", (float(r) for r in rotation))),
            "position": dict(zip("xyz", (float(p) for p in position))),
        },
    }


def ioi_hash(path):
    """The runtime ID of a resource path, like the game makes them"""
    return "00" + hashlib.md5(path.lower().encode()).hexdigest().upper()[2:16]


def new_document(name):
    """An empty QuickEntity template for new sequences"""
    path = "[assembly:/_pro/scenes/custom/sequences/%s.entitytemplate]" % name.lower()
    root = "fffffffffffffffe"
    factory_path, blueprint_path = module_entity("zspatialentity")
    return {
        "factory": ioi_hash(path + ".pc_entitytype"),
        "blueprint": ioi_hash(path + ".pc_entityblueprint"),
        "rootEntity": root,
        "subEntities": {
            root: {
                "parent": None,
                "name": name,
                "factory": factory_path,
                "blueprint": blueprint_path,
            }
        },
        "propertyOverrides": [],
        "overrideDeletes": [],
        "pinConnectionOverrides": [],
        "pinConnectionOverrideDeletes": [],
        "externalScenes": [],
        "subType": "template",
        "quickEntityVersion": 3.2,
        "extraFactoryReferences": [],
        "extraBlueprintReferences": [],
        "comments": [],
    }


class SequenceBuilder:
    """
    Adds a new sequence to a QuickEntity document: an origin (the place the sequence plays,
    with every new entity under it), the sequence, its camera track, and a group for every
    camera and actor. A sequence of the same name made before is replaced.
    """

    def __init__(self, document, name, duration, origin=None, parent=None, letterbox=True, letterbox_fade=0.0):
        self.document = document
        self.entities = entities_of(document)
        self.duration = duration
        if parent is None:
            parent = document.get("rootEntity")
        self.remove(name)
        self.origin = self.add(
            name + " Origin",
            parent,
            "zspatialentity",
            {"m_mTransform": origin or transform()},
        )
        if parent is not None and parent in self.entities:
            if factory(self.entities[parent]) in ("zspatialentity", "zcompositeentity"):
                self.entities[self.origin]["properties"]["m_eidParent"] = reference(parent)
        properties = {
            "m_duration": game_time(duration),
            "m_sequenceOrigin": reference(self.origin),
            "m_aTracksAndGroups": references([]),
            "m_bCanBeInterrupted": {"type": "bool", "value": True},
        }
        if letterbox:
            properties["m_bLetterbox"] = {"type": "bool", "value": True}
            properties["m_eLetterBoxAspect"] = {
                "type": "ZSequenceEntity.ELetterBoxAspect",
                "value": "LETTERBOXASPECT_CINEMASCOPE",
            }
            if letterbox_fade > 0:
                # The bars fade out, like at the end of the game's intros
                properties["m_letterboxFadeOut"] = game_time(min(letterbox_fade, duration))
        self.id = self.add(name, self.origin, "zsequenceentity", properties)
        self.camera_track = self.add(
            "Active Camera Track", self.id, "zrenderdestinationtrack", {"m_aItems": references([])}
        )
        self._list(self.id).append(self.camera_track)

    def remove(self, name):
        """Removes the sequence named name, with everything under its origin"""
        old = [
            k
            for k, e in self.entities.items()
            if factory(e) == "zsequenceentity" and e.get("name") == name
        ]
        for key in old:
            origin = prop(self.entities[key], "m_sequenceOrigin")
            top = origin if isinstance(origin, str) and origin in self.entities else key
            doomed, pending = set(), [top]
            while pending:
                current = pending.pop()
                doomed.add(current)
                pending += [k for k, e in self.entities.items() if e.get("parent") == current]
            for k in doomed:
                self.entities.pop(k, None)

    def new_id(self):
        while True:
            key = "cafe%012x" % random.getrandbits(48)
            if key not in self.entities:
                return key

    def add(self, name, parent, kind, properties=None):
        key = self.new_id()
        self.entities[key] = new_entity(name, parent, kind, properties)
        return key

    def _list(self, key, name="m_aTracksAndGroups"):
        return self.entities[key]["properties"][name]["value"]

    def _item(self, name, track, kind, start, duration, properties):
        item = self.add(
            name,
            track,
            kind,
            dict(
                {"m_startTime": game_time(start), "m_duration": game_time(duration)},
                **properties,
            ),
        )
        self._list(track, "m_aItems").append(item)
        return item

    def _group(self, name, target):
        group = self.add(
            "EntityTrack_" + name,
            self.id,
            "zentitygroup",
            {"m_targetEntity": reference(target), "m_aTracksAndGroups": references([])},
        )
        self._list(self.id).append(group)
        return group

    def _track(self, name, group, kind, properties=None):
        track = self.add(
            name,
            group,
            kind,
            dict(
                {
                    "m_entityGroup": reference(group),
                    "m_aItems": references([]),
                    "m_bRestoreValueAfterEnd": {"type": "bool", "value": False},
                },
                **(properties or {}),
            ),
        )
        self._list(group).append(track)
        return track

    def add_camera(self, name, curves, fov, space="CSPACE_SEQUENCE_ORIGIN", start=0.0, duration=None):
        """
        A camera moved by curves. curves: ZCurve data for m_CurveX, m_CurveY, m_CurveZ (meters)
        and m_CurveRotX, m_CurveRotY, m_CurveRotZ (degrees); fov: ZCurve data of the
        vertical field of view in degrees. Returns the camera's reference.
        """
        duration = self.duration - start if duration is None else duration
        fov_now = float(fov[0][1]) if fov else 45.0
        camera = self.add(
            name,
            self.origin,
            "zcameraentity",
            {
                "m_mTransform": transform(),
                "m_eidParent": reference(self.origin),
                "m_eProjectionType": {"type": "ICameraEntity.EProjectionType", "value": "ePerspectiveRH"},
                "m_fFovYDeg": {"type": "float32", "value": fov_now},
                "m_fNearZ": {"type": "float32", "value": 0.05},
                "m_fFarZ": {"type": "float32", "value": 3000.0},
            },
        )
        group = self._group(name, camera)
        track = self._track("TrajectoryTrack", group, "ztrajectorytrack")
        properties = {k: curve(v) for k, v in curves.items()}
        properties["m_eCoordinateSpace"] = {"type": "ECoordinateSpace", "value": space}
        self._item("CurveTrajectoryItem", track, "zeulerangletrajectorysource", start, duration, properties)
        track = self._track(
            "FovTrack",
            group,
            "zentitypropertytrack",
            {"m_sPropertyName": {"type": "ZString", "value": "m_fFovYDeg"}},
        )
        self._item("CurveItem", track, "zfloatcurvesource", start, duration, {"m_curve": curve(fov)})
        return camera

    def add_actor(self, name, target, animation, root_motion=True, space="CSPACE_SEQUENCE_ORIGIN", start=0.0, duration=None, curves=None, restore=False):
        """
        An entity of the scene (target: a local id or an external reference) that plays an
        animation (MJBA runtime ID), with its root motion if root_motion. With curves (as for
        add_camera) it is moved by those instead. restore: it goes back to where it was when
        the animation ends.
        """
        duration = self.duration - start if duration is None else duration
        if isinstance(target, str) and target not in self.entities:
            # The entity is in another brick, like 47 in the scenario: a stand-in with its ID,
            # outside the origin, so the file is valid and copying the origin leaves it behind
            self.entities[target] = new_entity(
                "%s (stand-in: the entity is in your brick)" % name,
                self.document.get("rootEntity"),
                "zentity",
            )
        group = self._group(name, target)
        resource = {
            "type": "ZRuntimeResourceID",
            "value": {"id": animation, "type": "normal"}
            if "subEntities" in self.document
            else {"resource": animation, "flag": "5F"},
        }
        track = self._track(
            "MorphemeBoneTrack",
            group,
            "zmorphemebonetrack",
            {
                "m_sSlotName": {"type": "ZString", "value": "FullBody"},
                "m_bUpperBody": {"type": "bool", "value": False},
            },
        )
        self._item("BoneResourceItem", track, "zmorphemebonesource", start, duration, {"m_animationResourceID": resource})
        restored = {"m_bRestoreValueAfterEnd": {"type": "bool", "value": bool(restore)}}
        if curves:
            track = self._track("TrajectoryTrack", group, "ztrajectorytrack", restored)
            properties = {k: curve(v) for k, v in curves.items()}
            properties["m_eCoordinateSpace"] = {"type": "ECoordinateSpace", "value": "CSPACE_OBJECT_TO_WORLD"}
            self._item("CurveTrajectoryItem", track, "zeulerangletrajectorysource", start, duration, properties)
        elif root_motion:
            track = self._track("MorphemeTrajectoryTrack", group, "zmorphemetrajectorytrack", restored)
            self._item(
                "TrajectoryResourceItem",
                track,
                "zmorphemetrajectorysource",
                start,
                duration,
                {
                    "m_animationResourceID": resource,
                    "m_eCoordinateSpace": {"type": "ECoordinateSpace", "value": space},
                },
            )
        return group

    def set_camera_cuts(self, cuts):
        """cuts: [(start seconds, camera reference)], each lasting until the next"""
        cuts = sorted(cuts, key=lambda c: c[0])
        for n, (start, camera) in enumerate(cuts):
            end = cuts[n + 1][0] if n + 1 < len(cuts) else self.duration
            self._item(
                "ActiveCameraItem%02d" % n,
                self.camera_track,
                "zsingleactivecamerasource",
                start,
                end - start,
                {"m_pCamera": reference(camera)},
            )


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
