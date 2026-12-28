"""
Sequences in Blender: every animated entity of a sequence becomes an object, every item
(an animation, a curve) a strip in its NLA tracks, and every camera cut a timeline marker
bound to a camera. Exporting writes the timing, the curves and the camera cuts back to the
.entity.json file; everything else in it is kept.
"""

import json
import math
import os

import bpy
from mathutils import Euler, Matrix

from ..file_mjba import bl_animation
from ..file_mjba.bl_animation import FOV, fcurves, find_camera, setup_fov
from ..file_mjba.format import Mjba, MjbaError
from . import format as seq

SEQUENCE = "glacier_sequence"
TARGET = "glacier_target"
GROUP = "glacier_group"
ITEMS = "glacier_items"
PLACE = "glacier_place"  # on the action that has where an actor is while no strip moves it
KINDS = ("PRIM", "BORG", "MRTR", "MJBA", "ATMD")
EULER = ("m_CurveX", "m_CurveY", "m_CurveZ", "m_CurveRotX", "m_CurveRotY", "m_CurveRotZ")
EULER_PATHS = [("location", i) for i in range(3)] + [
    ("rotation_euler", i) for i in range(3)
]
# Blender radians per degree of a sequence's Euler angles, and of a QuickEntity rotation. The game turns the other
# way: its angles are Blender's XYZ Euler angles, negated.
ROTATION_SCALE = -math.radians(1)


def _scale(data_path):
    return ROTATION_SCALE if data_path == "rotation_euler" else 1.0


class SequenceError(Exception):
    pass


class Resources:
    """Extracted game files (named by hash, like RPKG Tool and GlacierKit save them)"""

    def __init__(self, folder):
        self.files = {}
        if folder and os.path.isdir(folder):
            for root, _, names in os.walk(folder):
                for name in names:
                    self.files.setdefault(name.upper(), os.path.join(root, name))

    def find(self, resource, kind):
        if not resource:
            return None
        return self.files.get(("%s.%s" % (resource, kind)).upper())

    def any(self, resource):
        """The path of a file whose kind isn't known, or None"""
        return next((p for p in (self.find(resource, k) for k in KINDS) if p), None)


def smatrix(value):
    """A QuickEntity SMatrix43 (rotation in degrees, position in meters) to a Matrix"""
    if not value:
        return Matrix()
    r, p = value.get("rotation", {}), value.get("position", {})
    rotation = Euler([r.get(a, 0) * ROTATION_SCALE for a in "xyz"], "XYZ").to_matrix()
    return Matrix.Translation([p.get(a, 0) for a in "xyz"]) @ rotation.to_4x4()


def _place_strip(owner, action, start, length, end=None):
    """
    Put an action that plays from start for length frames in the first NLA track of
    owner where it fits. end crops it.
    """
    if hasattr(action, "use_frame_range"):  # Blender 3.1 and later
        action.use_frame_range = True
        action.frame_start, action.frame_end = start, start + max(length, 1)
    data = owner.animation_data or owner.animation_data_create()
    data.action = None
    begin = int(round(start))
    finish = begin + (min(length, end - start) if end is not None else length)
    for track in data.nla_tracks:
        if any(s.action is not None and PLACE in s.action.keys() for s in track.strips):
            continue
        if all(s.frame_end <= begin or s.frame_start >= finish for s in track.strips):
            break
    else:
        track = data.nla_tracks.new()
        track.name = "Sequence"
    strip = track.strips.new(action.name, begin, action)
    strip.extrapolation = "NOTHING"
    if (
        end is not None
        and end - start < strip.action_frame_end - strip.action_frame_start
    ):
        strip.action_frame_end = strip.action_frame_start + (end - start)
    action["glacier_strip"] = [strip.frame_start, strip.frame_end]
    return strip


def _place_actor(obj, matrix, first, last):
    """
    Keep obj at matrix where no strip above moves it. Blender would put it at the origin there, whatever its own
    location is
    """
    obj.matrix_basis = matrix
    action = bl_animation.new_action(obj, obj.name + " Place")
    for path in ("location", "rotation_quaternion" if obj.rotation_mode == "QUATERNION" else "rotation_euler"):
        obj.keyframe_insert(data_path=path, frame=first, group="Place")
    action[PLACE] = True
    data = obj.animation_data
    data.action = None
    track = data.nla_tracks.new()
    track.name = "Place"
    strip = track.strips.new(action.name, int(first), action)
    strip.extrapolation = "HOLD"


def _key_curve(obj, path, index, data, first, length, scale, group):
    """Key a ZCurve on obj (frames: first + t * length), with matching handles"""
    obj.keyframe_insert(data_path=path, index=index, frame=first, group=group)
    curve = next(
        c
        for c in fcurves(obj.animation_data.action, obj)
        if c.data_path == path and c.array_index == max(index, 0)
    )
    points = curve.keyframe_points
    while len(points):
        points.remove(points[-1], fast=True)
    points.add(len(data))
    frames = [first + key[0] * length for key in data]
    for i, (point, key) in enumerate(zip(points, data)):
        point.co = frames[i], key[1] * scale
        point.interpolation = "BEZIER"
        point.handle_left_type = point.handle_right_type = "FREE"
    for i, point in enumerate(points):
        if i + 1 < len(data):
            span = frames[i + 1] - frames[i]
            out_slope, in_slope = seq.slopes(data, i)
            point.handle_right = (
                frames[i] + span / 3,
                (data[i][1] + out_slope / 3) * scale,
            )
            points[i + 1].handle_left = (
                frames[i + 1] - span / 3,
                (data[i + 1][1] - in_slope / 3) * scale,
            )
        else:
            point.handle_right = (point.co[0] + 1, point.co[1])
        if i == 0:
            point.handle_left = (point.co[0] - 1, point.co[1])
    curve.update()


def _curve_snapshot(obj, action):
    """The keys of every curve of an action, to tell later which were edited"""
    return {
        "%s[%d]"
        % (c.data_path, c.array_index): [
            round(v, 5)
            for p in c.keyframe_points
            for v in (*p.co, *p.handle_left, *p.handle_right)
        ]
        for c in fcurves(action, obj)
    }


def _read_curve(obj, action, path, index, first, length, scale):
    """ZCurve data from the keys of an action"""
    curve = next(
        (
            c
            for c in fcurves(action, obj)
            if c.data_path == path and c.array_index == max(index, 0)
        ),
        None,
    )
    if curve is None or not len(curve.keyframe_points):
        value = getattr(obj, path)[index] if index >= 0 else obj[path[2:-2]]
        return [[0, value / scale, 0, 0, 0, 0, 0, value / scale]]
    points = sorted(curve.keyframe_points, key=lambda p: p.co[0])
    keys = []
    for i, point in enumerate(points):
        t = (point.co[0] - first) / length if length > 0 else 0.0
        value = point.co[1] / scale
        if i + 1 < len(points):
            nxt = points[i + 1]
            span = nxt.co[0] - point.co[0]
            if point.interpolation == "CONSTANT":
                out_slope = in_slope = 0.0
            elif point.interpolation != "BEZIER":
                out_slope = in_slope = (nxt.co[1] - point.co[1]) / scale
            else:
                dx = max(point.handle_right[0] - point.co[0], 1e-6)
                out_slope = (point.handle_right[1] - point.co[1]) / dx * span / scale
                dx = max(nxt.co[0] - nxt.handle_left[0], 1e-6)
                in_slope = (nxt.co[1] - nxt.handle_left[1]) / dx * span / scale
        else:
            out_slope = in_slope = 0.0
        keys.append((min(max(t, 0.0), 1.0), value, out_slope, in_slope))
    return seq.from_keys(keys)


def list_sequences(path):
    try:
        return seq.Sequence.list(seq.load(path))
    except (OSError, ValueError, KeyError, AttributeError):
        return []


DRESS = "Glacier Actor"
MOVEMENTS = ("zmorphemebonesource", "zmorphemetrajectorysource", "zeulerangletrajectorysource")
MISSING = "in the resource folder"


def dress_actor(actor, character):
    """
    Make every bone of the character armature that the actor armature also has copy its
    transform, so a mesh rigged to the character plays the actor's animation. Bones the
    actor doesn't have (the face) follow their parents. Returns the number of bones.
    """
    bones = {b.name.lower(): b.name for b in actor.pose.bones}
    count = 0
    for bone in character.pose.bones:
        for constraint in [c for c in bone.constraints if c.name == DRESS]:
            bone.constraints.remove(constraint)
        name = bones.get(bone.name.lower())
        if name is None:
            continue
        constraint = bone.constraints.new("COPY_TRANSFORMS")
        constraint.name = DRESS
        constraint.target = actor
        constraint.subtarget = name
        count += 1
    return count


def _find_layer(layer, collection):
    if layer.collection == collection:
        return layer
    for child in layer.children:
        found = _find_layer(child, collection)
        if found is not None:
            return found
    return None


def _is_below(parent, collection):
    return any(c == collection or _is_below(c, collection) for c in parent.children)


def _show_collection(context, collection, show):
    """Shows or hides a sequence. A hidden one isn't in the view layer, so it takes no time to play"""
    layer = _find_layer(context.view_layer.layer_collection, collection) if collection else None
    if layer is not None and layer.exclude == show:
        layer.exclude = not show


def _shown(scene):
    """The state of the sequence in the timeline, or None"""
    index = scene.glacier_sequence_shown
    return scene.glacier_sequences[index] if 0 <= index < len(scene.glacier_sequences) else None


def _adopt(scene):
    """Scenes saved when a scene had one sequence only have its description, not its state"""
    if len(scene.glacier_sequences) or SEQUENCE not in scene.keys():
        return
    info = json.loads(scene[SEQUENCE])
    state = scene.glacier_sequences.add()
    name = info["id"]
    try:
        name = seq.entities_of(seq.load(info["path"]))[name].get("name", name)
    except (OSError, ValueError, KeyError):
        pass
    state.name = name
    state.info = scene[SEQUENCE]
    state.collection = bpy.data.collections.get(name)
    state.has_collection = state.collection is not None
    scene.glacier_sequence_shown = scene.glacier_sequence_index = 0


def store_shown(scene):
    """Keep the length and the markers of the timeline with the sequence they belong to"""
    _adopt(scene)
    state = _shown(scene)
    if state is None:
        return
    state.frame_end = scene.frame_end
    state.markers.clear()
    for marker in scene.timeline_markers:
        kept = state.markers.add()
        kept.name, kept.frame, kept.camera = marker.name, marker.frame, marker.camera


def _first_camera(scene):
    cuts = [m for m in scene.timeline_markers if m.camera is not None]
    return min(cuts, key=lambda m: m.frame).camera if cuts else None


def _load_timeline(scene, state):
    scene.timeline_markers.clear()
    if state is None:
        return
    info = json.loads(state.info)
    scene.render.fps = max(1, round(info["fps"]))
    scene.render.fps_base = scene.render.fps / info["fps"]
    scene.frame_start, scene.frame_end = info["first"], state.frame_end
    for kept in state.markers:
        marker = scene.timeline_markers.new(kept.name, frame=kept.frame)
        marker.camera = kept.camera


def show_sequence(context, index):
    """Put a sequence of the scene in the timeline (its frame rate, length, camera cuts and
    events), and hide the objects of the others"""
    from . import bl_npcs

    scene = context.scene
    if context.object is not None and context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    store_shown(scene)
    state = scene.glacier_sequences[index]
    info = json.loads(state.info)
    scene.glacier_sequence_shown = index
    if scene.glacier_sequence_index != index:
        scene.glacier_sequence_index = index
    scene[SEQUENCE] = state.info
    for other in scene.glacier_sequences:
        _show_collection(context, other.collection, other == state)
    bl_npcs.show_static(context, state.collection, _find_layer)
    _load_timeline(scene, state)
    scene.camera = _first_camera(scene) or scene.camera
    layer = (
        _find_layer(context.view_layer.layer_collection, state.collection)
        if state.collection
        else None
    )
    if layer is not None:
        context.view_layer.active_layer_collection = layer
    scene.frame_set(info["first"])


def _remove_collection(collection):
    for obj in list(collection.all_objects):
        bpy.data.objects.remove(obj)
    for child in list(collection.children):
        _remove_collection(child)
    bpy.data.collections.remove(collection)


def import_sequences(context, path, sequence_ids, folder, keep_lengths=True, npcs=True, operator=None):
    """
    Imports sequences of a file (all of them if sequence_ids is None), each in a collection
    of its own, and shows the first. With npcs, the people of a scene that NavKit extracted
    become its actors, instead of armatures without a mesh. Returns (names of the imported sequences, warnings).
    """
    document = seq.load(path)
    if sequence_ids is None:
        sequence_ids = [key for key, _ in seq.Sequence.list(document)]
        if not sequence_ids:
            raise SequenceError("There are no sequences (ZSequenceEntity) in this file")
    if any(i not in seq.entities_of(document) for i in sequence_ids):
        raise SequenceError("Select a sequence of the file")
    from . import bl_npcs

    scene = context.scene
    resources = bl_npcs.GameFiles(context, path, Resources(folder))
    wardrobe = bl_npcs.Wardrobe(operator, context, resources, document, npcs)
    if context.object is not None and context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    parent = scene.collection
    if len(sequence_ids) > 1:
        name = os.path.basename(path)
        for end in (".json", ".entity"):
            if name.lower().endswith(end):
                name = name[: -len(end)]
        parent = bpy.data.collections.new(name + " Sequences")
        scene.collection.children.link(parent)

    groups = [g for i in sequence_ids for g in seq.Sequence(document, i).all_groups()]
    animations = [
        item.resource
        for group in groups
        for item in group.all_items("zmorphemebonesource", "zmorphemetrajectorysource")
    ]
    wardrobe.prepare([g.target for g in groups if _moves(g)], animations)
    moving = {
        i: {bl_npcs.target_id(g.target) for g in seq.Sequence(document, i).all_groups() if _moves(g)}
        for i in sequence_ids
    }

    first, names, warnings, error = None, [], [], None
    for sequence_id in sequence_ids:
        sequence = seq.Sequence(document, sequence_id)
        store_shown(scene)
        if _shown(scene) is not None:
            _show_collection(context, _shown(scene).collection, False)
            scene.timeline_markers.clear()
        wardrobe.moving = moving[sequence_id]
        collection = bpy.data.collections.new(sequence.name)
        parent.children.link(collection)
        try:
            info, new_warnings = _build_sequence(
                context, path, document, sequence, resources, collection, keep_lengths, wardrobe
            )
        except (MjbaError, OSError, ValueError) as problem:
            # One broken sequence doesn't keep the others from being imported
            error = "%s: not imported, %s" % (sequence.name, problem)
            warnings.append(error)
            _remove_collection(collection)
            _load_timeline(scene, _shown(scene))
            continue
        if len(sequence_ids) > 1:
            new_warnings = ["%s: %s" % (sequence.name, w) for w in new_warnings]
        warnings += new_warnings
        # A sequence that is imported again takes the place of what was imported before
        index = next(
            (
                i
                for i, s in enumerate(scene.glacier_sequences)
                if _same_sequence(json.loads(s.info), info)
            ),
            len(scene.glacier_sequences),
        )
        if index == len(scene.glacier_sequences):
            scene.glacier_sequences.add()
        elif scene.glacier_sequences[index].collection is not None:
            for obj in scene.glacier_sequences[index].collection.all_objects:
                for track in obj.animation_data.nla_tracks if obj.animation_data else ():
                    for strip in track.strips:
                        if strip.action is not None and "glacier_strip" in strip.action.keys():
                            del strip.action["glacier_strip"]  # no longer exported
        state = scene.glacier_sequences[index]
        state.name = sequence.name
        state.collection, state.has_collection = collection, True
        state.info = json.dumps(info)
        scene.glacier_sequence_shown = index
        scene[SEQUENCE] = state.info
        names.append(sequence.name)
        if first is None:
            first = index
    if first is None:
        if parent != scene.collection:
            bpy.data.collections.remove(parent)
        if _shown(scene) is not None:
            _show_collection(context, _shown(scene).collection, True)
        raise SequenceError(error)
    show_sequence(context, first)
    if resources.problem and any(w.endswith(MISSING) for w in warnings):
        warnings.insert(0, "Files of the game could not be extracted. %s" % resources.problem)
    return names, warnings


def _moves(group):
    """Whether a group animates an entity's body or place, and not just a property of it"""
    return bool(group.all_items(*MOVEMENTS))


def _same_sequence(a, b):
    return a["id"] == b["id"] and os.path.normcase(a["path"]) == os.path.normcase(b["path"])


def _build_sequence(context, path, document, sequence, resources, collection, keep_lengths, wardrobe):
    """Makes the objects, strips and markers of a sequence. Returns (its description, warnings)"""
    warnings = []
    scene = context.scene

    # Frame rate of the animations, 30 if there are none
    fps = 30.0
    for group in sequence.all_groups():
        for item in group.all_items("zmorphemebonesource", "zmorphemetrajectorysource"):
            found = resources.find(item.resource, "MJBA")
            if found:
                fps = float(Mjba.load(found).fps)
                break
        else:
            continue
        break
    first = 1
    scene.render.fps = max(1, round(fps))
    scene.render.fps_base = scene.render.fps / fps
    scene.frame_start = first
    scene.frame_end = first + max(1, int(round(sequence.duration * fps)))

    def frame(seconds):
        return first + seconds * fps

    context.view_layer.active_layer_collection = _find_layer(
        context.view_layer.layer_collection, collection
    )
    origin = bpy.data.objects.new(sequence.name + " Origin", None)
    origin.empty_display_type = "ARROWS"
    origin.matrix_world = smatrix(sequence.origin)
    collection.objects.link(origin)

    cut_cameras = {
        seq.ref_key(seq.prop(i.entity, "m_pCamera")) for i in sequence.camera_cuts()
    }
    by_target = {}
    for group in sequence.all_groups():
        target = seq.ref_key(group.target)
        bone_items = group.all_items("zmorphemebonesource")
        motion_items = group.all_items("zmorphemetrajectorysource")
        euler_items = group.all_items("zeulerangletrajectorysource")
        fov_tracks = [
            t
            for t in group.tracks
            if t.kind == "zentitypropertytrack" and t.property_name == "m_fFovYDeg"
        ]
        is_camera = bool(fov_tracks) or target in cut_cameras
        obj, rig = None, None
        actor = wardrobe.get(group.target) if _moves(group) and not is_camera else None
        character = None  # what has the meshes of the actor: an armature, or an empty

        def place(obj, space):
            if space != "CSPACE_OBJECT_TO_WORLD":
                obj.parent = origin
            if obj == character:
                return  # it is in a collection with its meshes
            for c in obj.users_collection:
                if c != collection:
                    c.objects.unlink(obj)
            if collection not in obj.users_collection:
                collection.objects.link(obj)

        # Animations (MJBA): the bones, and the root motion that goes with them
        animated = bone_items or motion_items
        for item in animated:
            mjba_path = resources.find(item.resource, "MJBA")
            if mjba_path is None:
                warnings.append(
                    "%s: no %s.MJBA %s" % (group.name, item.resource, MISSING)
                )
                continue
            motion = (
                item
                if item.kind == "zmorphemetrajectorysource"
                else next(
                    (
                        m
                        for m in motion_items
                        if m.resource == item.resource
                        and abs(m.start - item.start) < 1e-3
                    ),
                    None,
                )
            )
            if item.kind == "zmorphemetrajectorysource" and any(
                b.resource == item.resource and abs(b.start - item.start) < 1e-3
                for b in bone_items
            ):
                continue  # imported with its bone item
            fov_item = next(
                (
                    i
                    for t in fov_tracks
                    for i in t.items
                    if i.kind == "zmorphemefovsource" and i.resource == item.resource
                ),
                None,
            )
            mrtr_path = resources.referenced(mjba_path, "MRTR")
            if not mrtr_path:
                try:
                    mrtr_path = bl_animation.find_rig(mjba_path, Mjba.load(mjba_path))
                except MjbaError:
                    mrtr_path = ""
            if not mrtr_path:
                warnings.append("%s: no MRTR for %s" % (group.name, item.resource))
                continue
            if obj is None and character is None and actor is not None:
                character, actor_warnings = wardrobe.dress(actor, collection)
                warnings += actor_warnings
                if character is None:
                    actor = None
                elif item.kind == "zmorphemebonesource" and wardrobe.fits(character, mrtr_path):
                    obj = character
            start = frame(item.start)
            is_new = obj is None
            obj, item_warnings = bl_animation.import_animation(
                context,
                obj,
                mjba_path,
                mrtr_path,
                keep_lengths,
                root_motion=motion is not None,
                first_frame=start,
                scene_settings=False,
                face_preview=obj is not None and obj == character and wardrobe.has_face(actor),
                atmd_path=resources.referenced(mjba_path, "ATMD") or "",
                in_sequence=True,
            )
            warnings += ["%s: %s" % (group.name, w) for w in item_warnings]
            obj.name = group.name
            action = obj.animation_data.action
            if character is not None and PLACE not in obj.keys():
                space = seq.prop((motion or item).entity, "m_eCoordinateSpace", "CSPACE_SEQUENCE_ORIGIN")
                matrix = actor.matrix
                if space != "CSPACE_OBJECT_TO_WORLD":
                    matrix = smatrix(sequence.origin).inverted() @ matrix
                obj.rotation_mode = "QUATERNION"
                _place_actor(obj, matrix, first, scene.frame_end)
                obj[PLACE] = True
                if is_new:
                    character.parent = obj
            action[ITEMS] = list(dict.fromkeys(i.id for i in (item, motion) if i))
            action["glacier_resource"] = item.resource
            end = start + item.duration * fps
            length = action["glacier_frames"] - 1
            _place_strip(obj, action, start, length, end)
            camera = find_camera(obj)
            if (
                camera is not None
                and camera.animation_data
                and camera.animation_data.action
            ):
                camera_action = camera.animation_data.action
                camera_action[ITEMS] = [fov_item.id] if fov_item else []
                _place_strip(camera, camera_action, start, length, end)
            place(
                obj,
                seq.prop(
                    (motion or item).entity,
                    "m_eCoordinateSpace",
                    "CSPACE_SEQUENCE_ORIGIN",
                ),
            )
        if obj is not None:
            rig = obj

        # Curves (Euler angle trajectories)
        if euler_items and obj is None:
            if actor is not None and character is None:
                character, actor_warnings = wardrobe.dress(actor, collection)
                warnings += actor_warnings
                obj = character
            if obj is not None:
                obj.name = group.name
            elif is_camera:
                obj = bpy.data.objects.new(group.name, bpy.data.cameras.new(group.name))
                obj.data.clip_start, obj.data.clip_end = 0.05, 5000
                setup_fov(obj)
            else:
                obj = bpy.data.objects.new(group.name, None)
                obj.empty_display_type = "ARROWS"
            if obj != character:
                collection.objects.link(obj)
            obj.rotation_mode = "XYZ"
            if character is not None:
                _place_actor(obj, actor.matrix, first, scene.frame_end)
        for item in euler_items:
            if rig is not None:
                warnings.append(
                    "%s: curves on an animated entity are left as they are" % group.name
                )
                break
            start, length = frame(item.start), item.duration * fps
            action = bl_animation.new_action(
                obj, "%s %s" % (group.name, item.entity.get("name", item.id))
            )
            for (data_path, index), name in zip(EULER_PATHS, EULER):
                scale = _scale(data_path)
                data = (seq.prop(item.entity, name) or {}).get("data") or [
                    [0, 0, 0, 0, 0, 0, 0, 0]
                ]
                _key_curve(
                    obj, data_path, index, data, start, length, scale, "Trajectory"
                )
            action[ITEMS] = [item.id]
            action["glacier_euler"] = item.id
            action["glacier_keys"] = json.dumps(_curve_snapshot(obj, action))
            _place_strip(obj, action, start, length)
            # The game moves an entity by curves in the world, whatever their coordinate space says.
            place(obj, "CSPACE_OBJECT_TO_WORLD")

        # Field of view curves of cameras
        camera = (
            obj
            if obj is not None and obj.type == "CAMERA"
            else (
                find_camera(obj) if obj is not None and obj.type == "ARMATURE" else None
            )
        )
        for track in fov_tracks:
            for item in track.items:
                if item.kind != "zfloatcurvesource" or camera is None:
                    continue
                start, length = frame(item.start), item.duration * fps
                action = bl_animation.new_action(camera, "%s FoV" % group.name)
                data = (seq.prop(item.entity, "m_curve") or {}).get("data") or [
                    [0, 45, 0, 0, 0, 0, 0, 45]
                ]
                camera[FOV] = float(data[0][1])
                _key_curve(
                    camera, '["%s"]' % FOV, -1, data, start, length, 1.0, "Field of View"
                )
                action[ITEMS] = [item.id]
                action["glacier_fov_curve"] = item.id
                action["glacier_keys"] = json.dumps(_curve_snapshot(camera, action))
                _place_strip(camera, action, start, length)

        if obj is None and is_camera:
            # A camera without animation, placed where the scene has it
            obj = bpy.data.objects.new(group.name, bpy.data.cameras.new(group.name))
            setup_fov(obj)
            collection.objects.link(obj)
            entity = (
                seq.entities_of(document).get(group.target)
                if isinstance(group.target, str)
                else None
            )
            if entity:
                obj.matrix_world = smatrix(seq.prop(entity, "m_mTransform"))
                setup_fov(obj, seq.prop(entity, "m_fFovYDeg", 45.0))
        if obj is None:
            obj = bpy.data.objects.new(group.name, None)
            collection.objects.link(obj)
        obj[TARGET] = json.dumps(group.target)
        obj[GROUP] = group.id
        camera = find_camera(obj) if obj.type == "ARMATURE" else None
        if camera is not None:
            camera.name = group.name + " Camera"
            camera[TARGET] = obj[TARGET]  # what camera cuts refer to
        by_target[target] = camera or obj

    # Cameras that are cut to but not animated by the sequence
    for ref in cut_cameras:
        if ref in by_target:
            continue
        reference = json.loads(ref) if ref and ref.startswith("{") else ref
        entity = (
            seq.entities_of(document).get(reference) if isinstance(reference, str) else None
        )
        name = (
            (entity or {}).get("name")
            or (reference.get("exposedEntity") if isinstance(reference, dict) else None)
            or "Camera"
        )
        obj = bpy.data.objects.new(name, bpy.data.cameras.new(name))
        setup_fov(obj, seq.prop(entity, "m_fFovYDeg", 45.0) if entity else 45.0)
        if entity:
            obj.matrix_world = smatrix(seq.prop(entity, "m_mTransform"))
        else:
            warnings.append("Camera %s is in another file, place it by hand" % name)
        collection.objects.link(obj)
        obj[TARGET] = json.dumps(reference)
        by_target[ref] = obj

    # Camera cuts: timeline markers that switch the active camera
    cuts = []
    for item in sequence.camera_cuts():
        camera = by_target.get(seq.ref_key(seq.prop(item.entity, "m_pCamera")))
        marker = scene.timeline_markers.new(
            "Cut %s" % (camera.name if camera else "?"),
            frame=int(round(frame(item.start))),
        )
        marker.camera = camera
        cuts.append([item.id, marker.frame])
    events = []
    for item in sequence.event_items():
        marker = scene.timeline_markers.new(
            "Event %s" % item.entity.get("name", item.id),
            frame=int(round(frame(item.start))),
        )
        events.append([item.id, marker.name, marker.frame])
    info = {
        "path": os.path.abspath(path),
        "id": sequence.id,
        "fps": fps,
        "first": first,
        "cuts": cuts,
        "events": events,
        "end": scene.frame_end,
    }
    return info, warnings


def _time(frame_value, info):
    return (frame_value - info["first"]) / info["fps"]


def export_sequence(context, path):
    """Write the timing, curves and camera cuts of the sequences of the file that the shown
    sequence is from back to it. Returns the number of changes"""
    scene = context.scene
    if SEQUENCE not in scene.keys():
        raise SequenceError("Import a sequence first")
    store_shown(scene)
    source = json.loads(scene[SEQUENCE])["path"]
    document = seq.load(source)
    pretty = seq.is_pretty(source)

    strips = []
    for obj in scene.objects:
        if obj.animation_data is None:
            continue
        for track in obj.animation_data.nla_tracks:
            for strip in track.strips:
                if strip.action is not None and strip.action.get("glacier_strip") is not None:
                    strips.append((obj, strip))
    changed = 0
    for state in scene.glacier_sequences:
        info = json.loads(state.info)
        if os.path.normcase(info["path"]) != os.path.normcase(source):
            continue
        if state.has_collection and not _is_below(scene.collection, state.collection):
            continue  # deleted in Blender: it stays in the file as it was
        changed += _export_sequence(document, state, info, strips)
    seq.save(document, path, pretty)
    return changed


def _export_sequence(document, state, info, strips):
    if info["id"] not in seq.entities_of(document):
        raise SequenceError('"%s" is no longer in the file it was imported from' % state.name)
    sequence = seq.Sequence(document, info["id"])
    fps = info["fps"]
    items = {}
    for group in sequence.all_groups():
        for track in group.tracks:
            for item in track.items:
                items[item.id] = (item, track)
    changed = 0

    if state.frame_end != info["end"]:
        sequence.set_duration(_time(state.frame_end, info))
        changed += 1

    for obj, strip in strips:
        action = strip.action
        ids = [i for i in map(str, action.get(ITEMS, [])) if i in items]
        if not ids:
            continue
        imported = action["glacier_strip"]
        old_length = imported[1] - imported[0]
        new_length = strip.frame_end - strip.frame_start
        moved = abs(strip.frame_start - imported[0]) > 1e-4
        resized = abs(new_length - old_length) > 1e-4
        snapshot = _curve_snapshot(obj, action)
        old_snapshot = json.loads(action.get("glacier_keys", "{}"))
        # Times of the keys, 0..1 of the strip
        first = strip.action_frame_start
        span = strip.action_frame_end - strip.action_frame_start

        def edited(data_path, index):
            key = "%s[%d]" % (data_path, index)
            return resized or snapshot.get(key) != old_snapshot.get(key)

        for item_id in ids:
            item = items[item_id][0]
            if moved or resized:
                item.set_time(
                    item.start + (strip.frame_start - imported[0]) / fps,
                    item.duration + (new_length - old_length) / fps,
                )
                changed += 1
            if action.get("glacier_euler") == item_id:
                for (data_path, index), name in zip(EULER_PATHS, EULER):
                    if not edited(data_path, index):
                        continue
                    scale = _scale(data_path)
                    curve = _read_curve(
                        obj, action, data_path, index, first, span, scale
                    )
                    seq.set_prop(item.entity, name, {"data": curve}, "ZCurve")
                    changed += 1
            fov_path = '["%s"]' % FOV
            if action.get("glacier_fov_curve") == item_id and edited(fov_path, 0):
                curve = _read_curve(obj, action, fov_path, -1, first, span, 1.0)
                seq.set_prop(item.entity, "m_curve", {"data": curve}, "ZCurve")
                changed += 1

    # Camera cuts
    markers = sorted(
        [m for m in state.markers if m.camera is not None], key=lambda m: m.frame
    )
    old = [(i, f) for i, f in info.get("cuts", [])]
    now = [(None, m.frame, m.camera) for m in markers]
    same = (
        len(old) == len(now)
        and all(o[1] == n[1] for o, n in zip(old, now))
        and all(
            seq.ref_key(seq.prop(sequence.entities[o[0]], "m_pCamera"))
            == seq.ref_key(json.loads(n[2].get(TARGET, "null")))
            for o, n in zip(old, now)
            if o[0] in sequence.entities
        )
    )
    if not same and markers:
        cuts = []
        for n, marker in enumerate(markers):
            target = marker.camera.get(TARGET) or (
                marker.camera.parent.get(TARGET) if marker.camera.parent else None
            )
            if target is None:
                raise SequenceError(
                    'Camera "%s" isn\'t an entity of the sequence' % marker.camera.name
                )
            end = markers[n + 1].frame if n + 1 < len(markers) else state.frame_end
            cuts.append(
                (
                    _time(marker.frame, info),
                    (end - marker.frame) / fps,
                    json.loads(target),
                )
            )
        sequence.set_camera_cuts(cuts)
        changed += 1

    # Events
    for item_id, name, frame_value in info.get("events", []):
        marker = state.markers.get(name)
        if (
            marker is not None
            and marker.frame != frame_value
            and item_id in sequence.entities
        ):
            item = seq.Item(item_id, sequence.entities[item_id])
            item.set_time(_time(marker.frame, info), item.duration)
            changed += 1
    return changed


ACTOR_TARGET = "glacier_actor_target"  # the entity an armature plays in a new sequence
ACTOR_RETURN = "glacier_actor_return"  # whether it goes back to where it was afterwards


def _world_curves(obj, scene, first, length):
    """ZCurves of where obj is in the world at every frame of the scene range, straight from one frame to the next"""
    frame = scene.frame_current
    values = []
    euler = None
    try:
        for f in range(first, first + length + 1):
            scene.frame_set(f)
            matrix = obj.matrix_world
            euler = matrix.to_euler("XYZ", euler) if euler is not None else matrix.to_euler("XYZ")
            values.append(list(matrix.translation) + [a / ROTATION_SCALE for a in euler])
    finally:
        scene.frame_set(frame)
    curves = {}
    for channel, name in enumerate(EULER):
        keys = []
        for i, row in enumerate(values):
            slope = values[i + 1][channel] - row[channel] if i + 1 < len(values) else 0.0
            keys.append((i / length, row[channel], slope, slope))
        if all(abs(key[1] - keys[0][1]) < 1e-5 for key in keys):
            keys = [(0.0, keys[0][1], 0.0, 0.0)]
        curves[name] = seq.from_keys(keys)
    return curves


def _object_curves(obj, first, length, origin, scene=None):
    """ZCurves of the location (meters) and rotation (degrees) of obj over the scene range, in the world: the game
    leaves the sequence's origin out of curves. Keys relative to an origin that is not where the world's is are
    turned into the world's: as they are when the origin is turned only about Z, else at every frame."""
    action = obj.animation_data.action if obj.animation_data else None
    if obj.rotation_mode != "XYZ":
        raise SequenceError(
            '"%s": set its rotation mode to XYZ Euler, the way sequences store rotations'
            % obj.name
        )
    curves = {}
    for (data_path, index), name in zip(EULER_PATHS, EULER):
        scale = _scale(data_path)
        if action is None:
            value = getattr(obj, data_path)[index] / scale
            curves[name] = [[0, value, 0, 0, 0, 0, 0, value]]
        else:
            curves[name] = _read_curve(obj, action, data_path, index, first, length, scale)
    if obj.parent != origin:
        raise SequenceError(
            '"%s": parent it to "%s", so its keys are relative to where the sequence plays'
            % (obj.name, origin.name if origin else "nothing")
        )
    if obj.parent is not None and any(
        abs(obj.matrix_parent_inverse[i][j] - (i == j)) > 1e-5 for i in range(4) for j in range(4)
    ):
        raise SequenceError(
            '"%s": parent it with Object (Without Inverse), so its location is relative to '
            "the origin" % obj.name
        )
    if origin is None or _is_identity(origin.matrix_world):
        return curves
    return _turned_curves(curves, origin.matrix_world) or (
        _world_curves(obj, scene, first, length) if scene is not None else curves
    )


def _turned_curves(curves, origin):
    """The curves, relative to an origin turned only about Z, in the world, with their keys as they are; None when
    the origin is turned otherwise, or the X and Y curves have keys at different times"""
    euler = origin.to_euler("XYZ")
    if abs(euler.x) > 1e-6 or abs(euler.y) > 1e-6 or abs(origin.to_scale().length - 3 ** 0.5) > 1e-5:
        return None
    x, y = curves["m_CurveX"], curves["m_CurveY"]
    if [k[0] for k in x] != [k[0] for k in y]:
        return None
    c, s = math.cos(euler.z), math.sin(euler.z)
    t = origin.translation

    def combine(a, wa, b=None, wb=0.0, offset=0.0):
        # A key is [time, value, c5, c4, c3, c2, c1, c0]: all but the time is linear in the curve, and an offset
        # adds to the value and c0.
        keys = []
        for i, ka in enumerate(a):
            kb = b[i] if b is not None else [0.0] * len(ka)
            key = [ka[0]] + [wa * va + wb * vb for va, vb in zip(ka[1:], kb[1:])]
            key[1] += offset
            key[7] += offset
            keys.append(key)
        return keys

    turned = dict(curves)
    turned["m_CurveX"] = combine(x, c, y, -s, t.x)
    turned["m_CurveY"] = combine(x, s, y, c, t.y)
    turned["m_CurveZ"] = combine(curves["m_CurveZ"], 1.0, offset=t.z)
    turned["m_CurveRotZ"] = combine(curves["m_CurveRotZ"], 1.0, offset=euler.z / ROTATION_SCALE)
    return turned


def _is_identity(matrix):
    return all(abs(matrix[i][j] - (i == j)) < 1e-6 for i in range(4) for j in range(4))


def _actor_strip(obj):
    """The NLA strip an actor of a new sequence plays, or None when its action is not in the NLA"""
    data = obj.animation_data
    if data is None or data.action is not None and not data.use_tweak_mode:
        return None
    strips = [s for t in data.nla_tracks if not t.mute for s in t.strips
              if s.action and not s.mute and PLACE not in s.action.keys()]
    return min(strips, key=lambda s: s.frame_start) if strips else None


def _animation_hash(obj):
    """The runtime ID of the animation last imported on obj, from its file name"""
    strip = _actor_strip(obj)
    action = strip.action if strip else obj.animation_data.action if obj.animation_data else None
    for value in (action.get("glacier_mjba") if action else None, obj.get("glacier_mjba")):
        name = os.path.basename(str(value or "")).split(".")[0].upper()
        if len(name) == 16 and all(c in "0123456789ABCDEF" for c in name):
            return name
    return None


def _entity_reference(text):
    text = (text or "").strip()
    if not text:
        return None
    if text.startswith("{"):
        return json.loads(text)
    return text


def new_sequence(context, path, name, collection=None, letterbox_fade=0.0):
    """
    Writes a new sequence named name to path (added to it, or a new .entity.json): every
    camera of the collection becomes a camera moved by curves, every armature with an
    imported animation and an actor entity plays it, and every timeline marker bound to a
    camera is a camera cut. An actor plays for as long as its NLA strip, or the whole
    sequence without one, and stands where its empty is if it is parented to one other
    than the origin. letterbox_fade: the seconds the letterbox takes to fade out at the
    end. Returns (sequence id, warnings).
    """
    scene = context.scene
    collection = collection or context.collection
    objects = list(collection.all_objects)
    fps = scene.render.fps / scene.render.fps_base
    first, last = scene.frame_start, scene.frame_end
    length = max(1, last - first)
    duration = length / fps
    origin = next(
        (o for o in objects if o.type == "EMPTY" and o.name.endswith(" Origin")), None
    )
    origin_transform = None
    if origin is not None:
        rotation = [a / ROTATION_SCALE for a in origin.matrix_world.to_euler("XYZ")]
        origin_transform = seq.transform(rotation, origin.matrix_world.translation)

    if os.path.isfile(path):
        document = seq.load(path)
        pretty = seq.is_pretty(path)
    else:
        document = seq.new_document(name)
        pretty = True
    builder = seq.SequenceBuilder(
        document, name, duration, origin_transform, letterbox_fade=letterbox_fade
    )
    warnings = []

    def actor_space(obj):
        # An actor parented to the origin moves with its keys from there; any other plays
        # where it stands in the game
        if origin is not None and obj.parent == origin:
            return "CSPACE_SEQUENCE_ORIGIN"
        return "CSPACE_CHARACTER_RELATIVE"

    cameras = {}
    for obj in objects:
        if obj.type != "CAMERA" or (obj.parent is not None and obj.parent.type == "ARMATURE"):
            continue
        if FOV not in obj.keys():
            setup_fov(obj, math.degrees(obj.data.angle_y))
        action = obj.animation_data.action if obj.animation_data else None
        if action is not None:
            fov = _read_curve(obj, action, '["%s"]' % FOV, -1, first, length, 1.0)
        else:
            fov = [[0, obj[FOV], 0, 0, 0, 0, 0, obj[FOV]]]
        curves = _object_curves(obj, first, length, origin, scene)
        cameras[obj.name] = builder.add_camera(obj.name, curves, fov, space="CSPACE_OBJECT_TO_WORLD")

    for obj in objects:
        if obj.type != "ARMATURE":
            continue
        target = _entity_reference(obj.get(ACTOR_TARGET))
        resource = _animation_hash(obj)
        if target is None:
            continue
        if not resource:
            warnings.append(
                '"%s": import its animation from an MJBA named by its hash (like '
                "00908BF8682B6AB3.MJBA), so the sequence knows which animation to play" % obj.name
            )
            continue
        strip = _actor_strip(obj)
        start, end = first, last
        if strip is not None:
            start = max(first, int(round(strip.frame_start)))
            end = min(last, int(round(strip.frame_end)))
            if end <= start:
                warnings.append('"%s": its strip is outside the scene\'s frame range' % obj.name)
                continue
        # An empty of its own is the mark an actor is moved to
        mark = obj.parent is not None and obj.parent.type == "EMPTY" and obj.parent != origin
        builder.add_actor(
            obj.name,
            target,
            resource,
            True,
            actor_space(obj),
            (start - first) / fps,
            (end - start) / fps,
            _world_curves(obj, scene, start, end - start) if mark else None,
            bool(obj.get(ACTOR_RETURN)),
        )

    cuts = [
        ((m.frame - first) / fps, cameras[m.camera.name])
        for m in scene.timeline_markers
        if m.camera is not None and m.camera.name in cameras
    ]
    if not cuts and cameras:
        cuts = [(0.0, next(iter(cameras.values())))]
        warnings.append("No camera markers: the first camera is shown the whole time")
    builder.set_camera_cuts(cuts)
    if not cameras:
        warnings.append("The collection has no cameras")
    seq.save(document, path, pretty)
    return builder.id, warnings
