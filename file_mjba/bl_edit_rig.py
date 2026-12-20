"""
A temporary, simple rig to animate with.

Game skeletons are hard to animate directly: their bones point wherever the game's axes point, and the main
bones are buried between face, twist, muscle and attachment bones. The edit rig is a new armature with only
the main bones, each pointing at its next bone like a hand-made rig. The game armature follows it with
constraints, so the meshes move with it, and the MJBA export, which reads the posed game armature, saves what
the edit rig shows. Applying the edit rig bakes it into the game armature's action and removes it again.

Each edit bone has a hidden child (NAME.ref) that sits exactly where the game bone sits. The game bone copies
that child, so the edit bones can point anywhere without turning the game bones.
"""

import bpy
import numpy as np
from mathutils import Matrix, Vector

from .bl_animation import _insert_keys, new_action, set_keys

EDIT_RIG = "glacier_edit_rig"  # on the edit rig object: the name of the game armature it drives
CONSTRAINT = "Glacier Edit Rig"
REF = ".ref"
DEFAULT_SKIP = "xtra, attacher, nub, twist, fa_, _target, mus_, slot, face"


def edit_rig_of(obj):
    """The edit rig of a game armature, or None"""
    for child in obj.children:
        if child.get(EDIT_RIG) == obj.name:
            return child
    return None


def game_armature(obj):
    """The game armature for an armature that may be an edit rig"""
    if obj is not None and obj.get(EDIT_RIG) and obj.parent is not None:
        return obj.parent
    return obj


def main_bones(obj, skip):
    """The bones of the game armature that get an edit bone: all but the helper bones"""
    words = [w.strip().lower() for w in skip.split(",") if w.strip()]
    keep = [b.name for b in obj.data.bones if not any(w in b.name.lower() for w in words)]
    return keep or [b.name for b in obj.data.bones]


def _kept_parent(bone, kept):
    parent = bone.parent
    while parent is not None and parent.name not in kept:
        parent = parent.parent
    return parent.name if parent is not None else None


def _layout(obj, names):
    """Head, tail, parent and roll axis of each edit bone, in armature space"""
    bones = obj.data.bones
    kept = set(names)
    parents = {n: _kept_parent(bones[n], kept) for n in names}
    children = {n: [] for n in names}
    for n in names:
        if parents[n]:
            children[parents[n]].append(n)
    heads = {n: bones[n].head_local.copy() for n in names}
    layout = {}
    for n in names:  # parents come first in data.bones
        head = heads[n]
        parent = parents[n]
        if parent is not None and (head - heads[parent]).length > 1e-4:
            direction = (head - heads[parent]).normalized()
        else:
            direction = Vector((0, 0, 1))
        # Point at the child that carries on the chain best (the spine, not the thighs, for the pelvis)
        options = [c for c in children[n] if (heads[c] - head).length > 0.005]
        tail = None
        if parent is None:
            # The root (often on the floor): a short bone, so it doesn't cover the legs
            axis = bones[n].matrix_local.to_3x3().col[1].normalized()
            tail = head + axis * 0.25
        elif options:
            best = max(options, key=lambda c: (heads[c] - head).normalized().dot(direction))
            tail = heads[best].copy()
        if tail is None:
            # An end bone carries on in the direction of its parent
            length = bones[n].length
            if parent is not None:
                length = max(min(length, (head - heads[parent]).length * 0.5), 0.03)
            tail = head + direction * max(length, 0.03)
        layout[n] = (head, tail, parent, bones[n].matrix_local.to_3x3().col[2].copy())
    return layout


def add_edit_rig(context, obj, skip=DEFAULT_SKIP):
    """Make the edit rig for a game armature, with the armature's animation moved over to it"""
    if edit_rig_of(obj) is not None:
        raise ValueError("%s already has an edit rig" % obj.name)
    names = main_bones(obj, skip)
    layout = _layout(obj, names)
    scene = context.scene

    if context.object is not None and context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    data = bpy.data.armatures.new(obj.name + "_edit_rig")
    rig = bpy.data.objects.new(obj.name + "_edit_rig", data)
    for collection in obj.users_collection:
        collection.objects.link(rig)
    rig.parent = obj
    rig[EDIT_RIG] = obj.name
    data.display_type = "OCTAHEDRAL"
    rig.show_in_front = True

    for other in context.view_layer.objects:
        other.select_set(False)
    context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    for n in names:
        head, tail, parent, z_axis = layout[n]
        bone = data.edit_bones.new(n)
        bone.head, bone.tail = head, tail
        bone.align_roll(z_axis)
        if parent is not None:
            bone.parent = data.edit_bones[parent]
    for n in names:
        game = obj.data.bones[n]
        ref = data.edit_bones.new(n + REF)
        ref.head = game.head_local
        ref.tail = game.tail_local
        ref.align_roll(game.matrix_local.to_3x3().col[2])
        ref.parent = data.edit_bones[n]
        ref.use_deform = False
    bpy.ops.object.mode_set(mode="OBJECT")
    for n in names:
        data.bones[n + REF].hide = True
        data.bones[n].use_deform = False

    _transfer(scene, obj, rig, names)

    for n in names:
        pose_bone = obj.pose.bones[n]
        constraint = pose_bone.constraints.new("COPY_TRANSFORMS")
        constraint.name = CONSTRAINT
        constraint.target = rig
        constraint.subtarget = n + REF
    obj.hide_set(True)
    context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="POSE")
    return rig


def _frames(scene, obj):
    action = obj.animation_data.action if obj.animation_data else None
    if action is None:
        return None
    start, end = action.frame_range
    return np.arange(int(round(start)), int(round(end)) + 1)


def _transfer(scene, obj, rig, names):
    """Key the edit rig so that it shows the game armature's current animation"""
    frames = _frames(scene, obj)
    if frames is None:
        return
    rest = {n: np.array(rig.data.bones[n].matrix_local) for n in names}
    game_rest = {n: np.array(obj.data.bones[n].matrix_local) for n in names}
    parents = {n: (rig.data.bones[n].parent.name if rig.data.bones[n].parent else None) for n in names}
    local_rest = {
        n: (np.linalg.inv(rest[parents[n]]) @ rest[n] if parents[n] else rest[n]) for n in names
    }
    basis = {n: [] for n in names}
    scales = {n: [] for n in names}
    current = scene.frame_current
    for frame in frames:
        scene.frame_set(int(frame))
        pose = {}
        for n in names:
            # The edit bone pose that puts its .ref child where the game bone is
            pose[n] = np.array(obj.pose.bones[n].matrix) @ np.linalg.inv(game_rest[n]) @ rest[n]
        for n in names:
            parent = np.linalg.inv(pose[parents[n]]) if parents[n] else np.eye(4)
            matrix = np.linalg.inv(local_rest[n]) @ parent @ pose[n]
            scale = np.linalg.norm(matrix[:3, :3], axis=0)
            matrix[:3, :3] /= scale
            basis[n].append(matrix)
            scales[n].append(scale)
    scene.frame_set(current)
    action = obj.animation_data.action
    new_action(rig, action.name + "_edit")
    for n in names:
        target = rig.pose.bones[n]
        _insert_keys(target, np.array(basis[n]), int(frames[0]), n)
        values = np.array(scales[n])
        if np.abs(values - 1).max() > 1e-4:
            set_keys(target, "scale", frames, values, n)


def remove_edit_rig(context, obj, bake=True):
    """Bake the edit rig into the game armature's action (if bake), then remove it"""
    rig = edit_rig_of(obj)
    if rig is None:
        raise ValueError("%s has no edit rig" % obj.name)
    scene = context.scene
    names = [b.name for b in obj.pose.bones if b.constraints.get(CONSTRAINT)]
    if context.object is not None and context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    obj.hide_set(False)

    if bake:
        frames = _frames(scene, rig)
        if frames is None:
            frames = np.arange(scene.frame_start, scene.frame_end + 1)
        basis = {n: [] for n in names}
        scales = {n: [] for n in names}
        current = scene.frame_current
        for frame in frames:
            scene.frame_set(int(frame))
            for n in names:
                pose_bone = obj.pose.bones[n]
                # The local transform that gives the pose the constraint makes, from the parent's pose
                matrix = np.array(
                    obj.convert_space(
                        pose_bone=pose_bone, matrix=pose_bone.matrix, from_space="POSE", to_space="LOCAL"
                    )
                )
                scale = np.linalg.norm(matrix[:3, :3], axis=0)
                matrix[:3, :3] /= scale
                basis[n].append(matrix)
                scales[n].append(scale)
        scene.frame_set(current)
        if obj.animation_data is None or obj.animation_data.action is None:
            new_action(obj, obj.name)
        for n in names:
            target = obj.pose.bones[n]
            _insert_keys(target, np.array(basis[n]), int(frames[0]), n)
            values = np.array(scales[n])
            if np.abs(values - 1).max() > 1e-4 or target.scale != Vector((1, 1, 1)):
                set_keys(target, "scale", frames, values, n)

    for n in names:
        constraint = obj.pose.bones[n].constraints.get(CONSTRAINT)
        if constraint is not None:
            obj.pose.bones[n].constraints.remove(constraint)
    action = rig.animation_data.action if rig.animation_data else None
    data = rig.data
    bpy.data.objects.remove(rig)
    bpy.data.armatures.remove(data)
    if action is not None and action.users <= 1:
        action.use_fake_user = False
        bpy.data.actions.remove(action)
    for other in context.selected_objects:
        other.select_set(False)
    context.view_layer.objects.active = obj
    obj.select_set(True)
