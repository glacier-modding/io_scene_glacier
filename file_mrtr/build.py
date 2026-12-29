"""
Builds a MRTR (Morpheme rig) from the bones of an armature.

A rig has CharacterWorldSpaceTM as its first bone, every parent comes before its
children, and the rest pose is stored per bone relative to its parent, in centimeters.
An armature made from a rig (see file_mjba.bl_animation.build_armature) has the same
bone axes as the rig, in meters.

With an original rig, the armature's bones are matched to it by name: the bones the rig
has keep their index (animations refer to bones by index), and the armature's other bones
are added at the end. This file doesn't depend on Blender.
"""

from types import SimpleNamespace

import numpy as np

from ..file_mjba.pose import ArmatureMap, Rig, matrix_to_quat, rigid, rigid_inverse
from .format import MorphemeRig

WORLD = "CharacterWorldSpaceTM"


def _orthonormal(matrices):
    u, _, vt = np.linalg.svd(np.asarray(matrices, float)[..., :3, :3])
    return rigid(u @ vt, np.asarray(matrices, float)[..., :3, 3])


def _name(name):
    return name.decode("utf-8", "replace") if isinstance(name, bytes) else str(name)


def rig_from_mrtr(mrtr):
    return Rig(
        mrtr.bone_name_map.data,
        mrtr.hierarchy.bone_parents,
        mrtr.quaternions.bone_quaternions,
        mrtr.positions.bone_positions,
    )


def build_rig(names, parents, rest, original=None, use_armature_rest=False, order=None,
              trajectory=None, character_root=None, skip=()):
    """
    names, parents (index or -1, parents first) and rest (armature space 4x4 matrices,
    meters) describe the armature. original is a MorphemeRig to start from, or None for a
    new rig. order is a list of bone names that should come first (the order of the rig
    the armature was made from). trajectory and character_root are bone names.
    Returns (MorphemeRig, warnings).
    """
    rest = _orthonormal(rest)
    warnings = []
    if original is not None:
        rig = rig_from_mrtr(original)
        n = len(rig.names)
        fake = SimpleNamespace(rig_bone_count=n, bones=list(range(n)), bind=None)
        amap = ArmatureMap(rig, fake, names, parents, rest, True)
        space, scale = amap.space, amap.scale
        out_names = list(rig.names)
        out_parents = list(rig.parents)
        local = [m for m in rig.rest]
        glob = [m for m in rig.rest_global]
        index = {name.lower(): i for i, name in enumerate(out_names)}
        to_rig = dict(amap.bone_to_rig)
        axes = dict(amap.axes)
        missing = [rig.names[i] for i in range(1, n) if i not in amap.rig_to_bone]
        if missing:
            warnings.append(
                "%d bones of the rig aren't in the armature, they are kept: %s"
                % (len(missing), ", ".join(missing[:8]))
            )
    else:
        space, scale = np.eye(3), 0.01
        out_names, out_parents, local, glob = [WORLD], [-1], [np.eye(4)], [np.eye(4)]
        index = {WORLD.lower(): 0}
        to_rig, axes = {}, {}

    def placed(bone):
        """Rig space global transform of an armature bone, with the axes of its rig bone"""
        turn = axes.get(bone)
        b = bone
        while turn is None and parents[b] >= 0:  # new bones turn like their parent
            b = parents[b]
            turn = axes.get(b)
        turn = np.eye(3) if turn is None else turn
        return rigid(space.T @ rest[bone, :3, :3] @ turn.T, rest[bone, :3, 3] @ space / scale)

    # A bone hanging from a skipped bone hangs from the closest bone the rig gets
    skip = {n.lower() for n in skip}
    parents = list(parents)
    for b in range(len(names)):
        while parents[b] >= 0 and names[parents[b]].lower() in skip and parents[b] not in to_rig:
            parents[b] = parents[parents[b]]
    skipped = {b for b, n in enumerate(names) if n.lower() in skip and b not in to_rig}

    # Bones the rig doesn't have, parents first, the ones of a remembered order before
    order = [n.lower() for n in (order or [])]
    first = [b for name in order for b, n in enumerate(names) if n.lower() == name]
    pending = [b for b in first if b not in to_rig] + [
        b for b in range(len(names)) if b not in to_rig and b not in first
    ]
    pending = [b for b in pending if b not in skipped]
    added = []
    while pending:
        # In order, a bone waits only for its parent
        ready = []
        for b in pending:
            if parents[b] >= 0 and parents[b] in pending and parents[b] not in ready:
                continue
            ready.append(b)
        for b in ready:
            if names[b].lower() == WORLD.lower() and WORLD.lower() in index:
                to_rig[b] = index[WORLD.lower()]
                continue
            parent = to_rig[parents[b]] if parents[b] >= 0 else 0
            to_rig[b] = len(out_names)
            index[names[b].lower()] = to_rig[b]
            out_names.append(names[b])
            out_parents.append(parent)
            glob.append(placed(b))
            local.append(rigid_inverse(glob[parent]) @ glob[-1])
            added.append(b)
        pending = [b for b in pending if b not in ready]

    if use_armature_rest or original is None:
        # Move the rig's bones to where the armature has them, keeping the exact values
        # of the ones that didn't move
        for b, i in sorted(to_rig.items(), key=lambda item: item[1]):
            if i == 0 or b in added:
                continue
            new = placed(b)
            if np.abs(new[:3, :3] - glob[i][:3, :3]).max() > 1e-4 or (
                np.abs(new[:3, 3] - glob[i][:3, 3]).max() > 1e-2
            ):
                glob[i] = new
        for i in range(1, len(out_names)):
            p = out_parents[i]
            fresh = rigid_inverse(glob[p]) @ glob[i] if p >= 0 else glob[i]
            if np.abs(fresh - local[i]).max() > 1e-5:
                local[i] = fresh
            glob[i] = glob[p] @ local[i] if p >= 0 else local[i]

    mrtr = MorphemeRig()
    if original is not None:
        mrtr.blend_frame_orientation = list(original.blend_frame_orientation)
        mrtr.trajectory_bone_index = original.trajectory_bone_index
        mrtr.character_root_bone_index = original.character_root_bone_index
        old = len(rig.names)
        quats = list(original.quaternions.bone_quaternions[:old])
        positions = list(original.positions.bone_positions[:old])
        for i in range(old):
            if not np.allclose(local[i], rig.rest[i], atol=1e-6):
                quats[i] = list(matrix_to_quat(local[i][:3, :3]))
                positions[i] = list(local[i][:3, 3])
    else:
        lower = [n.lower() for n in out_names]
        root = 1 if len(out_names) > 1 else 0
        mrtr.character_root_bone_index = (
            lower.index(character_root.lower())
            if character_root and character_root.lower() in lower else root
        )
        mrtr.trajectory_bone_index = (
            lower.index(trajectory.lower())
            if trajectory and trajectory.lower() in lower else mrtr.character_root_bone_index
        )
        quats, positions = [], []
        old = 0
    for i in range(old, len(out_names)):
        quats.append(list(matrix_to_quat(local[i][:3, :3])))
        positions.append(list(local[i][:3, 3]))

    mrtr.hierarchy.bone_parents = [int(p) for p in out_parents]
    mrtr.bone_name_map.data = [
        n if isinstance(n, bytes) else n.encode("utf-8") for n in out_names
    ]
    mrtr.bone_name_map.ids = list(range(len(out_names)))
    mrtr.quaternions.bone_quaternions = [[float(v) for v in q] for q in quats]
    mrtr.positions.bone_positions = [[float(v) for v in p] for p in positions]
    long = [_name(n) for n in out_names if len(_name(n).encode("utf-8")) > 63]
    if long:
        warnings.append("These bone names are very long: " + ", ".join(long[:4]))
    return mrtr, warnings
