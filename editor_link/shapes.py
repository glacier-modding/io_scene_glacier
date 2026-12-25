"""Finds the vertices of imported meshes that were edited, to show them in the game."""

import numpy as np

from ..file_prim import bl_export_prim, bl_import_prim


def meshes_of(root):
    """The meshes of a PRIM under @p root, by their number in the file. Of a mesh and its copies, the first by name."""
    meshes = {}
    for obj in sorted([root, *root.children_recursive], key=lambda obj: obj.name):
        if obj.type == "MESH" and bl_import_prim.IMPORTED_VERTEX_INDEX in obj.data.attributes:
            meshes.setdefault(obj.data.prim_properties.imported_mesh_index, obj)
    return meshes


def is_from(obj, prim_hash):
    """Whether the mesh of @p obj was imported from the PRIM with @p prim_hash, going by the names the import gives."""
    names = [obj.name, obj.data.name, *(collection.name for collection in obj.users_collection)]
    return any(prim_hash.lower() in name.lower() for name in names)


def positions_of(obj):
    """The vertices of @p obj, with those of an edit that is going on."""
    if obj.mode == "EDIT":
        obj.update_from_editmode()
    positions = np.empty(len(obj.data.vertices) * 3, dtype=np.float32)
    obj.data.vertices.foreach_get("co", positions)
    return positions.reshape(-1, 3)


def edited_vertices(obj, matrix):
    """
    The vertices of @p obj that are not as in its PRIM, moved by @p matrix: each its index in the file, position,
    normal, tangent and bitangent. The game can't show vertices that were made in Blender
    """
    if obj.mode != "EDIT":
        return _edited_vertices(obj.data, matrix)
    # Blender has no attributes for a mesh that is being edited, but a copy has them
    obj.update_from_editmode()
    try:
        return _edited_vertices(obj.to_mesh(), matrix)
    finally:
        obj.to_mesh_clear()


def _edited_vertices(mesh, matrix):
    frames = bl_export_prim.get_imported_frames(mesh, matrix)
    if frames is None:
        return []
    has_frame, *frames = frames

    to_part = np.array(matrix)
    positions = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", positions)
    positions = positions.reshape(-1, 3) @ to_part[:3, :3].T + to_part[:3, 3]
    values = np.hstack([positions, *frames])
    imported = np.hstack([
        bl_export_prim.read_vertex_attribute(mesh, name, "vector", 3, np.float32)
        for name in (bl_import_prim.IMPORTED_POSITION, *bl_import_prim.IMPORTED_FRAME)
    ])
    difference = np.abs(values - imported)
    is_edited = has_frame & ((difference[:, :3].max(axis=1) > 1e-5) | (difference[:, 3:].max(axis=1) > 1e-3))

    indices = bl_export_prim.read_imported_indices(mesh)[is_edited] - 1
    return [[index, *row] for index, row in zip(indices.tolist(), values[is_edited].round(6).tolist())]
