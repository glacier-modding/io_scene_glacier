"""
Collision of a linked mesh that breaks into pieces, from an armature and the meshes bound to
it: a box around every piece for the intact object, and a convex hull of every piece.
"""

import json
import os

import bpy

from . import linked


def armature_meshes(armature, objects):
    return [
        ob
        for ob in objects
        if ob.type == "MESH"
        and any(m.type == "ARMATURE" and m.object == armature for m in ob.modifiers)
    ]


def export_linked_collision(armature, filepath, objects, intact_bone=1):
    """Writes the ALOC. Returns (number of pieces, warnings)"""
    from ..file_mrtr import armature_arrays

    names, parents, rest = armature_arrays(armature)
    order = list(armature.data.get("glacier_bone_order", []))
    if order and set(order) >= set(names):
        index = {n: i for i, n in enumerate(order)}
        borg_names = order
        borg_parents = [-1] * len(order)
        for b, name in enumerate(names):
            if parents[b] >= 0:
                borg_parents[index[name]] = index[names[parents[b]]]
    else:
        index = {n: i for i, n in enumerate(names)}
        borg_names, borg_parents = names, list(parents)
    warnings = []
    if not order:
        warnings.append("Export the armature's BORG first, so the pieces use its bone order")
    positions = [[0.0, 0.0, 0.0] for _ in borg_names]
    for b, name in enumerate(names):
        positions[index[name]] = [float(v) for v in rest[b][:3, 3]]

    to_armature = armature.matrix_world.inverted()
    points = {}
    meshes = armature_meshes(armature, objects)
    if not meshes:
        raise ValueError('No mesh is bound to "%s" with an Armature modifier' % armature.name)
    for ob in meshes:
        matrix = to_armature @ ob.matrix_world
        groups = {g.index: index[g.name] for g in ob.vertex_groups if g.name in index}
        for v in ob.data.vertices:
            weights = [(g.weight, groups[g.group]) for g in v.groups if g.group in groups]
            if not weights:
                continue
            bone = max(weights)[1]
            points.setdefault(bone, []).append(list(matrix @ v.co))
    pieces, skipped = linked.build(borg_names, borg_parents, positions, points, intact_bone)
    with open(filepath, "wb") as f:
        f.write(linked.write(pieces))
    from ..glacier_meta import resource_hash

    if resource_hash(filepath):
        size = os.path.getsize(filepath)
        meta = {
            "hash_value": resource_hash(filepath),
            "hash_offset": 0,
            "hash_size": 0,
            "hash_resource_type": "ALOC",
            "hash_reference_table_size": 0,
            "hash_reference_table_dummy": 0,
            "hash_size_final": size,
            "hash_size_in_memory": 2 * size,
            "hash_size_in_video_memory": 0,
            "hash_reference_data": [],
        }
        with open(filepath + ".meta.json", "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=4)
    if skipped:
        warnings.append(
            "%d bones have no vertices, so no piece: %s" % (len(skipped), ", ".join(skipped[:8]))
        )
    return len(pieces) - 1, warnings
