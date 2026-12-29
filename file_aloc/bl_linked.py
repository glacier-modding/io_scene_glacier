"""
Collision of linked meshes that break into pieces (see linked.py): made from an armature and
the meshes bound to it, with a box around every piece for the intact object and a convex hull
of every piece, or imported and exported as it is, with an empty for every piece and its
shapes as the empty's children.
"""

import json
import os

import bpy
import mathutils
from types import SimpleNamespace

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
    write_file(filepath, linked.write(pieces))
    if skipped:
        warnings.append(
            "%d bones have no vertices, so no piece: %s" % (len(skipped), ", ".join(skipped[:8]))
        )
    return len(pieces) - 1, warnings


def write_file(filepath, data):
    with open(filepath, "wb") as f:
        f.write(data)
    from ..glacier_meta import resource_hash, write_metadata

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
        write_metadata(filepath, "ALOC")


GAME = "glacier_game"
BONE = "glacier_bone"
# the other custom properties of a piece's empty, by the attribute of linked.Piece
PIECE_PROPERTIES = {
    "parent": "glacier_parent_bone",
    "stays": "glacier_stays_in_place",
    "mass": "glacier_mass",
    "part": "glacier_mass_of_parent",
    "effect": "glacier_effect",
    "unknown": "glacier_unknown",
    "unknown2": "glacier_unknown_2",
}
NEIGHBOURS = "glacier_touching_bones"
BOUNDS = "glacier_bounds"
ORDER = "glacier_piece_index"
NAME = "glacier_bone_name"
FLAGS = "glacier_layer_flags"


def shape_matrix(position, rotation):
    x, y, z, w = rotation
    return mathutils.Matrix.LocRotScale(
        mathutils.Vector(position), mathutils.Quaternion((w, x, y, z)), None
    )


def import_shape(shape, collection, context):
    """An object for a box, capsule, sphere or convex hull, named as the ALOC export expects"""
    from . import bl_import_aloc

    placed = SimpleNamespace(
        collision_layer=shape.layer, position=shape.position, rotation=shape.rotation
    )
    aloc = SimpleNamespace(
        collision_type=16,
        data_type=144,
        convex_meshes=[],
        primitive_boxes=[],
        primitive_spheres=[],
        primitive_capsules=[],
    )
    if shape.kind == "CVX":
        placed.vertices = shape.vertices
        aloc.convex_meshes.append(placed)
    elif shape.kind == "BOX":
        placed.half_extents = shape.size
        aloc.primitive_boxes.append(placed)
    elif shape.kind == "CAP":
        placed.radius, placed.length = shape.size
        aloc.primitive_capsules.append(placed)
    else:
        (placed.radius,) = shape.size
        aloc.primitive_spheres.append(placed)
    aloc.convex_mesh_count = len(aloc.convex_meshes)
    aloc.primitive_boxes_count = len(aloc.primitive_boxes)
    aloc.primitive_spheres_count = len(aloc.primitive_spheres)
    aloc.primitive_capsules_count = len(aloc.primitive_capsules)
    aloc.primitive_count = 1 - aloc.convex_mesh_count
    load = (
        bl_import_aloc.load_convex_mesh_objects
        if shape.kind == "CVX"
        else bl_import_aloc.load_primitive_mesh_objects
    )
    (ob,) = load(aloc, collection.name, collection, context, True)
    ob.matrix_basis = shape_matrix(shape.position, shape.rotation)
    ob[FLAGS] = shape.flags
    return ob


def import_pieces(pieces, game, collection, context):
    collection[GAME] = game
    for index, piece in enumerate(pieces):
        empty = bpy.data.objects.new(piece.name or "piece", None)
        empty.empty_display_size = 0.05
        collection.objects.link(empty)
        empty[BONE] = piece.bone
        empty[NAME] = piece.name
        empty[ORDER] = index
        for attribute, name in PIECE_PROPERTIES.items():
            empty[name] = getattr(piece, attribute)
        empty[NEIGHBOURS] = " ".join(map(str, piece.neighbours))
        if game == "KNT":
            empty[BOUNDS] = list(piece.bounds)
        shapes = piece.shapes()
        if shapes:
            empty.location = shapes[0].position
        to_empty = mathutils.Matrix.Translation(empty.location).inverted()
        for shape in shapes:
            ob = import_shape(shape, collection, context)
            ob.parent = empty
            ob.matrix_parent_inverse = to_empty


def export_shape(ob):
    """The linked.Shape of an object, or for a convex hull its cooked mesh"""
    from .format import Physics

    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = ob.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    points = [v.co.copy() for v in mesh.vertices]
    evaluated.to_mesh_clear()
    if len(points) < 4:
        raise ValueError('"%s" has no volume' % ob.name)
    layer = int(ob.data.prim_physics_properties.collision_layer_type)
    flags = int(ob.get(FLAGS, 0))
    position, rotation, scale = ob.matrix_world.decompose()
    points = [mathutils.Vector(c * s for c, s in zip(p, scale)) for p in points]
    quaternion = (rotation.x, rotation.y, rotation.z, rotation.w)
    if ob.name.startswith("ConvexMeshCollider"):
        flat = [c for p in points for c in p]
        return linked.cook_hull(Physics, flat, position, quaternion, layer, flags)
    low = mathutils.Vector(min(p[a] for p in points) for a in range(3))
    high = mathutils.Vector(max(p[a] for p in points) for a in range(3))
    half = (high - low) / 2
    position = position + rotation @ ((high + low) / 2)
    if ob.name.startswith("BoxCollider"):
        kind, size = "BOX", tuple(half)
    elif ob.name.startswith("CapsuleCollider"):
        # along the X axis, with half the length of the cylinder
        radius = (half.y + half.z) / 2
        kind, size = "CAP", (radius, max(half.x - radius, 0))
    elif ob.name.startswith("SphereCollider"):
        kind, size = "SPH", (max(half),)
    else:
        raise ValueError(
            'The name of "%s" must start with ConvexMeshCollider, BoxCollider, '
            "CapsuleCollider or SphereCollider" % ob.name
        )
    return linked.Shape(kind, layer, position, quaternion, size=size, flags=flags)


def export_pieces(collection, filepath):
    """Writes the pieces of a collection import_pieces made, with the changes to them"""
    game = collection.get(GAME, "HM3")
    empties = [ob for ob in collection.all_objects if ob.type == "EMPTY" and BONE in ob]
    if not empties:
        raise ValueError(
            '"%s" has no pieces: import a Shatter Linked ALOC, or select the armature and use '
            "Glacier Linked Collision" % collection.name
        )
    bones = [int(ob[BONE]) for ob in empties]
    twice = sorted({bone for bone in bones if bones.count(bone) > 1})
    if twice:
        raise ValueError("Several pieces have the bone %s" % ", ".join(map(str, twice)))
    loose = [
        ob.name for ob in collection.all_objects if ob.type == "MESH" and ob.parent not in empties
    ]
    if loose:
        raise ValueError("These shapes have no piece as their parent: %s" % ", ".join(loose[:8]))
    bpy.context.view_layer.update()
    pieces = []
    for empty in sorted(empties, key=lambda ob: ob.get(ORDER, len(empties))):
        piece = linked.Piece(int(empty[BONE]), 0, str(empty.get(NAME, empty.name)))
        for attribute, name in PIECE_PROPERTIES.items():
            default = getattr(piece, attribute)
            setattr(piece, attribute, type(default)(empty.get(name, default)))
        touching = str(empty.get(NEIGHBOURS, "")).split()
        piece.neighbours = [int(bone) for bone in touching if int(bone) in bones]
        children = [ob for ob in collection.all_objects if ob.parent == empty and ob.type == "MESH"]
        shapes = [export_shape(ob) for ob in children]
        primitives = [shape for shape in shapes if isinstance(shape, linked.Shape)]
        hulls = [shape for shape in shapes if not isinstance(shape, linked.Shape)]
        if primitives:
            piece.primitives = linked.primitives_block(primitives)
        if hulls:
            piece.convex = linked.convex_block(hulls)
        if game == "KNT":
            corners = [ob.matrix_world @ mathutils.Vector(c) for ob in children for c in ob.bound_box]
            bounds = list(empty.get(BOUNDS, ()))
            if len(bounds) == 6:
                corners += [bounds[:3], bounds[3:]]
            if corners:
                piece.bounds = tuple(min(c[a] for c in corners) for a in range(3)) + tuple(
                    max(c[a] for c in corners) for a in range(3)
                )
        pieces.append(piece)
    # 16, but for a few in HITMAN
    collision_type = int(collection.prim_collection_properties.physics_collision_type)
    write_file(filepath, linked.write(pieces, game, collision_type))
