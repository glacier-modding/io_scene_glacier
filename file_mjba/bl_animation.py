"""Applies MJBA animations to armatures, and turns armature animations into MJBAs"""

import glob
import os
import struct

import bpy
import numpy as np
from mathutils import Matrix

from .. import io_binary
from ..file_mrtr.format import MorphemeRig
from .format import Mjba, MjbaError
from .pose import ArmatureMap, Rig, build_mjba, continuous, decode_local, matrix_to_quat

FOV = "glacier_fov"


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
    channels = {
        "location": matrices[:, :3, 3],
        "rotation_quaternion": rotations[:, [3, 0, 1, 2]],
    }
    target.rotation_mode = "QUATERNION"
    for path, values in channels.items():
        # One key is enough for something that doesn't move
        count = 1 if np.ptp(values, axis=0).max() < 1e-6 else len(values)
        for i in range(count):
            setattr(target, path, values[i].tolist())
            target.keyframe_insert(data_path=path, frame=first_frame + i, group=group)


def import_animation(
    context, obj, mjba_path, mrtr_path="", keep_lengths=True, root_motion=True
):
    """Returns a list of warnings"""
    mjba = Mjba.load(mjba_path)
    mrtr_path = mrtr_path or find_rig(mjba_path, mjba)
    rig = load_rig(mrtr_path, mjba)
    names, armature_map = map_armature(obj, rig, mjba, keep_lengths)

    action = bpy.data.actions.new(os.path.basename(mjba_path).split(".")[0])
    action.use_fake_user = True
    if obj.animation_data is None:
        obj.animation_data_create()
    obj.animation_data.action = action

    for bone in obj.pose.bones:
        bone.matrix_basis = Matrix()
    scene = context.scene
    # Blender's frame rate is fps / fps_base, Absolution's frame rates aren't whole
    scene.render.fps = max(1, round(mjba.fps))
    scene.render.fps_base = scene.render.fps / mjba.fps
    scene.frame_start, scene.frame_end = 1, mjba.frame_count

    for bone, basis in armature_map.to_armature(decode_local(mjba)).items():
        name = names[bone]
        _insert_keys(obj.pose.bones[name], basis, scene.frame_start, name)
    if root_motion:
        # Root motion moves the armature object, meshes only follow it as children
        for mesh in context.scene.objects:
            uses_armature = any(
                m.type == "ARMATURE" and m.object == obj for m in mesh.modifiers
            )
            if uses_armature and mesh.parent is None:
                mesh.parent = obj
                mesh.matrix_parent_inverse = obj.matrix_world.inverted()
        matrices = armature_map.trajectory_to_object(mjba.trajectory)
        _insert_keys(obj, matrices, scene.frame_start, "Root Motion")

    # Camera animations have a field of view (in degrees) for every frame
    if FOV in obj.keys():
        del obj[FOV]
    if len(mjba.curve):
        obj[FOV] = float(mjba.curve[0])
        if hasattr(obj, "id_properties_ui"):  # Blender 3.0 and later
            obj.id_properties_ui(FOV).update(
                description="Field of view in degrees, exported with the animation"
            )
        steady = np.ptp(mjba.curve) < 1e-6
        for i, value in enumerate(mjba.curve[:1] if steady else mjba.curve):
            obj[FOV] = float(value)
            obj.keyframe_insert(
                data_path='["%s"]' % FOV, frame=scene.frame_start + i, group="Field of View"
            )
    scene.frame_set(scene.frame_start)

    # These are the defaults when exporting
    obj["glacier_mjba"] = os.path.abspath(mjba_path)
    obj["glacier_mrtr"] = os.path.abspath(mrtr_path)
    obj["glacier_keep_lengths"] = keep_lengths
    obj["glacier_root_motion"] = root_motion

    warnings = []
    if armature_map.poor_matches:
        warnings.append(
            "The rest pose of these bones doesn't fit the rig, they may be rotated "
            "wrong: " + ", ".join(armature_map.poor_matches)
        )
    return warnings


def export_animation(
    context, obj, filepath, original_path, mrtr_path="", keep_lengths=True, root_motion=True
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
            % (", ".join(bones[:8]), scene.frame_start + frame)
        )

    build_mjba(
        mjba,
        armature_map,
        pose,
        matrices if root_motion else None,
        fps,
        fov or None,
    )
    mjba.save(filepath)
    return mjba.frame_count
