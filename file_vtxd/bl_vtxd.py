"""
VertexData (.vtxd): vertex paint for the meshes of a PRIM, which a placed PRIM can use
instead of the colours of its vertices. It has the colour of every vertex of every mesh,
in the order of the PRIM's meshes and vertices.

In Blender it is a colour attribute of the meshes of the PRIM's collection, VTXD_ATTRIBUTE.
"""
import io
import os

import bpy
import numpy as np

from . import format as vtxd_format
from .. import io_binary

VTXD_ATTRIBUTE = "VTXD"
WHITE = [255, 255, 255, 255]


def prim_meshes(collection):
    """The meshes of a collection imported from a PRIM, in the order of the PRIM's meshes"""
    meshes = [
        o for o in collection.all_objects
        if o.type == "MESH" and o.data.prim_properties.imported_mesh_index >= 0
    ]
    return sorted(meshes, key=lambda o: o.data.prim_properties.imported_mesh_index)


def read_vtxd(filepath):
    with open(filepath, "rb") as f:
        data = vtxd_format.VertexData()
        data.read(io_binary.BinaryReader(f))
    return data


def load_vtxd(collection, filepath):
    """Puts the vertex paint of a VTXD on the meshes of @p collection. Returns the warnings"""
    data = read_vtxd(filepath)
    warnings = []
    meshes = prim_meshes(collection)
    if not meshes:
        return ['"%s" has no meshes imported from a PRIM' % collection.name]
    by_index = {o.data.prim_properties.imported_mesh_index: o for o in meshes}
    for i, sub_mesh in enumerate(data.sub_meshes):
        obj = by_index.get(i)
        if obj is None:
            warnings.append("The PRIM has no mesh %d" % i)
            continue
        mesh = obj.data
        if len(mesh.vertices) != sub_mesh.num_vertices():
            warnings.append(
                '"%s" has %d vertices, the VTXD has %d for it'
                % (obj.name, len(mesh.vertices), sub_mesh.num_vertices())
            )
            continue
        if VTXD_ATTRIBUTE in mesh.attributes:
            mesh.attributes.remove(mesh.attributes[VTXD_ATTRIBUTE])
        # Float storage keeps the colour bytes exact; byte colours go through an sRGB conversion
        layer = mesh.color_attributes.new(VTXD_ATTRIBUTE, "FLOAT_COLOR", "POINT")
        colors = np.asarray(sub_mesh.vertexColors, dtype=np.float32).reshape(-1) / 255
        layer.data.foreach_set("color", colors)
    if len(data.sub_meshes) != len(meshes):
        warnings.append(
            "The VTXD has %d meshes, the collection %d" % (len(data.sub_meshes), len(meshes))
        )
    return warnings


def vertex_colors(mesh, blender_idxs):
    """The VTXD colour of each exported vertex, from VTXD_ATTRIBUTE. None if the mesh has none"""
    if VTXD_ATTRIBUTE not in mesh.attributes:
        return None
    attribute = mesh.attributes[VTXD_ATTRIBUTE]
    if attribute.data_type not in ("FLOAT_COLOR", "BYTE_COLOR"):
        return None
    if attribute.domain == "POINT":
        values = np.empty(len(mesh.vertices) * 4, dtype=np.float32)
        attribute.data.foreach_get("color", values)
        values = values.reshape(-1, 4)
    elif attribute.domain == "CORNER":
        # the colour of a vertex's first corner
        corner = np.empty(len(mesh.loops) * 4, dtype=np.float32)
        attribute.data.foreach_get("color", corner)
        corner = corner.reshape(-1, 4)
        loop_vertex = np.empty(len(mesh.loops), dtype=np.int64)
        mesh.loops.foreach_get("vertex_index", loop_vertex)
        values = np.ones((len(mesh.vertices), 4), dtype=np.float32)
        values[loop_vertex[::-1]] = corner[::-1]
    else:
        return None
    return np.clip(np.round(values[blender_idxs] * 255), 0, 255).astype(np.uint8).tolist()


def write_vtxd(filepath, prim_meshes_colors):
    """@p prim_meshes_colors: for each mesh of the PRIM, the colour of each vertex, or the number of vertices"""
    data = vtxd_format.VertexData()
    for colors in prim_meshes_colors:
        sub_mesh = vtxd_format.VertexDataSubMesh()
        sub_mesh.vertexColors = [WHITE] * colors if isinstance(colors, int) else [list(c) for c in colors]
        data.sub_meshes.append(sub_mesh)
    with open(filepath, "wb") as f:
        data.write(io_binary.BinaryReader(f))
    return data
