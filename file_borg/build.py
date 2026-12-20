"""
Builds a BORG (the bone rig that weighted meshes are skinned to) from the bones of an
armature.

Bone positions are the same in Blender and in the game (meters, Z up). The game's bind
rotations are those of Blender turned by 90 degrees about X (G_game = G_blender @ TURN),
and are stored transposed. The importer makes the rest pose of every bone look nicer
and remembers the rotation from it to the bind pose (the "glacier_bind" bone property).

With an original BORG, the armature's bones are matched to it by name. Its bones keep
their index (meshes are weighted by index), new bones go before the bones that the game
places with constraints, which are the last ones. Bones the armature doesn't have are
kept. This file doesn't depend on Blender.
"""

import numpy as np

from ..file_mjba.pose import matrix_to_quat, quat_to_matrix, rigid, rigid_inverse
from . import format

TURN = np.array([[1.0, 0, 0], [0, 0, -1], [0, 1, 0]])  # 90 degrees about X
# A bone without a remembered rotation gets the axes of the rig (MRTR), which are the
# armature's own axes for an armature made from a rig
DEFAULT_OFFSET = TURN.T


def _name(name):
    if isinstance(name, bytes):
        return name.split(b"\0")[0].decode("utf-8", "replace")
    return str(name)


def _orthonormal(m):
    u, _, vt = np.linalg.svd(np.asarray(m, float))
    return u @ vt


def original_globals(borg):
    """Game space global bind matrices (column vectors) of a BORG"""
    out = []
    for i, bone in enumerate(borg.bone_definitions):
        pose = borg.bind_poses[i]
        local = rigid(quat_to_matrix(np.array(pose.rotation, float)).T, pose.position[:3])
        parent = bone.prev_bone_nr
        out.append(local if parent < 0 else out[parent] @ local)
    return out


def _svq(local):
    pose = format.SVQ()
    pose.rotation = [float(v) for v in matrix_to_quat(local[:3, :3].T)]
    pose.position = [float(v) for v in local[:3, 3]] + [1.0]
    return pose


def _inverse_rows(glob):
    inverse = rigid_inverse(glob)
    matrix = format.Matrix43()
    matrix.m = [[float(v) for v in row] for row in inverse[:3, :3].T] + [
        [float(v) for v in inverse[:3, 3]]
    ]
    return matrix


def build_borg(names, parents, rest, offsets=None, original=None, boxes=None, order=None):
    """
    names, parents (index or -1, parents first) and rest (armature space 4x4 matrices)
    describe the armature. offsets maps a bone to its rest-to-bind rotation (3x3), boxes
    maps a bone to the (center, size) of the mesh it moves, in bone space. order is a
    list of bone names that should come first in a new BORG.
    Returns (BoneRig, names in BORG order, warnings).
    """
    rest = np.asarray(rest, float)
    offsets, boxes = dict(offsets or {}), dict(boxes or {})
    warnings = []
    lower = [n.lower() for n in names]

    if original is not None:
        old_names = [_name(d.name) for d in original.bone_definitions]
        old_globals = original_globals(original)
    else:
        old_names, old_globals = [], []
    old_index = {n.lower(): i for i, n in enumerate(old_names)}
    n0 = len(old_names)
    matched = {b: old_index[n] for b, n in enumerate(lower) if n in old_index}

    # New bones, in the remembered order first, every parent before its children
    wanted = [n.lower() for n in (order or [])]
    first = [lower.index(n) for n in wanted if n in lower]
    candidates = first + [b for b in range(len(names)) if b not in first]
    new = []
    for b in candidates:
        if b in matched or b in new:
            continue
        chain = []
        while b >= 0 and b not in matched and b not in new:
            chain.append(b)
            b = parents[b]
        new += reversed(chain)

    insert_at = n0
    if original is not None:
        constrained = sorted(c.bone_index for c in original.bone_constraints.bone_constraints)
        k = len(constrained)
        if constrained == list(range(n0 - k, n0)):
            insert_at = n0 - k
        if any(parents[b] in matched and matched[parents[b]] >= insert_at for b in new):
            insert_at = n0

    def remap(i):
        return i if i < insert_at else i + len(new)

    final_index = {b: remap(i) for b, i in matched.items()}
    for j, b in enumerate(new):
        final_index[b] = insert_at + j
    count = n0 + len(new)
    final_names = [None] * count
    final_parents = [-1] * count
    source = [None] * count  # armature bone, or None for a bone only the BORG has
    for i, name in enumerate(old_names):
        final_names[remap(i)] = name
        parent = original.bone_definitions[i].prev_bone_nr
        final_parents[remap(i)] = remap(parent) if parent >= 0 else -1
    for b, i in final_index.items():
        source[i] = b
        if b in new:
            final_names[i] = names[b]
            if parents[b] >= 0:
                final_parents[i] = final_index[parents[b]]
            else:
                final_parents[i] = 0 if count > 1 and i != 0 else -1

    # Rest to bind rotations: remembered, from the original, like the parent, default
    turn = {}
    for b in sorted(final_index, key=lambda b: final_index[b]):
        if b in offsets:
            turn[b] = np.asarray(offsets[b], float)
        elif b in matched:
            bind = old_globals[matched[b]][:3, :3] @ TURN.T
            turn[b] = _orthonormal(rest[b, :3, :3].T @ bind)
        elif parents[b] >= 0 and parents[b] in turn:
            turn[b] = turn[parents[b]]
        else:
            turn[b] = DEFAULT_OFFSET

    globals_ = [None] * count
    for i in range(count):
        b = source[i]
        if b is not None:
            rotation = _orthonormal(rest[b, :3, :3] @ turn[b] @ TURN)
            globals_[i] = rigid(rotation, rest[b, :3, 3])
        else:
            old = old_names.index(final_names[i])
            parent = final_parents[i]
            local = rigid_inverse(old_globals[original.bone_definitions[old].prev_bone_nr]) @ \
                old_globals[old] if parent >= 0 else old_globals[old]
            globals_[i] = local if parent < 0 else globals_[parent] @ local

    borg = format.BoneRig()
    borg.bone_constraints = format.BoneConstraints()
    for i in range(count):
        parent = final_parents[i]
        local = globals_[i] if parent < 0 else rigid_inverse(globals_[parent]) @ globals_[i]
        old = old_index.get(final_names[i].lower())
        if old is not None:
            definition = original.bone_definitions[old]
            definition.prev_bone_nr = parent
            # Keep the exact values of the bones that didn't move
            if np.abs(globals_[i] - old_globals[old]).max() < 1e-4:
                borg.bone_definitions.append(definition)
                borg.bind_poses.append(original.bind_poses[old])
                borg.inv_global_mats.append(original.inv_global_mats[old])
                globals_[i] = old_globals[old]
                continue
            borg.bone_definitions.append(definition)
        else:
            definition = format.BoneDefinition()
            encoded = final_names[i].encode("utf-8")
            if len(encoded) > 33:
                warnings.append('The bone name "%s" is cut to 33 bytes' % final_names[i])
                encoded = encoded[:33]
            definition.name = encoded
            definition.prev_bone_nr = parent
            definition.body_part = 0
            center, size = boxes.get(source[i], ((0, 0, 0), (0, 0, 0)))
            definition.center = [float(v) for v in center]
            definition.size = [float(v) for v in size]
            borg.bone_definitions.append(definition)
        borg.bind_poses.append(_svq(local))
        borg.inv_global_mats.append(_inverse_rows(globals_[i]))

    if original is not None:
        def bone(i):
            return remap(i) if 0 <= i < n0 else i

        for constraint in original.bone_constraints.bone_constraints:
            constraint.bone_index = bone(constraint.bone_index)
            constraint.up_node_parent_idx = bone(constraint.up_node_parent_idx)
            constraint.target_parent_idx = [bone(i) for i in constraint.target_parent_idx]
        borg.bone_constraints = original.bone_constraints
        borg.pose_bones = original.pose_bones
        borg.pose_bone_indices = [bone(i) for i in original.pose_bone_indices]
        borg.pose_entry_index = original.pose_entry_index
        borg.pose_bone_count_array = original.pose_bone_count_array
        borg.names_list = original.names_list
        borg.face_bone_indices = [bone(i) for i in original.face_bone_indices]
        missing = [n for n in old_names if n.lower() not in lower]
        if missing:
            warnings.append(
                "%d bones of the BORG aren't in the armature, they are kept: %s"
                % (len(missing), ", ".join(missing[:8]))
            )
    return borg, final_names, warnings
