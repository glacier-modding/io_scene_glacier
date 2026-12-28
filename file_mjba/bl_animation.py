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
from .pose import ArmatureMap, Rig, blank_mjba, build_mjba, continuous, decode_local, matrix_to_quat

FOV = "glacier_fov"  # field of view of armatures without a camera
FACE = "face_"  # prefix of the facial animation weights (custom properties)
IN_SEQUENCE = "glacier_in_sequence"  # on an action: whether the matrix of its MJBA is in its root motion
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


def _candidates(mjba_path, kind):
    """Files of a kind in the folder of a MJBA, and in the folder of that kind next to it"""
    folder = os.path.dirname(os.path.abspath(mjba_path))
    candidates = {}  # the same file can match both patterns on Windows
    for path in (folder, os.path.join(os.path.dirname(folder), kind)):
        for extension in (kind.lower(), kind):
            pattern = os.path.join(glob.escape(path), "*." + extension)
            candidates.update((os.path.normcase(p), p) for p in glob.glob(pattern))
    return sorted(candidates.values())


def find_dependency(mjba_path, kind, others=()):
    """
    A file of a kind whose hash is listed in the meta file of a MJBA (GlacierKit or RPKG Tool), of those
    near it and @p others
    """
    from ..glacier_meta import find_reference

    return find_reference(mjba_path, _candidates(mjba_path, kind) + list(others))


def find_rig(mjba_path, mjba, usual=""):
    """
    Look for the MRTR of a MJBA in its folder, and in the MRTR folder next to it (this is
    how RPKG Tool extracts files). The rig that the armature has, @p usual, is taken when it is
    the one of the MJBA, or when it fits and none there does.
    """
    usual = [usual] if usual and os.path.isfile(usual) else []
    found = find_dependency(mjba_path, "MRTR", usual)
    if found:
        return found

    def of_size(paths):
        for path in paths:
            try:
                if len(read_rig(path).hierarchy.bone_parents) == mjba.rig_bone_count:
                    yield path
            except (MjbaError, OSError):
                continue

    fitting = list(of_size(_candidates(mjba_path, "MRTR"))) or list(of_size(usual))
    if len(fitting) == 1:
        return fitting[0]
    raise MjbaError(
        "Found %s MRTR for this animation (a rig with %d bones), select it in "
        "the Glacier tab of the 3D viewport's sidebar"
        % ("more than one" if fitting else "no", mjba.rig_bone_count)
    )


def build_armature(context, rig, name):
    """An armature with the bones of a rig, in meters"""
    data = bpy.data.armatures.new(name)
    obj = bpy.data.objects.new(name, data)
    collection = context.view_layer.active_layer_collection.collection
    collection.objects.link(obj)
    for other in context.view_layer.objects:
        other.select_set(False)
    context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    rest = np.array(rig.rest_global, float)
    heads = rest[:, :3, 3] * 0.01
    for i, bone_name in enumerate(rig.names):
        bone = data.edit_bones.new(bone_name)
        children = [c for c, p in enumerate(rig.parents) if p == i]
        lengths = [np.linalg.norm(heads[c] - heads[i]) for c in children]
        length = max([x for x in lengths if x > 1e-3] or [0.05])
        bone.head, bone.tail = (0, 0, 0), (0, min(length, 0.3), 0)
        matrix = rest[i].copy()
        matrix[:3, 3] = heads[i]
        bone.matrix = Matrix(matrix.tolist())
    for i, parent in enumerate(rig.parents):
        if parent >= 0:
            data.edit_bones[rig.names[i]].parent = data.edit_bones[rig.names[parent]]
    bpy.ops.object.mode_set(mode="OBJECT")
    data.display_type = "STICK"
    return obj


def camera_bone(obj):
    """The bone that camera animations move (CAM_02), or None"""
    names = [b.name for b in obj.data.bones if b.name.lower().startswith("cam")]
    return sorted(names)[-1] if names else None


def find_camera(obj):
    for child in obj.children:
        if child.type == "CAMERA":
            return child
    return None


def attach_camera(context, obj, armature_map, names):
    """A Blender camera that follows the camera bone of a camera rig"""
    bone_name = camera_bone(obj)
    camera = find_camera(obj)
    if bone_name is None:
        return camera
    if camera is None:
        data = bpy.data.cameras.new(obj.name + " Camera")
        camera = bpy.data.objects.new(obj.name + " Camera", data)
        for collection in obj.users_collection:
            collection.objects.link(camera)
    setup_fov(camera)
    camera.data.clip_start, camera.data.clip_end = 0.05, 5000
    camera.parent = obj
    camera.parent_type = "BONE"
    camera.parent_bone = bone_name
    camera.matrix_parent_inverse = Matrix()
    # Bone children sit at the tail of the bone. Glacier cameras look along -Z of the
    # bone (in the rig's axes) with Y up, the same as Blender cameras.
    bone = obj.data.bones[bone_name]
    axes = np.eye(4)
    index = names.index(bone_name) if bone_name in names else None
    if index is not None and index in armature_map.axes:
        axes[:3, :3] = armature_map.axes[index].T
    camera.matrix_basis = Matrix.Translation((0, -bone.length, 0)) @ Matrix(axes.tolist())
    context.scene.camera = camera
    return camera


def setup_fov(camera, degrees=45.0):
    """
    The field of view of a camera is a property in degrees (vertical, like the game's
    m_fFovYDeg), it sets the lens with a driver
    """
    camera.data.sensor_fit = "VERTICAL"
    if FOV not in camera.keys():
        camera[FOV] = float(degrees)
    if hasattr(camera, "id_properties_ui"):  # Blender 3.0 and later
        camera.id_properties_ui(FOV).update(
            min=1.0, max=170.0, description="Vertical field of view in degrees"
        )
    camera.data.driver_remove("lens")
    driver = camera.data.driver_add("lens").driver
    driver.type = "SCRIPTED"
    variable = driver.variables.new()
    variable.name = "fov"
    variable.targets[0].id_type = "OBJECT"
    variable.targets[0].id = camera
    variable.targets[0].data_path = '["%s"]' % FOV
    driver.expression = "%.4f / (2 * tan(radians(fov) / 2))" % camera.data.sensor_height


def camera_fov(camera):
    if FOV in camera.keys():
        return float(camera[FOV])
    return math.degrees(camera.data.angle_y)


def map_armature(obj, rig, mjba, keep_lengths):
    bones, pending = [], [b for b in obj.data.bones if b.parent is None]
    while pending:
        bone = pending.pop(0)
        bones.append(bone)
        pending += bone.children
    names = [b.name for b in bones]
    parents = [names.index(b.parent.name) if b.parent else -1 for b in bones]
    rest = np.array([[list(row) for row in b.matrix_local] for b in bones])
    # Camera rigs differ only in the name of the camera bone (CAM_010, CAM_02, ...), a
    # camera armature takes the animation of any of them
    matching = list(names)
    rig_camera = [n for n in rig.names if n.lower().startswith("cam")]
    if len(mjba.curve) and len(rig_camera) == 1 and rig_camera[0] not in names:
        ours = camera_bone(obj)
        if ours is not None:
            matching[names.index(ours)] = rig_camera[0]
    result = ArmatureMap(rig, mjba, matching, parents, rest, keep_lengths)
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
    first_frame=1, scene_settings=True, face_preview=True, atmd_path="",
    in_sequence=False,
):
    """
    Returns (armature, list of warnings). Without an armature (obj None), one is made
    from the rig. in_sequence is for a take of a sequence, all of which are placed by their matrix, as cameras always are
    """
    mjba = Mjba.load(mjba_path)
    mrtr_path = mrtr_path or find_rig(mjba_path, mjba, obj.get("glacier_mrtr", "") if obj else "")
    rig = load_rig(mrtr_path, mjba)
    if obj is None:
        name = os.path.basename(mrtr_path).split(".")[0]
        obj = build_armature(context, rig, name)
        mrtr = read_rig(mrtr_path)
        obj.data["glacier_mrtr_order"] = list(rig.names)
        obj.data["glacier_trajectory"] = rig.names[mrtr.trajectory_bone_index]
        obj.data["glacier_character_root"] = rig.names[mrtr.character_root_bone_index]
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

    # The takes of a sequence are placed in it by the matrix of the MJBA. That also has the up axis of vehicles
    camera_take = len(mjba.curve) > 0
    transform = getattr(mjba, "transform", None)  # Absolution animations have none
    origin = armature_map.origin(transform) if (camera_take or in_sequence) and transform else None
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
    action[IN_SEQUENCE] = in_sequence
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
    atmd_path = (atmd_path or find_dependency(mjba_path, "ATMD")) if atmd_index >= 0 else None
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
    if original_path:
        mjba = Mjba.load(original_path)
        mrtr_path = mrtr_path or find_rig(original_path, mjba, obj.get("glacier_mrtr", ""))
        rig = load_rig(mrtr_path, mjba)
    else:
        # A new animation, started from the rest pose of the rig
        if not mrtr_path:
            raise MjbaError("A new animation needs the rig (MRTR) it is made for")
        rig = load_rig(mrtr_path)
        mjba = blank_mjba(rig)
    names, armature_map = map_armature(obj, rig, mjba, keep_lengths)

    scene = context.scene
    fps = scene.render.fps / scene.render.fps_base
    if abs(fps - round(fps)) < 1e-3:
        fps = round(fps)

    camera = find_camera(obj) if len(mjba.curve) or not original_path else None
    channels = face_channels(obj)
    pose, matrices, fov, scales, face = [], [], [], [], []
    current = scene.frame_current
    first, last = scene.frame_start, scene.frame_end
    action = obj.animation_data.action if obj.animation_data else None
    if action_range:
        if action is None:
            raise MjbaError("The armature has no action, select a strip and press Tab")
        first, last = (int(round(f)) for f in action.frame_range)
    try:
        for frame in range(first, last + 1):
            scene.frame_set(frame)
            evaluated = obj.evaluated_get(context.evaluated_depsgraph_get())
            bones = evaluated.pose.bones
            pose.append([[list(row) for row in bones[n].matrix] for n in names])
            scales.append([list(bones[n].scale) for n in names])
            matrices.append([list(row) for row in evaluated.matrix_basis])
            if camera is not None:
                fov.append(camera_fov(camera.evaluated_get(context.evaluated_depsgraph_get())))
            elif FOV in obj.keys():
                fov.append(float(obj[FOV]))
            face.append([float(obj[FACE + n]) for n in channels])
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
    exported = obj.animation_data.action if obj.animation_data else None
    if exported is None and obj.animation_data:
        strips = [s.action for t in obj.animation_data.nla_tracks for s in t.strips if s.action]
        exported = next((a for a in strips if a.get("glacier_mjba", "") == os.path.abspath(original_path or ".")), None)
    in_sequence = exported is not None and exported.get(IN_SEQUENCE, False)
    origin = armature_map.origin(transform) if (len(mjba.curve) or in_sequence) and transform else None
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
    from ..glacier_meta import FLAG_INSTALL_DEPENDENCY, keep_metadata, resource_hash, write_meta

    if original_path:
        keep_metadata(filepath, "MJBA", original_path)
    else:
        # The game finds the rig through the meta file, as the first reference
        rig_hash = resource_hash(mrtr_path)
        if rig_hash:
            write_meta(filepath, "MJBA", [(rig_hash, FLAG_INSTALL_DEPENDENCY)])
    return mjba.frame_count
