"""Saves the bones of an armature as a BORG"""

import os

import numpy as np

from .. import io_binary
from . import format
from .build import _name, build_borg, original_globals


def read_borg(path):
    borg = format.BoneRig()
    with open(path, "rb") as f:
        borg.read(io_binary.BinaryReader(f))
    return borg


def _quaternion_matrix(wxyz):
    from mathutils import Quaternion

    return np.array(Quaternion(wxyz).to_matrix())


def mesh_boxes(obj, names, final_globals_of):
    """
    For new bones: the center and size of the vertices each bone moves most, in the
    bone's space. Bones keep the box of the original BORG.
    """
    points = {b: [] for b in range(len(names))}
    index = {n: i for i, n in enumerate(names)}
    world_to_armature = np.array(obj.matrix_world.inverted())
    for mesh in obj.children_recursive if hasattr(obj, "children_recursive") else obj.children:
        if mesh.type != "MESH":
            continue
        if not any(m.type == "ARMATURE" and m.object == obj for m in mesh.modifiers):
            continue
        groups = {g.index: index.get(g.name) for g in mesh.vertex_groups}
        matrix = world_to_armature @ np.array(mesh.matrix_world)
        for vertex in mesh.data.vertices:
            best = max(vertex.groups, key=lambda g: g.weight, default=None)
            if best is None or best.weight < 0.5 or groups.get(best.group) is None:
                continue
            points[groups[best.group]].append(matrix @ np.array(list(vertex.co) + [1.0]))
    boxes = {}
    for bone, found in points.items():
        if not found:
            continue
        inverse = np.linalg.inv(final_globals_of(bone))
        local = np.array([(inverse @ p)[:3] for p in found])
        low, high = local.min(0), local.max(0)
        boxes[bone] = ((low + high) / 2, high - low)
    return boxes


def export_borg(obj, filepath, original_path="", game="HM3"):
    """Saves the bone rig of @p obj for @p game (HM3 or KNT). Returns the warnings"""
    from ..file_mrtr import armature_arrays
    from ..glacier_meta import write_meta

    names, parents, rest = armature_arrays(obj)
    offsets = {}
    for b, name in enumerate(names):
        stored = obj.data.bones[name].get("glacier_bind")
        if stored is not None and len(stored) == 4:
            offsets[b] = _quaternion_matrix(list(stored))
    original = read_borg(original_path) if original_path else None

    borg, order, warnings = build_borg(
        names,
        parents,
        rest,
        offsets,
        original,
        order=list(obj.data.get("glacier_bone_order", [])),
    )
    # New bones get the box of the mesh they move, in their own space
    old = set()
    if original is not None:
        old = {_name(d.name).lower() for d in original.bone_definitions}
    globals_ = original_globals(borg)
    by_name = {n: i for i, n in enumerate(order)}
    boxes = mesh_boxes(obj, names, lambda b: globals_[by_name[names[b]]])
    for bone, (center, size) in boxes.items():
        if names[bone].lower() in old:
            continue
        definition = borg.bone_definitions[by_name[names[bone]]]
        definition.center = [float(v) for v in center]
        definition.size = [float(v) for v in size]
    borg.game = game
    if game == "HM3" and len(borg.bone_definitions) > 255:
        warnings.append(
            "The rig has %d bones, HITMAN's weighted meshes can use the first 255"
            % len(borg.bone_definitions)
        )
    with open(filepath, "wb") as f:
        borg.write(io_binary.BinaryReader(f))
    write_meta(filepath, "BORG")
    # Weighted meshes are saved with the bone indices of this BORG
    obj.data["glacier_bone_order"] = order
    obj.data["glacier_borg"] = os.path.abspath(filepath)
    return warnings
