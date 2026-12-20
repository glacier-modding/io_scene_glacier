"""Applies MJBA animations to armatures, and turns armature animations into MJBAs"""

import glob
import math
import os
import struct

import bpy
import numpy as np
from mathutils import Matrix

from .. import io_binary
from ..file_mrtr.format import MorphemeRig
from .format import Mjba, MjbaError
from .pose import ArmatureMap, Rig, build_mjba, continuous, decode_local, matrix_to_quat

FOV = "glacier_fov"  # field of view of armatures without a camera
FACE = "face_"  # prefix of the facial animation weights (custom properties)
FACE_CHANNELS = "glacier_face_channels"


def fcurves(action, obj=None):
    """The F-curves of an action, also with the layered actions of Blender 4.4+"""
    if hasattr(action, "fcurves"):
        return action.fcurves
    slot = None
    if obj is not None and obj.animation_data and obj.animation_data.action == action:
        slot = obj.animation_data.action_slot
    if slot is None:  # an action in a NLA strip
        slot = action.slots[0] if len(action.slots) else None
    if slot is None:
        return []
    for layer in action.layers:
        for strip in layer.strips:
            bag = strip.channelbag(slot)
            if bag is not None:
                return bag.fcurves
    return []


def set_keys(target, path, frames, values, group, linear=False):
    """
    Key a property ([frame] or [frame, component]) in one go, which is much faster
    than a keyframe_insert for every frame.
    """
    owner = target.id_data
    values = np.asarray(values, float)
    if values.ndim == 1:
        values = values[:, None]
    for index in range(values.shape[1]):
        target.keyframe_insert(
            data_path=path, index=index if values.shape[1] > 1 else -1,
            frame=frames[0], group=group,
        )
    full_path = target.path_from_id(path) if target != owner else path
    curves = [
        c for c in fcurves(owner.animation_data.action, owner) if c.data_path == full_path
    ]
    for curve in curves:
        column = values[:, curve.array_index if values.shape[1] > 1 else 0]
        # One key is enough for something that doesn't move
        count = 1 if np.ptp(column) < 1e-6 else len(column)
        points = curve.keyframe_points
        while len(points) > 1:
            points.remove(points[-1], fast=True)
        points.add(count - len(points))
        co = np.empty(2 * count)
        co[0::2], co[1::2] = np.asarray(frames[:count], float), column[:count]
        points.foreach_set("co", co)
        points.foreach_set("handle_left", co)
        points.foreach_set("handle_right", co)
        for point in points:
            point.handle_left_type = point.handle_right_type = "AUTO_CLAMPED"
            if linear:
                point.interpolation = "LINEAR"
        curve.update()


def read_rig(path):
    mrtr = MorphemeRig()
    try:
        with open(path, "rb") as f:
            mrtr.read(io_binary.BinaryReader(f))
    except (struct.error, IndexError, ValueError, OverflowError) as error:
        raise MjbaError('"%s" is not a supported MRTR (%s)' % (path, error))
    return mrtr


def load_rig(path, mjba=None):
    """
    The skeleton of a MRTR. A compressed Absolution animation (QSA) is decompressed
    with it, since that needs the rest pose of the rig.
    """
    mrtr = read_rig(path)
    rig = Rig(
        mrtr.bone_name_map.data,
        mrtr.hierarchy.bone_parents,
        mrtr.quaternions.bone_quaternions,
        mrtr.positions.bone_positions,
    )
    if mjba is not None and getattr(mjba, "needs_rig", False):
        if len(rig.names) != mjba.rig_bone_count:
            raise MjbaError(
                "The MJBA was made for a rig with %d bones, but the MRTR has %d"
                % (mjba.rig_bone_count, len(rig.names))
            )
        mjba.use_rig(np.array(mrtr.quaternions.bone_quaternions), rig.parents)
    return rig


def find_rig(mjba_path, mjba):
    """
    Look for the MRTR of a MJBA in its folder, and in the MRTR folder next to it (this is
    how RPKG Tool extracts files).
    """
    folder = os.path.dirname(os.path.abspath(mjba_path))
    candidates = {}  # the same file can match both patterns on Windows
    for path in (folder, os.path.join(os.path.dirname(folder), "MRTR")):
        for extension in ("mrtr", "MRTR"):
            pattern = os.path.join(glob.escape(path), "*." + extension)
            candidates.update((os.path.normcase(p), p) for p in glob.glob(pattern))

    # The meta file lists the hash of the MRTR that the animation needs
    meta = b""
    for extension in (".meta", ".meta.json", ".meta.JSON"):
        if os.path.isfile(mjba_path + extension):
            with open(mjba_path + extension, "rb") as f:
                meta += f.read().upper() if "json" in extension.lower() else f.read()
    for path in sorted(candidates.values()):
        name = os.path.basename(path).split(".")[0].upper()
        try:
            packed = struct.pack("<Q", int(name, 16))
        except (ValueError, struct.error):
            continue
        if len(name) == 16 and (name.encode() in meta or packed in meta):
            return path

    fitting = []
    for path in sorted(candidates.values()):
        try:
            bones = len(read_rig(path).hierarchy.bone_parents)
        except (MjbaError, OSError):
            continue
        if bones == mjba.rig_bone_count:
            fitting.append(path)
    if len(fitting) == 1:
        return fitting[0]
    raise MjbaError(
        "Found %s MRTR for this animation (a rig with %d bones), select it in "
        "the Glacier tab of the 3D viewport's sidebar"
        % ("more than one" if fitting else "no", mjba.rig_bone_count)
    )


def map_armature(obj, rig, mjba, keep_lengths):
    bones, pending = [], [b for b in obj.data.bones if b.parent is None]
    while pending:
        bone = pending.pop(0)
        bones.append(bone)
        pending += bone.children
    names = [b.name for b in bones]
    parents = [names.index(b.parent.name) if b.parent else -1 for b in bones]
    rest = np.array([[list(row) for row in b.matrix_local] for b in bones])
    result = ArmatureMap(rig, mjba, names, parents, rest, keep_lengths)
    if not result.bone_to_rig:
        raise MjbaError(
            '"%s" has none of the bones that are used in this animation' % obj.name
        )
    return names, result


def _insert_keys(target, matrices, first_frame, group):
    rotations = continuous(matrix_to_quat(matrices[:, :3, :3]), np.array([0, 0, 0, 1.0]))
    frames = np.arange(len(matrices)) + first_frame
    target.rotation_mode = "QUATERNION"
    set_keys(target, "location", frames, matrices[:, :3, 3], group)
    set_keys(target, "rotation_quaternion", frames, rotations[:, [3, 0, 1, 2]], group)


def new_action(owner, name):
    action = bpy.data.actions.new(name)
    action.use_fake_user = True
    if owner.animation_data is None:
        owner.animation_data_create()
    owner.animation_data.action = action
    if hasattr(owner.animation_data, "action_slot") and action.slots:
        owner.animation_data.action_slot = action.slots[0]
    return action


def face_channels(obj):
    """The facial animation weights of an armature, in the order they are saved"""
    names = [str(n) for n in obj.get(FACE_CHANNELS, [])]
    extra = sorted(
        k[len(FACE) :] for k in obj.keys()
        if k.startswith(FACE) and isinstance(obj[k], (int, float))
    )
    names = [n for n in names if FACE + n in obj.keys()]
    return names + [n for n in extra if n not in names]


def import_animation(
    context, obj, mjba_path, mrtr_path="", keep_lengths=True, root_motion=True,
    first_frame=1, scene_settings=True, face_preview=True,
):
    """
    Returns (armature, list of warnings). Without an armature (obj None), one is made
    from the rig.
    """
    mjba = Mjba.load(mjba_path)
    mrtr_path = mrtr_path or find_rig(mjba_path, mjba)
    rig = load_rig(mrtr_path, mjba)
    if obj is None:
        name = os.path.basename(mrtr_path).split(".")[0]
        obj = build_armature(context, rig, name)
    names, armature_map = map_armature(obj, rig, mjba, keep_lengths)
    action_name = os.path.basename(mjba_path).split(".")[0]
    action = new_action(obj, action_name)

    for bone in obj.pose.bones:
        bone.matrix_basis = Matrix()
    scene = context.scene
    if scene_settings:
        # Blender's frame rate is fps / fps_base, some frame rates aren't whole (29.97)
        scene.render.fps = max(1, round(mjba.fps))
        scene.render.fps_base = scene.render.fps / mjba.fps
        scene.frame_start = first_frame
        scene.frame_end = first_frame + mjba.frame_count - 1

    for bone, basis in armature_map.to_armature(decode_local(mjba)).items():
        name = names[bone]
        _insert_keys(obj.pose.bones[name], basis, first_frame, name)

    # Bone scale (rarely used, NPC scaling)
    if mjba.scales.size:
        frames = np.arange(len(mjba.scales)) + first_frame
        for bone, values in armature_map.scales_to_armature(mjba.scales).items():
            if np.abs(values - 1).max() > 1e-6:
                set_keys(obj.pose.bones[names[bone]], "scale", frames, values, names[bone])

    # Camera animations are placed in the scene by the matrix of the MJBA
    camera_take = len(mjba.curve) > 0
    transform = getattr(mjba, "transform", None)  # Absolution animations have none
    origin = armature_map.origin(transform) if camera_take and transform else None
    if root_motion:
        # Root motion moves the armature object, meshes only follow it as children
        for mesh in context.scene.objects:
            uses_armature = any(
                m.type == "ARMATURE" and m.object == obj for m in mesh.modifiers
            )
            if uses_armature and mesh.parent is None:
                mesh.parent = obj
                mesh.matrix_parent_inverse = obj.matrix_world.inverted()
        matrices = armature_map.trajectory_to_object(mjba.trajectory, origin)
        _insert_keys(obj, matrices, first_frame, "Root Motion")

    # Camera animations have a field of view (vertical, in degrees) for every frame,
    # it becomes the lens of a camera that follows the camera bone
    if FOV in obj.keys():
        del obj[FOV]
    camera = None
    if camera_take:
        camera = attach_camera(context, obj, armature_map, names)
        frames = np.arange(len(mjba.curve)) + first_frame
        if camera is not None:
            new_action(camera, action_name + " Camera")
            camera[FOV] = float(mjba.curve[0])
            set_keys(camera, '["%s"]' % FOV, frames, mjba.curve, "Field of View")
        else:
            obj[FOV] = float(mjba.curve[0])
            if hasattr(obj, "id_properties_ui"):  # Blender 3.0 and later
                obj.id_properties_ui(FOV).update(
                    description="Field of view in degrees, exported with the animation"
                )
            set_keys(obj, '["%s"]' % FOV, frames, mjba.curve, "Field of View")

    # Facial animation: a weight for every face pose, custom properties of the armature
    for key in [k for k in obj.keys() if k.startswith(FACE)]:
        del obj[key]
    face = getattr(mjba, "face", None)  # Absolution animations have none
    if face is not None and len(face.names):
        frames = np.arange(face.frame_count) + first_frame
        for c, pose in enumerate(face.names):
            obj[FACE + pose] = float(face.weights[0, c])
            set_keys(obj, '["%s%s"]' % (FACE, pose), frames, face.weights[:, c],
                     "Face", linear=True)
        obj[FACE_CHANNELS] = list(face.names)
    elif FACE_CHANNELS in obj.keys():
        del obj[FACE_CHANNELS]
    scene.frame_set(int(round(first_frame)))

    # These are the defaults when exporting
    obj["glacier_mjba"] = os.path.abspath(mjba_path)
    obj["glacier_mrtr"] = os.path.abspath(mrtr_path)
    obj["glacier_keep_lengths"] = keep_lengths
    obj["glacier_root_motion"] = root_motion
    action["glacier_mjba"] = os.path.abspath(mjba_path)
    action["glacier_first_frame"] = first_frame
    action["glacier_frames"] = mjba.frame_count

    warnings = []
    if armature_map.poor_matches:
        warnings.append(
            "The rest pose of these bones doesn't fit the rig, they may be rotated "
            "wrong: " + ", ".join(armature_map.poor_matches)
        )
    atmd_index = getattr(mjba, "atmd_index", -1)
    atmd_path = find_dependency(mjba_path, "ATMD") if atmd_index >= 0 else None
    if atmd_path:
        from . import bl_events

        try:
            bl_events.import_events(action, atmd_path, first_frame, mjba.frame_count)
        except (OSError, ValueError) as error:
            warnings.append("Couldn't read the events: %s" % error)
    if face_preview and face is not None and len(face.names):
        from . import bl_face

        try:
            bl_face.preview(context, obj)
        except (MjbaError, OSError) as error:
            warnings.append("No face preview: %s" % error)
    return obj, warnings


def export_animation(
    context, obj, filepath, original_path, mrtr_path="", keep_lengths=True,
    root_motion=True, action_range=False,
):
    mjba = Mjba.load(original_path)
    mrtr_path = mrtr_path or find_rig(original_path, mjba)
    rig = load_rig(mrtr_path, mjba)
    names, armature_map = map_armature(obj, rig, mjba, keep_lengths)

    scene = context.scene
    fps = scene.render.fps / scene.render.fps_base
    absolution = hasattr(mjba, "source_type")
    if not absolution:
        if abs(fps - round(fps)) > 1e-3:
            raise MjbaError("The frame rate has to be a whole number, it is %.3f" % fps)
        fps = round(fps)

    pose, matrices, fov = [], [], []
    current = scene.frame_current
    try:
        for frame in range(scene.frame_start, scene.frame_end + 1):
            scene.frame_set(frame)
            evaluated = obj.evaluated_get(context.evaluated_depsgraph_get())
            bones = evaluated.pose.bones
            pose.append([[list(row) for row in bones[n].matrix] for n in names])
            matrices.append([list(row) for row in evaluated.matrix_basis])
            if FOV in obj.keys():
                fov.append(float(obj[FOV]))
    finally:
        scene.frame_set(current)

    # A broken transform would end up in the shared position scale and ruin every bone
    pose, matrices = np.array(pose), np.array(matrices)
    broken = ~np.isfinite(pose).all(axis=(2, 3))
    if broken.any() or not np.isfinite(matrices).all():
        frame = int(np.argmax(broken.any(axis=1))) if broken.any() else 0
        bones = [names[i] for i in np.flatnonzero(broken.any(axis=0))] or [obj.name]
        raise MjbaError(
            "Can't export: invalid transform (NaN or infinite) on %s, first at frame %d"
            % (", ".join(bones[:8]), first + frame)
        )

    scales = np.array(scales)
    scales = {b: scales[:, b] for b in armature_map.bone_to_rig}
    face_data = (channels, face) if channels else None
    transform = getattr(mjba, "transform", None)
    origin = armature_map.origin(transform) if len(mjba.curve) and transform else None
    build_mjba(
        mjba,
        armature_map,
        pose,
        matrices if root_motion else None,
        fps,
        fov or None,
        scales,
        face_data,
        origin,
    )
    mjba.save(filepath)
    return mjba.frame_count
