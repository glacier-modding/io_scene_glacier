"""
Facial animation: the weights of the face poses are custom properties of the armature
(face_Jaw_Open, ...), keyed like anything else. The preview turns them into keys on the
face bones, with the poses of the character's BORG, the way the game blends them.
"""

import os

import bpy
import numpy as np
from mathutils import Matrix

from .bl_animation import FACE, FACE_CHANNELS, face_channels, fcurves, set_keys
from .face import FacePoses
from .format import MjbaError
from .pose import AXIS_ROTATIONS

PREVIEW_GROUP = "Face (preview)"
BORG = "glacier_borg"


def borg_path(context, obj):
    path = bpy.path.abspath(context.scene.glacier_mjba.borg_path)
    return path or obj.get(BORG) or obj.data.get(BORG, "")


def _poses(context, obj):
    path = borg_path(context, obj)
    if not path:
        raise MjbaError(
            "Select the BORG of the character in the Glacier tab of the 3D viewport's "
            "sidebar, it has the face poses"
        )
    try:
        poses = FacePoses.load(path)
    except Exception as error:  # a broken file can fail in many ways
        raise MjbaError('"%s" is not a supported BORG (%s)' % (path, error))
    if not poses.poses:
        raise MjbaError("%s has no face poses" % os.path.basename(path))
    obj[BORG] = path
    return poses


def _bone_names(obj, poses):
    """Armature bone name for every BORG bone"""
    order = [str(n) for n in obj.data.get("glacier_bone_order", [])]
    if len(order) == len(poses.bone_names):
        return order
    by_name = {b.name.lower(): b.name for b in obj.data.bones}
    return [by_name.get(n.rstrip("\0").lower()) for n in poses.bone_names]


def _space(obj, poses, names):
    """Rotation and scale from BORG space to armature space, fitted on the bone heads"""
    pairs = [(i, n) for i, n in enumerate(names) if n in obj.data.bones]
    if len(pairs) < 3:
        raise MjbaError('"%s" has none of the bones of the BORG' % obj.name)
    a = np.array([poses.rest_global[i][:3, 3] for i, _ in pairs])
    b = np.array([list(obj.data.bones[n].head_local) for _, n in pairs])
    a, b = a - a.mean(0), b - b.mean(0)
    scale = np.linalg.norm(b) / max(np.linalg.norm(a), 1e-9)
    scale = 10.0 ** np.rint(np.log10(scale))
    errors = [np.linalg.norm(a @ m.T * scale - b) for m in AXIS_ROTATIONS]
    return AXIS_ROTATIONS[int(np.argmin(errors))], scale


def preview(context, obj):
    """Key the face bones from the face weights. Returns the number of keyed bones."""
    channels = face_channels(obj)
    action = obj.animation_data.action if obj.animation_data else None
    if not channels or action is None:
        raise MjbaError("The armature has no facial animation")
    poses = _poses(context, obj)
    names = _bone_names(obj, poses)
    space, scale = _space(obj, poses, names)

    curves = {c.data_path: c for c in fcurves(action, obj)}
    ranges = [
        curves['["%s%s"]' % (FACE, n)].range()
        for n in channels
        if '["%s%s"]' % (FACE, n) in curves
    ]
    start = int(min([r[0] for r in ranges] or [context.scene.frame_start]))
    end = int(max([r[1] for r in ranges] or [context.scene.frame_end]))
    frames = np.arange(start, end + 1)
    weights = np.zeros((len(frames), len(channels)))
    for c, name in enumerate(channels):
        curve = curves.get('["%s%s"]' % (FACE, name))
        if curve is None:
            weights[:, c] = float(obj[FACE + name])
        else:
            weights[:, c] = [curve.evaluate(f) for f in frames]

    # Remove an older preview
    for curve in list(fcurves(action, obj)):
        if curve.group is not None and curve.group.name == PREVIEW_GROUP:
            fcurves(action, obj).remove(curve)

    keyed = 0
    for bone, deltas in poses.deltas(channels, weights).items():
        name = names[bone] if bone < len(names) else None
        if name is None or name not in obj.pose.bones:
            continue
        # From the axes of the BORG bone to the axes of the Blender bone
        rest = obj.data.bones[name].matrix_local
        turn = (space @ poses.rest_global[bone][:3, :3]).T @ np.array(
            [list(r)[:3] for r in rest.to_3x3()]
        )
        u, _, vt = np.linalg.svd(turn)
        turn = u @ vt
        basis = np.repeat(np.eye(4)[None], len(frames), 0)
        basis[:, :3, :3] = turn.T @ deltas[:, :3, :3] @ turn
        basis[:, :3, 3] = (scale * deltas[:, :3, 3]) @ turn
        pose_bone = obj.pose.bones[name]
        pose_bone.rotation_mode = "QUATERNION"
        quats = np.array([list(Matrix(m.tolist()).to_quaternion()) for m in basis])
        for i in range(1, len(quats)):
            if np.dot(quats[i], quats[i - 1]) < 0:
                quats[i] = -quats[i]
        set_keys(pose_bone, "location", frames, basis[:, :3, 3], PREVIEW_GROUP, True)
        set_keys(pose_bone, "rotation_quaternion", frames, quats, PREVIEW_GROUP, True)
        keyed += 1
    return keyed


def add_channel(obj, pose):
    key = FACE + pose
    if key not in obj.keys():
        obj[key] = 0.0
    channels = [str(n) for n in obj.get(FACE_CHANNELS, [])]
    if pose not in channels:
        obj[FACE_CHANNELS] = channels + [pose]
    obj.keyframe_insert(data_path='["%s"]' % key, group="Face")


def pose_names(context, obj):
    try:
        return sorted(_poses(context, obj).poses)
    except MjbaError:
        return []
