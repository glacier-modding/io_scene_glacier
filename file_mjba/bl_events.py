"""
Animation events (ATMD files) in Blender. Every event is a pose marker of the action, so
it can be moved on the timeline of the Action Editor (View > Show Pose Markers). Its
track, ID, duration and data are kept with the action and edited in the sidebar.
"""

import bpy
from bpy.props import (
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    StringProperty,
)
from bpy.types import PropertyGroup

from ..file_atmd.format import Atmd, AtmdError, Event, Track
from ..file_atmd.types import ENUMS, TYPES

VOID = "void"
_enum_cache = {}  # Blender needs the strings of dynamic enum items to stay alive


def _short(name):
    return name.split(".")[-1]


def _type_items(self, context):
    if "types" not in _enum_cache:
        items = [(VOID, "None", "No event data")]
        items += [(name, _short(name), name) for name in sorted(TYPES)]
        _enum_cache["types"] = items
    return _enum_cache["types"]


def _value_items(self, context):
    kind = self.kind
    if kind not in _enum_cache:
        _enum_cache[kind] = [(n, n, "", v) for n, v in ENUMS.get(kind, [])] or [
            ("0", "0", "", 0)
        ]
    return _enum_cache[kind]


class GlacierEventValue(PropertyGroup):
    name: StringProperty()
    kind: StringProperty()
    number: FloatProperty(name="Value")
    choice: EnumProperty(name="Value", items=_value_items)
    resource: StringProperty(
        name="Resource",
        description="The 8 bytes of the resource reference, in hexadecimal",
    )


def _type_changed(self, context):
    set_fields(self, {})


class GlacierEvent(PropertyGroup):
    name: StringProperty(description="The name of the pose marker of the event")
    track: StringProperty(name="Track", default="Control")
    event_id: IntProperty(name="Event ID", min=0)
    duration: FloatProperty(name="Duration", description="In frames", min=0)
    data_type: EnumProperty(
        name="Data",
        items=_type_items,
        update=_type_changed,
        description="The kind of data the event carries",
    )
    values: CollectionProperty(type=GlacierEventValue)
    # The values in the file, kept when the event isn't moved
    frame: FloatProperty(options={"HIDDEN"})
    start_fraction: FloatProperty(options={"HIDDEN"}, default=-1)
    duration_fraction: FloatProperty(options={"HIDDEN"}, default=-1)


def set_fields(event, values):
    event.values.clear()
    if event.data_type == VOID:
        return
    for field, kind, _ in TYPES[event.data_type][2]:
        item = event.values.add()
        item.name, item.kind = field, kind
        value = values.get(field)
        if kind == "float32":
            item.number = value or 0.0
        elif kind == "ZResourcePtr":
            item.resource = (value or b"\xff" * 8).hex()
        else:
            names = {v: n for n, v in ENUMS.get(kind, [])}
            if value in names:
                item.choice = names[value]


def get_fields(event):
    values = {}
    for item in event.values:
        if item.kind == "float32":
            values[item.name] = item.number
        elif item.kind == "ZResourcePtr":
            try:
                raw = bytes.fromhex(item.resource)
            except ValueError:
                raw = b""
            if len(raw) != 8:
                raise AtmdError(
                    "%s of event %s has to be 16 hexadecimal digits"
                    % (item.name, event.name)
                )
            values[item.name] = raw
        else:
            values[item.name] = dict(ENUMS.get(item.kind, [])).get(item.choice, 0)
    return values


def _marker(action, event):
    return action.pose_markers.get(event.name)


def _unique_name(action, track, event_id):
    base = "%s %d" % (track, event_id)
    name, n = base, 1
    while action.pose_markers.get(name) is not None:
        n += 1
        name = "%s (%d)" % (base, n)
    return name


def take_frames(action, scene):
    start, end = scene.frame_start, scene.frame_end
    if action.get("glacier_frames"):
        start = action.get("glacier_first_frame", start)
        end = start + int(action["glacier_frames"]) - 1
    return start, max(end, start + 1)


def add_event(
    action, frame, track="Control", event_id=0, duration=0.0, data_type=VOID, values=None
):
    event = action.glacier_events.add()
    event.name = _unique_name(action, track, event_id)
    event.track, event.event_id, event.duration = track, event_id, duration
    event.data_type = data_type
    set_fields(event, values or {})
    event.frame = frame
    marker = action.pose_markers.new(event.name)
    marker.frame = int(round(frame))
    return event


def remove_event(action, index):
    event = action.glacier_events[index]
    marker = _marker(action, event)
    if marker is not None:
        action.pose_markers.remove(marker)
    action.glacier_events.remove(index)


def import_events(action, path, first_frame, frame_count):
    atmd = Atmd.load(path)
    for marker in list(action.pose_markers):
        if action.glacier_events.get(marker.name) is not None:
            action.pose_markers.remove(marker)
    action.glacier_events.clear()
    span = max(frame_count - 1, 1)
    for track in atmd.tracks:
        for e in track.events:
            event = add_event(
                action,
                first_frame + e.start * span,
                track.name,
                e.event_id,
                e.duration * span,
                e.data_type,
                e.values,
            )
            event.start_fraction, event.duration_fraction = e.start, e.duration
    action.glacier_sync_track = atmd.sync_track
    action["glacier_atmd"] = path
    action["glacier_first_frame"] = first_frame
    action["glacier_frames"] = frame_count
    return sum(len(t.events) for t in atmd.tracks)


def export_events(action, path, first_frame, frame_count):
    span = max(frame_count - 1, 1)
    same_length = action.get("glacier_frames") == frame_count
    tracks = {}
    for event in action.glacier_events:
        marker = _marker(action, event)
        frame = event.frame
        if marker is not None and abs(marker.frame - round(event.frame)) > 1e-6:
            frame = marker.frame
        moved = abs(frame - event.frame) > 1e-6 or not same_length
        start = (frame - first_frame) / span
        if not moved and event.start_fraction >= 0:
            start = event.start_fraction
        duration = event.duration / span
        if (
            not moved
            and event.duration_fraction >= 0
            and abs(event.duration_fraction * span - event.duration) < 1e-4
        ):
            duration = event.duration_fraction
        start = min(max(start, 0.0), 1.0)
        tracks.setdefault(event.track, []).append(
            Event(event.event_id, start, duration, event.data_type, get_fields(event))
        )
    atmd = Atmd()
    atmd.tracks = [Track(name, events) for name, events in tracks.items()]
    atmd.sync_track = action.glacier_sync_track if atmd.tracks else -1
    atmd.save(path)
    return sum(len(t.events) for t in atmd.tracks)


def draw_event(layout, event):
    layout.prop(event, "track")
    layout.prop(event, "event_id")
    layout.prop(event, "duration")
    layout.prop(event, "data_type")
    for item in event.values:
        label = item.name[2:] if item.name.startswith("m_") else item.name
        if item.kind == "float32":
            layout.prop(item, "number", text=label)
        elif item.kind == "ZResourcePtr":
            layout.prop(item, "resource", text=label)
        else:
            layout.prop(item, "choice", text=label)


classes = [GlacierEventValue, GlacierEvent]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Action.glacier_events = CollectionProperty(type=GlacierEvent)
    bpy.types.Action.glacier_event_index = IntProperty()
    bpy.types.Action.glacier_sync_track = IntProperty(default=-1)


def unregister():
    del bpy.types.Action.glacier_sync_track
    del bpy.types.Action.glacier_event_index
    del bpy.types.Action.glacier_events
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
