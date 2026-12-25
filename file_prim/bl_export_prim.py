import os
import bpy
import bmesh
import numpy as np
import mathutils as mu
from functools import cmp_to_key
import copy
import sys
import hashlib
import json
import copy

from . import format
from .. import io_binary
from .. import BlenderUI
from ..file_aloc import format as aloc_format
from ..file_mat import materials as mat_materials
from ..glacier_meta import keep_metadata, write_metadata
from . import cloth
from .bl_import_prim import IMPORTED_VERTEX_INDEX, IMPORTED_POSITION, IMPORTED_FRAME, IMPORTED_VERTEX_CHECK, vertex_check

HEADER_FLAGS_WRITTEN_FROM_PROPERTIES = 0x1 | 0x2 | 0x4 | 0x8 | 0x200
HEADER_FLAG_HAS_FRAMES = 0x2
HEADER_FLAG_HIGH_RESOLUTION = 0x200
# has bones, has frames, weighted, use bounds: as in the game's weighted prims
HEADER_FLAGS_WEIGHTED = 0x10B
# has bones, has frames, linked
HEADER_FLAGS_LINKED = 0x7
# The bone each vertex of a linked mesh follows, kept on import for meshes imported without a rig
LINKED_BONE = "glacier_linked_bone"
FRAME_TURN_EPSILON = 1e-6
# Set on the empties that place the parts of an imported outfit, such as a watch on a wrist
PART_ORIGIN = "glacier_part_origin"
# What calculating where such an empty is can be off by when it was not moved
ORIGIN_EPSILON = 1e-5


def get_mesh_matrix(blender_obj):
    """
    The transform that goes into the vertices of an object: where it is in the world, or, for a part of an imported
    outfit, from the origin of the part, as the outfit is what places it. The game doesn't move parts that bend with an
    armature, so where the origin of those was moved to goes into the vertices too
    """
    origin = blender_obj.parent
    while origin is not None and not origin.get(PART_ORIGIN):
        origin = origin.parent
    if origin is None:
        return blender_obj.matrix_world.copy()
    armature = next((m.object for m in blender_obj.modifiers if m.type == "ARMATURE" and m.object), None)
    matrix = mu.Matrix()
    while blender_obj != origin:
        # matrix_local is calculated from the world, so where the outfit is would change it by a rounding error
        matrix = blender_obj.matrix_parent_inverse @ blender_obj.matrix_basis @ matrix
        blender_obj = blender_obj.parent
    if armature is None:
        return matrix
    # The outfits of a kit are beside each other, so this is from the armature
    moved = armature.matrix_world.inverted_safe() @ origin.matrix_world
    if all(abs(moved[i][j] - (i == j)) < ORIGIN_EPSILON for i in range(4) for j in range(4)):
        return matrix
    return moved @ matrix


def save_prim(
    selected_collection,
    filepath: str,
    hitbox_slider=(32,),
    force_highres_flag: bool = False,
    export_scene: bool = False,
    export_all_collections: bool = False,
    collection_folders: bool = False,
    export_materials_textures: bool = False,
    export_geomentity: bool = False,
    game: str = "COLLECTION",
    export_vtxd: bool = False,
    vtxd_filepath: str = "",
):
    """
    Export the selected collection to a prim, for @p game (HM3 or KNT, see format.GAMES),
    or the game set on the collection
    Writes to the given path, and the "VTXD" colour attribute of the meshes as a VertexData
    beside it when @p export_vtxd, or to @p vtxd_filepath.
    Returns "FINISHED" when successful
    """
    export_file = os.fsencode(filepath)
    export_dir_original = export_file[: export_file.rfind(os.sep.encode())]
    bpy.context.scene.render.image_settings.file_format = "TARGA"
    collections = []
    material_jsons = mat_materials.Materials()
    hash_list_entries = {}

    # "Export All Collections" is a scene export option, the plain PRIM export
    # hides it and writes only the chosen collection to the chosen file
    if export_scene and export_all_collections:
        for collection in bpy.data.scenes[0].collection.children:
            collections.append(collection)
    else:
        collections.append(selected_collection)

    for collection in collections:
        prim = format.RenderPrimitive()
        prim_game = collection.prim_collection_properties.game if game == "COLLECTION" else game
        prim.header.game = prim_game
        prim.header.bone_rig_resource_index = (
            collection.prim_collection_properties.bone_rig_resource_index
        )

        prim.header.object_table = []

        materials = {}

        export_dir = export_dir_original
        collection_name = collection.name.replace(".", "_")
        if export_scene:
            if collection_folders:
                export_dir += os.sep.encode() + collection_name.encode()
                if not os.path.exists(export_dir):
                    os.system('mkdir "' + export_dir.decode() + '"')
        # meshes without faces have nothing to draw and no UVs for tangents
        mesh_obs = [
            o
            for o in collection.all_objects
            if o.type == "MESH" and len(o.data.polygons)
        ]

        bone_lookup = None
        linked = is_linked(collection, mesh_obs)
        if linked:
            # the bone of each vertex, from its vertex groups, or the one it was imported with
            bone_lookup = get_bone_lookup(mesh_obs)
            if prim.header.bone_rig_resource_index < 0:
                prim.header.bone_rig_resource_index = 0
        elif is_weighted(collection, mesh_obs):
            bone_lookup = get_bone_lookup(mesh_obs)
            if bone_lookup is None:
                BlenderUI.MessageBox(
                    'The meshes in "%s" need an Armature modifier with the armature '
                    "imported from their BoneRig (BORG)" % collection.name,
                    "Exporting error",
                    "ERROR",
                )
                return {"CANCELLED"}
            if prim.header.bone_rig_resource_index < 0:
                prim.header.bone_rig_resource_index = 0

        cloth_meshes = []
        for ob in mesh_obs:
            if (
                not ob.name.startswith("BoxCollider")
                and not ob.name.startswith("CapsuleCollider")
                and not ob.name.startswith("SphereCollider")
                and not ob.name.startswith("ConvexMeshCollider")
                and not ob.name.startswith("TriangleMeshCollider")
            ):
                if linked:
                    prim_obj = format.PrimMesh()
                    prim_obj.prim_object.sub_type = format.PrimObjectSubtype.Linked
                elif bone_lookup is None:
                    prim_obj = format.PrimMesh()
                else:
                    prim_obj = format.PrimMeshWeighted()
                    prim_obj.prim_object.sub_type = format.PrimObjectSubtype.Weighted
                prim_obj.game = prim_game
                mesh_backup = ob.data.copy()
                triangulate_object(ob)

                material_id = ob.data.prim_properties.material_id
                prim_obj.prim_object.material_id = material_id

                if ob.data.prim_properties.axis_lock[0]:
                    prim_obj.prim_object.properties.setXaxisLocked()

                if ob.data.prim_properties.axis_lock[1]:
                    prim_obj.prim_object.properties.setYaxisLocked()

                if ob.data.prim_properties.axis_lock[2]:
                    prim_obj.prim_object.properties.setZaxisLocked()

                if ob.data.prim_properties.no_physics:
                    prim_obj.prim_object.properties.setNoPhysics()

                lod = bitArrToInt(ob.data.prim_properties.lod)
                prim_obj.prim_object.lodmask = lod

                prim_obj.sub_mesh, material_id = save_prim_sub_mesh(
                    collection_name,
                    ob,
                    hitbox_slider[0],
                    export_dir,
                    material_id,
                    export_materials_textures,
                    materials,
                    material_jsons,
                    hash_list_entries,
                    export_scene,
                    bone_lookup,
                    prim_game,
                    linked,
                )
                if material_id != -1:
                    prim_obj.prim_object.material_id = material_id

                if prim_obj.sub_mesh is None:
                    return {"CANCELLED"}
                if bone_lookup is not None and not linked:
                    try:
                        prim_obj.build_bone_tables()
                    except ValueError as error:
                        BlenderUI.MessageBox(
                            '"%s": %s' % (ob.name, error), "Exporting error", "ERROR"
                        )
                        ob.data = mesh_backup
                        return {"CANCELLED"}
                # Set subMesh properties
                if len(prim_obj.sub_mesh.vertexBuffer.vertices) > 100000:
                    prim_obj.prim_object.properties.setHighResolution()

                if force_highres_flag or ob.data.prim_properties.high_resolution:
                    prim_obj.prim_object.properties.setHighResolution()

                prim_obj.prim_object.wire_color = (
                    ob.data.prim_properties.imported_wire_color & 0xFFFFFFFF
                )
                prim_obj.prim_object.color1 = list(
                    ob.data.prim_properties.imported_mesh_color1
                )
                if any(ob.data.prim_properties.imported_bounds):
                    prim_obj.preferred_bounds = list(
                        ob.data.prim_properties.imported_bounds
                    )
                save_prim_hitboxes(
                    prim_obj.sub_mesh, prim_obj.calc_bounds(prim_obj.sub_mesh)
                )
                if any(ob.data.prim_properties.imported_tex_scale_bias):
                    prim_obj.preferred_tex_scale_bias = list(
                        ob.data.prim_properties.imported_tex_scale_bias
                    )

                prim_obj.cloth_id = format.PrimMeshClothId(
                    ob.data.prim_properties.imported_cloth_id
                )
                cloth_meshes.append((prim_obj, ClothSource(ob.data.prim_properties, ob.name)))

                if ob.data.prim_properties.use_mesh_color:
                    prim_obj.sub_mesh.prim_object.properties.setColor1()

                prim_obj.sub_mesh.prim_object.variant_id = (
                    ob.data.prim_properties.variant_id
                )
                prim_obj.prim_object.zbias = ob.data.prim_properties.z_bias
                prim_obj.prim_object.zoffset = ob.data.prim_properties.z_offset
                prim_obj.sub_mesh.prim_object.color1 = [
                    round(c * 255) for c in ob.data.prim_properties.mesh_color
                ]

                prim.header.object_table.append(prim_obj)
                ob.data = mesh_backup

        save_cloth(cloth_meshes)

        flags = header_property_flags(collection, prim.header.object_table)
        if linked:
            flags = (flags & ~HEADER_FLAGS_WEIGHTED) | HEADER_FLAGS_LINKED
        elif bone_lookup is not None:
            flags |= HEADER_FLAGS_WEIGHTED
        prim.header.property_flags = format.PrimObjectHeaderPropertyFlags(flags)

        if export_scene:
            geom_ioi_path = (
                "[assembly:/_pro/environment/geometry/"
                + collection_name
                + "/"
                + collection_name
                + ".prim].pc_entitytype"
            )
            geom_ioi_path, geom_ioi_hash = get_ioi_path_and_hash(geom_ioi_path)
            # print("IOI Hash GEOMENTITY:", geom_ioi_hash)
            # print("IOI Path GEOMENTITY:", geom_ioi_path)
            hash_list_entry_key = geom_ioi_hash + ".TEMP"
            if hash_list_entry_key not in hash_list_entries:
                hash_list_entries[hash_list_entry_key] = geom_ioi_path
            prim_ioi_path = (
                "[assembly:/_pro/environment/materials/"
                + collection_name
                + "/"
                + collection_name
                + ".prim].pc_prim"
            )
            prim_ioi_path, prim_ioi_hash = get_ioi_path_and_hash(prim_ioi_path)
            # print("IOI Hash PRIM:", prim_ioi_hash)
            # print("IOI Path PRIM:", prim_ioi_path)
            hash_list_entry_key = prim_ioi_hash + ".PRIM"
            if hash_list_entry_key not in hash_list_entries:
                hash_list_entries[hash_list_entry_key] = prim_ioi_path
            aloc_ioi_path = (
                "[assembly:/_pro/environment/materials/"
                + collection_name
                + "/"
                + collection_name
                + ".prim].pc_coll"
            )
            aloc_ioi_path, aloc_ioi_hash = get_ioi_path_and_hash(aloc_ioi_path)
            # print("IOI Hash ALOC:", aloc_ioi_hash)
            # print("IOI Path ALOC:", aloc_ioi_path)
            hash_list_entry_key = aloc_ioi_hash + ".ALOC"
            if hash_list_entry_key not in hash_list_entries:
                hash_list_entries[hash_list_entry_key] = aloc_ioi_path

        if export_scene:
            prim_export_path = (
                export_dir + os.sep.encode() + prim_ioi_hash.encode() + b".PRIM"
            )
        else:
            prim_export_path = os.fsencode(filepath)

        if os.path.exists(prim_export_path):
            os.remove(prim_export_path)
        bre = io_binary.BinaryReader(open(prim_export_path, "wb"))
        try:
            prim.write(bre)
        except ValueError as error:
            bre.close()
            os.remove(prim_export_path)
            BlenderUI.MessageBox(
                '"%s": %s' % (collection.name, error), "Exporting error", "ERROR"
            )
            return {"CANCELLED"}
        bre.close()

        if export_vtxd or vtxd_filepath:
            from ..file_vtxd import bl_vtxd

            path = vtxd_filepath or os.path.splitext(os.fsdecode(prim_export_path))[0] + ".VTXD"
            bl_vtxd.write_vtxd(
                path,
                [
                    getattr(o.sub_mesh, "vtxd_colors", None) or len(o.sub_mesh.vertexBuffer.vertices)
                    for o in prim.header.object_table
                ],
            )

        if not export_scene:
            same_game = collection.get("glacier_prim_game") == prim_game
            keep_metadata(
                os.fsdecode(prim_export_path),
                "PRIM",
                collection.get("glacier_prim", "") if same_game else "",
            )

        if export_scene:
            write_prim_meta(os.fsdecode(prim_export_path), materials)

            write_aloc = False
            # Only export to ALOC if data and collision types are both not set to NONE
            physics_data_type = int(
                collection.prim_collection_properties.physics_data_type
            )
            physics_collision_type = int(
                collection.prim_collection_properties.physics_collision_type
            )
            if physics_data_type > 0 and physics_collision_type > 0:
                # print(physics_data_type, physics_collision_type)
                aloc = aloc_format.Physics()
                collision_settings = aloc_format.PhysicsCollisionSettings()
                collision_settings.data_type = physics_data_type
                collision_settings.collider_type = physics_collision_type
                aloc.set_collision_settings(collision_settings)
                for ob in mesh_obs:
                    if ob.name.startswith("ConvexMeshCollider"):
                        vertices, indices = get_vertices_and_indices(ob)
                        aloc.add_convex_mesh(
                            vertices,
                            indices,
                            int(ob.data.prim_physics_properties.collision_layer_type),
                        )
                        write_aloc = True
                        del vertices
                        del indices
                    elif ob.name.startswith("TriangleMeshCollider"):
                        vertices, indices = get_vertices_and_indices(ob)
                        aloc.add_triangle_mesh(
                            vertices,
                            indices,
                            int(ob.data.prim_physics_properties.collision_layer_type),
                        )
                        write_aloc = True
                        del vertices
                        del indices
                    elif ob.name.startswith("BoxCollider"):
                        aloc.add_primitive_box(
                            list(ob.dimensions / 2),
                            int(ob.data.prim_physics_properties.collision_layer_type),
                            list(ob.matrix_world.to_translation())[:3],
                            list(ob.matrix_world.to_quaternion()),
                        )
                        write_aloc = True
                    elif ob.name.startswith("CapsuleCollider"):
                        radius = (ob.dimensions[0] + ob.dimensions[1]) / 4
                        length = ob.dimensions[2]
                        aloc.add_primitive_capsule(
                            radius,
                            length,
                            int(ob.data.prim_physics_properties.collision_layer_type),
                            list(ob.matrix_world.to_translation())[:3],
                            list(ob.matrix_world.to_quaternion()),
                        )
                        write_aloc = True
                    elif ob.name.startswith("SphereCollider"):
                        radius = (ob.dimensions[0] + ob.dimensions[1]) / 4
                        aloc.add_primitive_sphere(
                            radius,
                            int(ob.data.prim_physics_properties.collision_layer_type),
                            list(ob.matrix_world.to_translation())[:3],
                            list(ob.matrix_world.to_quaternion()),
                        )
                        write_aloc = True
                if write_aloc:
                    aloc.write(
                        export_dir + os.sep.encode() + aloc_ioi_hash.encode() + b".ALOC"
                    )

            if not write_aloc:
                aloc_ioi_path = ""

            if export_geomentity:
                geom_export_path = (
                    export_dir
                    + os.sep.encode()
                    + geom_ioi_hash.encode()
                    + b".entity.json"
                )
                write_geomentity(
                    collection,
                    geom_export_path,
                    geom_ioi_hash,
                    prim_ioi_path,
                    aloc_ioi_path,
                )

    if len(hash_list_entries) > 0:
        hash_list_path = export_dir + os.sep.encode() + b"hashlist.txt"
        output = ""
        for entry in hash_list_entries:
            output += entry + "," + hash_list_entries[entry] + "\n"
        with open(hash_list_path, "w", encoding="utf-8") as f:
            f.write(output)

    return {"FINISHED"}


def save_prim_sub_mesh(
    collection_name,
    blender_obj,
    max_tris_per_chunk,
    export_dir,
    material_id,
    export_materials_textures,
    materials,
    material_jsons,
    hash_list_entries,
    export_scene,
    bone_lookup=None,
    game="HM3",
    linked=False,
):
    """
    Export a blender mesh to a PrimSubMesh
    Returns a PrimSubMesh
    bone_lookup maps vertex group names to BORG bone indices, for weighted meshes
    game is the game the PRIM is for, which limits the bones of a vertex
    """
    # The armature only poses the mesh, the prim stores it unposed
    armature_modifiers = [
        m for m in blender_obj.modifiers if m.type == "ARMATURE" and m.show_viewport
    ]
    for modifier in armature_modifiers:
        modifier.show_viewport = False
    try:
        if len(blender_obj.modifiers) == 0:
            mesh = blender_obj.to_mesh()
        else:
            depsgraph = bpy.context.evaluated_depsgraph_get()
            mesh_owner = blender_obj.evaluated_get(depsgraph)
            mesh = mesh_owner.to_mesh(
                preserve_all_data_layers=True, depsgraph=depsgraph
            )
    finally:
        for modifier in armature_modifiers:
            modifier.show_viewport = True
    prim_mesh = format.PrimSubMesh()

    vertex_influences = None
    if bone_lookup is not None:
        group_bone = {
            vg.index: bone_lookup[vg.name]
            for vg in blender_obj.vertex_groups
            if vg.name in bone_lookup
        }
        vertex_influences = [
            [(group_bone[g.group], g.weight) for g in v.groups if g.group in group_bone]
            for v in mesh.vertices
        ]

    # The object's transform goes into the vertices, and tangents and normals are calculated from those
    matrix = get_mesh_matrix(blender_obj)
    imported_frames = get_imported_frames(mesh, matrix)
    locs = get_positions(mesh, matrix)
    if not is_identity(matrix):
        mesh.update()

    if blender_obj.data.uv_layers:
        uvmap = blender_obj.data.uv_layers.active.name
        mesh.calc_tangents(uvmap=uvmap)
    else:
        BlenderUI.MessageBox(
            '"%s" is missing a UV map' % mesh.name, "Exporting error", "ERROR"
        )
        return None

    dot_fields = [("vertex_index", np.uint32)]
    dot_fields += [("nx", np.float32), ("ny", np.float32), ("nz", np.float32)]
    dot_fields += [
        ("tx", np.float32),
        ("ty", np.float32),
        ("tz", np.float32),
        ("tw", np.float32),
    ]
    dot_fields += [
        ("bx", np.float32),
        ("by", np.float32),
        ("bz", np.float32),
        ("bw", np.float32),
    ]
    for uv_i in range(len(mesh.uv_layers)):
        dot_fields += [("uv%dx" % uv_i, np.float32), ("uv%dy" % uv_i, np.float32)]
    dot_fields += [
        ("colorR", np.float32),
        ("colorG", np.float32),
        ("colorB", np.float32),
        ("colorA", np.float32),
    ]

    dots = np.empty(len(mesh.loops), dtype=np.dtype(dot_fields))

    vidxs = np.empty(len(mesh.loops))
    mesh.loops.foreach_get("vertex_index", vidxs)
    dots["vertex_index"] = vidxs
    del vidxs

    normals = get_normals(mesh)
    dots["nx"] = normals[:, 0]
    dots["ny"] = normals[:, 1]
    dots["nz"] = normals[:, 2]
    del normals

    tangents = get_tangents(mesh)
    dots["tx"] = tangents[:, 0]
    dots["ty"] = tangents[:, 1]
    dots["tz"] = tangents[:, 2]
    dots["tw"] = tangents[:, 3]
    del tangents

    # Glacier's V axis runs opposite to Blender's, so its bitangent does too.
    bitangents = get_bitangents(mesh)
    dots["bx"] = -bitangents[:, 0]
    dots["by"] = -bitangents[:, 1]
    dots["bz"] = -bitangents[:, 2]
    dots["bw"] = bitangents[:, 3]
    del bitangents

    if imported_frames is not None:
        has_frame, frame_normals, frame_tangents, frame_bitangents = imported_frames
        loop_vertices = dots["vertex_index"]
        framed_loops = has_frame[loop_vertices]
        framed_vertices = loop_vertices[framed_loops]
        for prefix, values in (
            ("n", frame_normals),
            ("t", frame_tangents),
            ("b", frame_bitangents),
        ):
            for axis, name in enumerate("xyz"):
                dots[prefix + name][framed_loops] = values[framed_vertices, axis]
        del imported_frames

    for uv_i in range(len(mesh.uv_layers)):
        uvs = get_uvs(mesh, uv_i)
        dots["uv%dx" % uv_i] = uvs[:, 0]
        dots["uv%dy" % uv_i] = uvs[:, 1]
        del uvs

    color_layer = get_corner_color_layer(mesh)
    if color_layer is not None:
        colors = get_colors(mesh, color_layer)
        dots["colorR"] = colors[:, 0]
        dots["colorG"] = colors[:, 1]
        dots["colorB"] = colors[:, 2]
        dots["colorA"] = colors[:, 3]
        del colors
    else:
        # TODO: look into converting this to color1
        colors = np.full(len(mesh.loops) * 4, 0xFF, dtype=np.float32)
        colors = colors.reshape(len(mesh.loops), 4)
        dots["colorR"] = colors[:, 0]
        dots["colorG"] = colors[:, 1]
        dots["colorB"] = colors[:, 2]
        dots["colorA"] = colors[:, 3]

    # The particles of a cloth cage are its vertices: give all corners of a vertex the values of its first
    # corner, so no vertex is split in two (that would tear the cloth)
    if cloth.is_cage(blender_obj.data.prim_properties.imported_cloth_id) and len(dots):
        loop_vertices = dots["vertex_index"].astype(np.int64)
        first_loop = np.empty(loop_vertices.max() + 1, dtype=np.int64)
        first_loop[loop_vertices[::-1]] = np.arange(len(loop_vertices))[::-1]
        dots = dots[first_loop[loop_vertices]]

    # Calculate triangles and sort them into primitives.
    mesh.calc_loop_triangles()
    loop_indices = np.empty(len(mesh.loop_triangles) * 3, dtype=np.uint32)
    mesh.loop_triangles.foreach_get("loops", loop_indices)

    prim_dots = dots[loop_indices]
    prim_dots, prim_mesh.indices = np.unique(prim_dots, return_inverse=True)
    prim_mesh.indices = prim_mesh.indices.tolist()
    prim_mesh.vertexBuffer.vertices = [0] * len(prim_dots)

    blender_idxs = prim_dots["vertex_index"]
    prim_mesh.source_vertex_indices = blender_idxs

    positions = np.empty((len(prim_dots), 4), dtype=np.float32)
    positions[:, 0] = locs[blender_idxs, 0]
    positions[:, 1] = locs[blender_idxs, 1]
    positions[:, 2] = locs[blender_idxs, 2]
    positions[:, 3] = locs[blender_idxs, 3]

    prim_mesh.imported_keys = get_imported_keys(mesh, blender_idxs, positions, matrix)
    prim_mesh.object_matrix = np.array(matrix)

    normals = np.empty((len(prim_dots), 4), dtype=np.float32)
    normals[:, 0] = prim_dots["nx"]
    normals[:, 1] = prim_dots["ny"]
    normals[:, 2] = prim_dots["nz"]
    normals[:, 3] = 1 / 255

    tangents = np.empty((len(prim_dots), 4), dtype=np.float32)
    tangents[:, 0] = prim_dots["tx"]
    tangents[:, 1] = prim_dots["ty"]
    tangents[:, 2] = prim_dots["tz"]
    tangents[:, 3] = 1 / 255

    bitangents = np.empty((len(prim_dots), 4), dtype=np.float32)
    bitangents[:, 0] = prim_dots["bx"]
    bitangents[:, 1] = prim_dots["by"]
    bitangents[:, 2] = prim_dots["bz"]
    bitangents[:, 3] = 1 / 255

    uvs = np.empty((len(mesh.uv_layers), len(prim_dots), 2), dtype=np.float32)
    for tex_coord_i in range(len(mesh.uv_layers)):
        uvs[tex_coord_i, :, 0] = prim_dots["uv%dx" % tex_coord_i]
        uvs[tex_coord_i, :, 1] = prim_dots["uv%dy" % tex_coord_i]

    colors = np.empty((len(prim_dots), 4), dtype=np.float32)
    colors[:, 0] = prim_dots["colorR"]
    colors[:, 1] = prim_dots["colorG"]
    colors[:, 2] = prim_dots["colorB"]
    colors[:, 3] = prim_dots["colorA"]

    from ..file_vtxd import bl_vtxd

    prim_mesh.vtxd_colors = bl_vtxd.vertex_colors(mesh, blender_idxs)

    linked_bones = None
    if linked:
        linked_bones = get_linked_bones(mesh, vertex_influences)[blender_idxs]

    for i, vertex in enumerate(prim_mesh.vertexBuffer.vertices):
        vertex = format.Vertex()
        vertex.position = positions[i]
        if linked_bones is not None:
            vertex.position = [float(c) for c in positions[i][:3]] + [float(linked_bones[i])]
        vertex.normal = normals[i]
        vertex.tangent = tangents[i]
        vertex.bitangent = bitangents[i]
        if len(mesh.uv_layers):
            vertex.uv = [uvs[tex_coord_i, i] for tex_coord_i in range(len(mesh.uv_layers))]
        vertex.color = np.round(colors[i] * 255).astype("uint8").tolist()
        if vertex_influences is not None and not linked:
            format.PrimMeshWeighted.pack_weights(
                vertex, vertex_influences[blender_idxs[i]], format.max_influences(game)
            )
        prim_mesh.vertexBuffer.vertices[i] = vertex

    if vertex_influences is not None and not linked:
        unweighted = sum(1 for influences in vertex_influences if not influences)
        if unweighted:
            print(
                '"%s": %d vertices have no bone weights, they follow the root bone'
                % (blender_obj.name, unweighted)
            )

    prim_mesh.collision.tri_per_chunk = max_tris_per_chunk

    if export_scene:
        if export_materials_textures:
            material_id = -1
            first_material_found = False
            for slot in blender_obj.material_slots:
                if slot.material != None:
                    for n in slot.material.node_tree.nodes:
                        if n.type == "BSDF_PRINCIPLED":
                            if not first_material_found:
                                if slot.material.name in materials:
                                    material_id = materials[slot.material.name]["index"]
                                    first_material_found = True
                                else:
                                    material = {}
                                    material[
                                        "material"
                                    ] = (
                                        slot.material.prim_material_properties.prim_materials
                                    )
                                    material[
                                        "floats"
                                    ] = (
                                        slot.material.prim_material_properties.material_float_values
                                    )
                                    material[
                                        "colors"
                                    ] = (
                                        slot.material.prim_material_properties.material_color_values
                                    )
                                    material[
                                        "ERES"
                                    ] = (
                                        slot.material.prim_material_properties.material_eres_value
                                    )
                                    material[
                                        "instance_flags"
                                    ] = (
                                        slot.material.prim_material_properties.material_instance_flags
                                    )
                                    material[
                                        "class_flags"
                                    ] = (
                                        slot.material.prim_material_properties.material_class_flags
                                    )
                                    if "Base Color" in n.inputs:
                                        for l in n.inputs["Base Color"].links:
                                            if l.from_node.type == "TEX_IMAGE":
                                                # print("Diffuse Image Texture Found:", l.from_node.image.name)
                                                ioi_path = (
                                                    "[assembly:/_pro/environment/textures/"
                                                    + collection_name
                                                    + "/"
                                                    + slot.material.name.replace(
                                                        ".", "_"
                                                    )
                                                    + ".texture?/diffuse.tex](ascolormap)"
                                                )
                                                ioi_path_text = ioi_path + ".pc_tex"
                                                ioi_path_texd = (
                                                    ioi_path + ".pc_mipblock1"
                                                )
                                                (
                                                    ioi_path_text,
                                                    ioi_hash_text,
                                                ) = get_ioi_path_and_hash(ioi_path_text)
                                                (
                                                    ioi_path_texd,
                                                    ioi_hash_texd,
                                                ) = get_ioi_path_and_hash(ioi_path_texd)
                                                material["diffuse"] = ioi_path_text
                                                # print("IOI Hash TEXT:", ioi_hash_text, ",", ioi_path_text)
                                                # print("IOI Hash TEXD:", ioi_hash_texd, ",", ioi_path_texd)
                                                hash_list_entry_key = (
                                                    ioi_hash_text + ".TEXT"
                                                )
                                                if (
                                                    hash_list_entry_key
                                                    not in hash_list_entries
                                                ):
                                                    hash_list_entries[
                                                        hash_list_entry_key
                                                    ] = ioi_path_text
                                                hash_list_entry_key = (
                                                    ioi_hash_texd + ".TEXD"
                                                )
                                                if (
                                                    hash_list_entry_key
                                                    not in hash_list_entries
                                                ):
                                                    hash_list_entries[
                                                        hash_list_entry_key
                                                    ] = ioi_path_texd
                                                texture_filename = (
                                                    ioi_hash_text
                                                    + "~"
                                                    + ioi_hash_texd
                                                    + ".texture.tga"
                                                )
                                                image_texture = bpy.data.images[
                                                    l.from_node.image.name
                                                ]
                                                if image_texture.has_data:
                                                    texture_output_path = (
                                                        export_dir
                                                        + os.sep.encode()
                                                        + texture_filename.encode()
                                                    )
                                                    image_texture.save_render(
                                                        texture_output_path
                                                    )
                                                    text_texd_scale = int(
                                                        image_texture.size[0]
                                                    ) * int(image_texture.size[1])
                                                    write_texture_meta(
                                                        texture_output_path + b".meta",
                                                        text_texd_scale,
                                                        b"\x49",
                                                    )
                                    if "Normal" in n.inputs:
                                        for l in n.inputs["Normal"].links:
                                            if l.from_node.type == "NORMAL_MAP":
                                                if "Color" in l.from_node.inputs:
                                                    for ln in l.from_node.inputs[
                                                        "Color"
                                                    ].links:
                                                        if (
                                                            ln.from_node.type
                                                            == "TEX_IMAGE"
                                                        ):
                                                            # print("Normal Image Texture Found:", ln.from_node.image.name)
                                                            ioi_path = (
                                                                "[assembly:/_pro/environment/textures/"
                                                                + collection_name
                                                                + "/"
                                                                + slot.material.name.replace(
                                                                    ".", "_"
                                                                )
                                                                + ".texture?/normal.tex](asnormalmap)"
                                                            )
                                                            ioi_path_text = (
                                                                ioi_path + ".pc_tex"
                                                            )
                                                            ioi_path_texd = (
                                                                ioi_path
                                                                + ".pc_mipblock1"
                                                            )
                                                            (
                                                                ioi_path_text,
                                                                ioi_hash_text,
                                                            ) = get_ioi_path_and_hash(
                                                                ioi_path_text
                                                            )
                                                            (
                                                                ioi_path_texd,
                                                                ioi_hash_texd,
                                                            ) = get_ioi_path_and_hash(
                                                                ioi_path_texd
                                                            )
                                                            material[
                                                                "normal"
                                                            ] = ioi_path_text
                                                            # print("IOI Hash TEXT:", ioi_hash_text, ",", ioi_path_text)
                                                            # print("IOI Hash TEXD:", ioi_hash_texd, ",", ioi_path_texd)
                                                            hash_list_entry_key = (
                                                                ioi_hash_text + ".TEXT"
                                                            )
                                                            if (
                                                                hash_list_entry_key
                                                                not in hash_list_entries
                                                            ):
                                                                hash_list_entries[
                                                                    hash_list_entry_key
                                                                ] = ioi_path_text
                                                            hash_list_entry_key = (
                                                                ioi_hash_texd + ".TEXD"
                                                            )
                                                            if (
                                                                hash_list_entry_key
                                                                not in hash_list_entries
                                                            ):
                                                                hash_list_entries[
                                                                    hash_list_entry_key
                                                                ] = ioi_path_texd
                                                            texture_filename = (
                                                                ioi_hash_text
                                                                + "~"
                                                                + ioi_hash_texd
                                                                + ".texture.tga"
                                                            )
                                                            image_texture = bpy.data.images[
                                                                ln.from_node.image.name
                                                            ]
                                                            if image_texture.has_data:
                                                                texture_output_path = (
                                                                    export_dir
                                                                    + os.sep.encode()
                                                                    + texture_filename.encode()
                                                                )
                                                                image_texture.save_render(
                                                                    texture_output_path
                                                                )
                                                                text_texd_scale = int(
                                                                    image_texture.size[
                                                                        0
                                                                    ]
                                                                ) * int(
                                                                    image_texture.size[
                                                                        1
                                                                    ]
                                                                )
                                                                write_texture_meta(
                                                                    texture_output_path
                                                                    + b".meta",
                                                                    text_texd_scale,
                                                                    b"\x55",
                                                                )
                                    # specular_node = None
                                    if bpy.app.version >= (4, 0, 0):
                                        specular_node = n.inputs["Specular IOR Level"]
                                    else:
                                        specular_node = n.inputs["Specular"]
                                    if specular_node:
                                        for l in specular_node.links:
                                            if l.from_node.type == "TEX_IMAGE":
                                                # print("Specular Image Texture Found:", l.from_node.image.name)
                                                ioi_path = (
                                                    "[assembly:/_pro/environment/textures/"
                                                    + collection_name
                                                    + "/"
                                                    + slot.material.name.replace(
                                                        ".", "_"
                                                    )
                                                    + ".texture?/specular.tex](ascolormap)"
                                                )
                                                ioi_path_text = ioi_path + ".pc_tex"
                                                ioi_path_texd = (
                                                    ioi_path + ".pc_mipblock1"
                                                )
                                                (
                                                    ioi_path_text,
                                                    ioi_hash_text,
                                                ) = get_ioi_path_and_hash(ioi_path_text)
                                                (
                                                    ioi_path_texd,
                                                    ioi_hash_texd,
                                                ) = get_ioi_path_and_hash(ioi_path_texd)
                                                material["specular"] = ioi_path_text
                                                # print("IOI Hash TEXT:", ioi_hash_text, ",", ioi_path_text)
                                                # print("IOI Hash TEXD:", ioi_hash_texd, ",", ioi_path_texd)
                                                hash_list_entry_key = (
                                                    ioi_hash_text + ".TEXT"
                                                )
                                                if (
                                                    hash_list_entry_key
                                                    not in hash_list_entries
                                                ):
                                                    hash_list_entries[
                                                        hash_list_entry_key
                                                    ] = ioi_path_text
                                                hash_list_entry_key = (
                                                    ioi_hash_texd + ".TEXD"
                                                )
                                                if (
                                                    hash_list_entry_key
                                                    not in hash_list_entries
                                                ):
                                                    hash_list_entries[
                                                        hash_list_entry_key
                                                    ] = ioi_path_texd
                                                texture_filename = (
                                                    ioi_hash_text
                                                    + "~"
                                                    + ioi_hash_texd
                                                    + ".texture.tga"
                                                )
                                                image_texture = bpy.data.images[
                                                    l.from_node.image.name
                                                ]
                                                if image_texture.has_data:
                                                    # print(len(image_texture.pixels))
                                                    # print(image_texture.size[0], image_texture.size[1])
                                                    texture_output_path = (
                                                        export_dir
                                                        + os.sep.encode()
                                                        + texture_filename.encode()
                                                    )
                                                    image_texture.save_render(
                                                        texture_output_path
                                                    )
                                                    text_texd_scale = int(
                                                        image_texture.size[0]
                                                    ) * int(image_texture.size[1])
                                                    write_texture_meta(
                                                        texture_output_path + b".meta",
                                                        text_texd_scale,
                                                        b"\x5A",
                                                    )
                                    first_material_found = True
                                    ioi_path = (
                                        "[assembly:/_pro/environment/materials/"
                                        + collection_name
                                        + "/"
                                        + slot.material.name.replace(".", "_")
                                        + ".mi].pc_mi"
                                    )
                                    ioi_path_entitytype = (
                                        "[assembly:/_pro/environment/materials/"
                                        + collection_name
                                        + "/"
                                        + slot.material.name.replace(".", "_")
                                        + ".mi].pc_entitytype"
                                    )
                                    ioi_path_entityblueprint = (
                                        "[assembly:/_pro/environment/materials/"
                                        + collection_name
                                        + "/"
                                        + slot.material.name.replace(".", "_")
                                        + ".mi].pc_entityblueprint"
                                    )
                                    ioi_path, ioi_hash = get_ioi_path_and_hash(ioi_path)
                                    (
                                        ioi_path_entitytype,
                                        ioi_hash_entitytype,
                                    ) = get_ioi_path_and_hash(ioi_path_entitytype)
                                    (
                                        ioi_path_entityblueprint,
                                        ioi_hash_entityblueprint,
                                    ) = get_ioi_path_and_hash(ioi_path_entityblueprint)
                                    # print("IOI Hash Material:", ioi_hash, ",", ioi_path)
                                    material_json_output_path = (
                                        export_dir
                                        + os.sep.encode()
                                        + ioi_hash.encode()
                                        + b".material.json"
                                    )
                                    material["ioi_path"] = ioi_path
                                    material[
                                        "ioi_path_entitytype"
                                    ] = ioi_path_entitytype
                                    material[
                                        "ioi_path_entityblueprint"
                                    ] = ioi_path_entityblueprint
                                    material["ioi_hash"] = ioi_hash
                                    material[
                                        "ioi_hash_entitytype"
                                    ] = ioi_hash_entitytype
                                    material[
                                        "ioi_hash_entityblueprint"
                                    ] = ioi_hash_entityblueprint
                                    material["name"] = (
                                        slot.material.name.replace(".", "_") + ".mi"
                                    )
                                    material["index"] = len(materials)
                                    # print(material)
                                    hash_list_entry_key = ioi_hash + ".MATI"
                                    if hash_list_entry_key not in hash_list_entries:
                                        hash_list_entries[
                                            hash_list_entry_key
                                        ] = ioi_path
                                    hash_list_entry_key_entitytype = (
                                        ioi_hash_entitytype + ".MATT"
                                    )
                                    if (
                                        hash_list_entry_key_entitytype
                                        not in hash_list_entries
                                    ):
                                        hash_list_entries[
                                            hash_list_entry_key_entitytype
                                        ] = ioi_path_entitytype
                                    hash_list_entry_key_entityblueprint = (
                                        ioi_hash_entityblueprint + ".MATB"
                                    )
                                    if (
                                        hash_list_entry_key_entityblueprint
                                        not in hash_list_entries
                                    ):
                                        hash_list_entries[
                                            hash_list_entry_key_entityblueprint
                                        ] = ioi_path_entityblueprint
                                    write_material_json(
                                        material_json_output_path,
                                        material,
                                        material_jsons,
                                    )
                                    materials[slot.material.name] = material
                                    material_id = materials[slot.material.name]["index"]

    return prim_mesh, material_id


def header_property_flags(collection, prim_meshes):
    properties = collection.prim_collection_properties
    flags = properties.imported_header_flags & ~HEADER_FLAGS_WRITTEN_FROM_PROPERTIES
    if properties.has_frames:
        flags |= HEADER_FLAG_HAS_FRAMES
    if any(m.prim_object.properties.isHighResolution() for m in prim_meshes):
        flags |= HEADER_FLAG_HIGH_RESOLUTION
    return flags


def get_imported_keys(mesh, blender_idxs, positions, matrix):
    """
    The imported PRIM vertex (1-based) of every exported vertex, and whether it moved since import,
    other than with its whole object. None when the mesh was not imported
    """
    names = (IMPORTED_VERTEX_INDEX, IMPORTED_POSITION)
    if any(name not in mesh.attributes or mesh.attributes[name].domain != "POINT" for name in names):
        return None
    keys = read_imported_indices(mesh)[blender_idxs]
    imported = read_vertex_attribute(mesh, IMPORTED_POSITION, "vector", 3, np.float32)[blender_idxs]
    if not is_identity(matrix):
        to_world = np.array(matrix)
        imported = imported @ to_world[:3, :3].T + to_world[:3, 3]
    moved = np.abs(imported - positions[:, :3]).max(axis=1) > 1e-5
    return keys, moved


def read_imported_indices(mesh):
    """The imported PRIM index of each vertex (1-based), 0 for vertices made in Blender"""
    keys = read_vertex_attribute(mesh, IMPORTED_VERTEX_INDEX, "value", 1, np.int32)
    if IMPORTED_VERTEX_CHECK in mesh.attributes and mesh.attributes[IMPORTED_VERTEX_CHECK].domain == "POINT":
        check = read_vertex_attribute(mesh, IMPORTED_VERTEX_CHECK, "value", 1, np.int32)
        keys = np.where(check == vertex_check(keys), keys, 0)
    return keys


def read_vertex_attribute(mesh, name, field, width, dtype):
    values = np.empty(len(mesh.vertices) * width, dtype=dtype)
    mesh.attributes[name].data.foreach_get(field, values)
    return values.reshape(len(mesh.vertices), width) if width > 1 else values


def is_identity(matrix):
    return np.abs(np.array(matrix) - np.eye(4)).max() < 1e-6


def get_imported_frames(mesh, matrix):
    """
    Imported (has_frame, normals, tangents, bitangents) per vertex, rotated where the surface turned and
    by the object's transform. The mesh is still without that transform
    """
    names = (IMPORTED_VERTEX_INDEX, IMPORTED_POSITION) + IMPORTED_FRAME
    if any(name not in mesh.attributes or mesh.attributes[name].domain != "POINT" for name in names):
        return None

    keys = read_imported_indices(mesh)
    has_frame = np.zeros(len(keys), dtype=bool)
    has_frame[np.unique(keys, return_index=True)[1]] = True
    has_frame &= keys > 0

    # mesh.vertices rather than the "position" attribute, which Blender only has from 3.5
    positions = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", positions)
    positions = positions.reshape(-1, 3).astype(np.float64)
    imported_positions = read_vertex_attribute(mesh, IMPORTED_POSITION, "vector", 3, np.float32).astype(np.float64)
    imported_positions[keys <= 0] = positions[keys <= 0]
    frames = [read_vertex_attribute(mesh, name, "vector", 3, np.float32).astype(np.float64) for name in IMPORTED_FRAME]

    mesh.calc_loop_triangles()
    triangles = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int64)
    mesh.loop_triangles.foreach_get("vertices", triangles)
    triangles = triangles.reshape(-1, 3)

    before = area_weighted_normals(imported_positions, triangles)
    after = area_weighted_normals(positions, triangles)
    turned = np.nonzero(has_frame & ((before * after).sum(1) < 1 - FRAME_TURN_EPSILON))[0]
    if len(turned):
        rotations = rotations_between(before[turned], after[turned])
        for frame in frames:
            frame[turned] = np.clip(np.einsum("nij,nj->ni", rotations, frame[turned]), -1, 1)

    if not is_identity(matrix):
        linear = np.array(matrix)[:3, :3]
        # normals stay perpendicular to the surface under uneven scale, tangents stay along it
        across = np.linalg.inv(linear).T if abs(np.linalg.det(linear)) > 1e-12 else linear
        for i, turn in enumerate((across, linear, linear)):
            frame = frames[i] @ turn.T
            length = np.linalg.norm(frame, axis=1, keepdims=True)
            frames[i] = frame / np.where(length > 0, length, 1)

    return (has_frame, *frames)


def area_weighted_normals(positions, triangles):
    corners = positions[triangles]
    face_normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normals = np.zeros_like(positions)
    for corner in range(3):
        np.add.at(normals, triangles[:, corner], face_normals)
    length = np.linalg.norm(normals, axis=1, keepdims=True)
    return normals / np.where(length > 0, length, 1)


def rotations_between(a, b):
    """Per-row rotation matrices taking unit vectors a onto b (Rodrigues)."""
    v = np.cross(a, b)
    c = (a * b).sum(1)
    k = np.zeros((len(a), 3, 3))
    k[:, 0, 1], k[:, 0, 2], k[:, 1, 2] = -v[:, 2], v[:, 1], -v[:, 0]
    k[:, 1, 0], k[:, 2, 0], k[:, 2, 1] = v[:, 2], -v[:, 1], v[:, 0]
    scale = (1 / (1 + np.clip(c, -0.999999, None)))[:, None, None]
    return np.eye(3)[None] + k + k @ k * scale


def is_linked(collection, objects):
    """A collection exports as a linked prim, whose parts each follow a bone, if it was imported as one"""
    if collection.prim_collection_properties.is_linked:
        return True
    return any(ob.data.prim_properties.prim_subtype == "Linked" for ob in objects)


def get_linked_bones(mesh, vertex_influences):
    """
    The bone of each vertex of a linked mesh: its strongest vertex group's, else the one it was
    imported with, else the root
    """
    bones = np.zeros(len(mesh.vertices), dtype=np.int32)
    if LINKED_BONE in mesh.attributes and mesh.attributes[LINKED_BONE].domain == "POINT":
        bones = read_vertex_attribute(mesh, LINKED_BONE, "value", 1, np.int32).copy()
    if vertex_influences is not None:
        for i, influences in enumerate(vertex_influences):
            if influences:
                bones[i] = max(influences, key=lambda x: x[1])[0]
    return bones


def is_weighted(collection, objects):
    """A collection exports as a weighted prim if it was imported as one or is rigged"""
    if collection.prim_collection_properties.is_weighted:
        return True
    return any(
        m.type == "ARMATURE" and m.object for ob in objects for m in ob.modifiers
    )


def get_bone_lookup(objects):
    """
    Returns the BORG bone index of every bone name, from the armature the meshes are bound to.
    None when there is no such armature
    """
    armatures = [
        m.object
        for ob in objects
        for m in ob.modifiers
        if m.type == "ARMATURE" and m.object and m.object.type == "ARMATURE"
    ]
    for arma in armatures:
        order = arma.data.get("glacier_bone_order")
        if order:
            return {name: i for i, name in enumerate(order)}

    # Meshes imported with a BoneRig have a vertex group for every bone, in BORG order
    for arma in armatures:
        bone_names = {bone.name for bone in arma.data.bones}
        for ob in objects:
            names = [vg.name for vg in ob.vertex_groups]
            if len(names) == len(bone_names) and set(names) == bone_names:
                return {name: i for i, name in enumerate(names)}
    return None


def get_positions(mesh, matrix):
    # read the vertex locations
    locs = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    source = mesh.vertices

    for vert in source:
        vert.co = matrix @ vert.co

    source.foreach_get("co", locs)
    locs = locs.reshape(len(mesh.vertices), 3)
    locs = np.c_[locs, np.ones(len(mesh.vertices), dtype=int)]

    return locs


def get_normals(mesh):
    """Get normal for each loop."""
    normals = np.empty(len(mesh.loops) * 3, dtype=np.float32)
    
    if bpy.app.version < (4, 1, 0):
        mesh.calc_normals_split()
    
    mesh.loops.foreach_get("normal", normals)

    normals = normals.reshape(len(mesh.loops), 3)

    for ns in normals:
        is_zero = ~ns.any()
        ns[is_zero, 2] = 1

    return normals


def get_tangents(mesh):
    """Get an array of the tangent for each loop."""
    tangents = np.empty(len(mesh.loops) * 3, dtype=np.float32)
    mesh.loops.foreach_get("tangent", tangents)
    tangents = tangents.reshape(len(mesh.loops), 3)
    tangents = np.c_[tangents, np.ones(len(mesh.loops), dtype=int)]

    return tangents


def get_bitangents(mesh):
    """Get an array of the tangent for each loop."""
    bitangents = np.empty(len(mesh.loops) * 3, dtype=np.float32)
    mesh.loops.foreach_get("bitangent", bitangents)
    bitangents = bitangents.reshape(len(mesh.loops), 3)
    bitangents = np.c_[bitangents, np.ones(len(mesh.loops), dtype=int)]

    return bitangents


def get_uvs(mesh, uv_i):
    layer = mesh.uv_layers[uv_i]
    uvs = np.empty(len(mesh.loops) * 2, dtype=np.float32)
    layer.data.foreach_get("uv", uvs)
    uvs = uvs.reshape(len(mesh.loops), 2)

    # u,v -> u,1-v
    uvs[:, 1] *= -1
    uvs[:, 1] += 1

    return uvs


def get_corner_color_layer(mesh):
    return next((a for a in mesh.color_attributes if a.domain == "CORNER"), None)


def get_colors(mesh, layer):
    colors = np.empty(len(mesh.loops) * 4, dtype=np.float32)
    layer.data.foreach_get("color", colors)
    colors = colors.reshape(len(mesh.loops), 4)
    return colors


def bitArrToInt(arr):
    lod_str = ""
    for bit in arr:
        if bit:
            lod_str = "1" + lod_str
        else:
            lod_str = "0" + lod_str
    return int(lod_str, 2)


def triangulate_object(obj):
    me = obj.data
    bm = bmesh.new()
    bm.from_mesh(me)

    bmesh.ops.triangulate(bm, faces=bm.faces[:])

    bm.to_mesh(me)
    bm.free()


class ClothSource:
    """The cloth properties of a mesh, read before the exporter restores the mesh"""

    def __init__(self, properties, name):
        self.name = name
        self.mesh_index = properties.imported_mesh_index
        self.cloth_id = properties.imported_cloth_id
        self.data = bytes.fromhex(properties.imported_cloth_data)
        self.vertex_count = properties.imported_cloth_vertex_count
        self.particles = parse_numbers(properties.imported_cloth_particles)
        self.topology = properties.imported_cloth_topology
        self.cages = sorted(set(parse_numbers(properties.cloth_cages)))
        self.imported_cages = parse_numbers(properties.imported_cloth_cages)


def parse_numbers(text):
    return [int(k) for k in text.replace(" ", "").split(",") if k.strip().isdigit()]


def save_prim_cloth(sub_mesh, source):
    if not source.data:
        return
    if len(sub_mesh.vertexBuffer.vertices) != source.vertex_count:
        print("Dropping cloth data: vertex count changed since import")
        return
    sub_mesh.cloth = format.ClothData()
    sub_mesh.cloth.cloth_data = list(source.data)


class Cage:
    """A cloth cage being exported: its particles and constraints, and how its imported particles map to them"""

    def __init__(self, prim_obj, source):
        self.prim_obj = prim_obj
        self.number = cloth.cage_number(source.cloth_id)
        sub_mesh = prim_obj.sub_mesh
        vertices = sub_mesh.vertexBuffer.vertices
        colors = [tuple(v.color) for v in vertices]
        positions = np.array([v.position[:3] for v in vertices], dtype=np.float64)
        tris = cloth.triangles(sub_mesh.indices)
        self.order = cloth.particle_order(colors)
        particle_of = {v: p for p, v in enumerate(self.order)}
        self.positions = positions[self.order]
        fixed = [v for v in range(len(vertices)) if colors[v][2] == 0]

        self.settings, self.mask = cloth.DEFAULT_SETTINGS, 0
        imported = None
        if source.data and source.vertex_count and len(source.particles) == source.vertex_count:
            self.settings, imported, self.mask = cloth.read_cage(source.data, source.vertex_count)
        elif source.data and source.vertex_count:
            self.settings, _, self.mask = cloth.read_cage(source.data, source.vertex_count)
        self.imported_count = len(imported) if imported else 0

        # imported particle -> particle now, through the imported vertex index of each vertex
        keys = getattr(sub_mesh, "imported_keys", None)
        keys = keys[0] if keys is not None else np.zeros(len(vertices), dtype=np.int32)
        vertex_of_key = {}
        for v, key in enumerate(keys):
            vertex_of_key.setdefault(int(key) - 1, v)
        self.from_imported = {}
        hint = {}
        if imported:
            for old, key in enumerate(source.particles):
                if key in vertex_of_key:
                    self.from_imported[old] = particle_of[vertex_of_key[key]]
            for old, constraint in enumerate(imported):
                for slot, other in enumerate(constraint):
                    if other != cloth.NONE and old in self.from_imported and other in self.from_imported:
                        hint[(self.order[self.from_imported[old]], self.order[self.from_imported[other]])] = slot

        slots, missed, left = cloth.neighbour_slots(tris, hint)
        quads, _ = cloth.pair_triangles(tris)
        unchanged = (
            imported
            and len(self.from_imported) == len(imported) == len(vertices)
            and cloth.topology(tris, [int(k) - 1 for k in keys]) == source.topology
        )
        if unchanged:
            self.constraints = [None] * len(imported)
            for old, constraint in enumerate(imported):
                self.constraints[self.from_imported[old]] = tuple(
                    cloth.NONE if other == cloth.NONE else self.from_imported[other] for other in constraint
                )
        else:
            self.constraints = cloth.rotate_grid(
                cloth.constraints_from_slots(self.order, slots),
                len(fixed),
                set(self.from_imported.values()) if hint else (),
            )
            print(
                "Cloth cage %d: built its constraints from its %d quads%s%s"
                % (
                    self.number,
                    len(quads),
                    ", %d triangles are not in a quad and are left out" % left if left else "",
                    ", %d constraints are left out around vertices that are not in 4 quads" % missed
                    if missed
                    else "",
                )
            )
        if not fixed:
            print("Cloth cage %d has no vertex with blue 0, nothing holds it to the body" % self.number)
        split = len(vertices) - len(np.unique(positions.round(6), axis=0))
        if split:
            print(
                "Cloth cage %d: %d vertices share their position with another vertex, and the cloth tears there."
                " Merge them (Mesh > Clean Up > Merge by Distance)" % (self.number, split)
            )
        self.quads = np.array([[particle_of[v] for v in q] for q in quads], dtype=np.int64).reshape(-1, 4)
        self.neighbours = [set(c) for c in self.constraints]

    def write(self, mask):
        sub_mesh = self.prim_obj.sub_mesh
        sub_mesh.cloth = format.ClothData()
        sub_mesh.cloth.cloth_data = list(cloth.write_cage(self.settings, self.constraints, mask))


def save_cloth(cloth_meshes):
    """
    Cloth cages get their settings, their constraints (rebuilt from their quads when the cage changed) and
    which meshes follow them. Meshes that follow cloth get a cloth id for the set of cages they follow, and a
    record per vertex: vertices that did not move keep their imported record, the others are bound to the
    nearest cage quad
    """
    cages = {}
    for prim_obj, source in cloth_meshes:
        if not cloth.is_cage(source.cloth_id):
            continue
        number = cloth.cage_number(source.cloth_id)
        if number == 0 or number in cages:
            print(
                "%s: dropping its cloth, cloth cage number %d is %s"
                % (source.name, number, "not allowed" if number == 0 else "used by another cage")
            )
            prim_obj.cloth_id = format.PrimMeshClothId(0)
            continue
        cages[number] = Cage(prim_obj, source)

    followers = []
    for prim_obj, source in cloth_meshes:
        if cloth.is_cage(source.cloth_id):
            continue
        if not source.cages:
            save_prim_cloth(prim_obj.sub_mesh, source)
            continue
        missing = [n for n in source.cages if n not in cages]
        if missing:
            print(
                "%s: dropping its cloth, there is no cloth cage %s"
                % (source.name, ", ".join(str(n) for n in missing))
            )
            prim_obj.cloth_id = format.PrimMeshClothId(0)
            continue
        followers.append((prim_obj, source))

    # a cloth id for each set of cages, keeping the imported ones where they still fit
    reserved = set()
    for cage in cages.values():
        reserved.update(k + 1 for k in range(32) if cage.mask >> k & 1)
    set_of_id = {}
    id_of_set = {}
    for prim_obj, source in followers:
        cage_set = tuple(source.cages)
        if cage_set in id_of_set:
            continue
        if 1 <= source.cloth_id <= 32 and source.cloth_id not in set_of_id:
            cloth_id = source.cloth_id
        else:
            free = [k for k in range(1, 33) if k not in set_of_id]
            unreserved = [k for k in free if k not in reserved]
            if not free:
                print("%s: dropping its cloth, too many sets of cloth cages" % source.name)
                continue
            cloth_id = (unreserved or free)[0]
        set_of_id[cloth_id] = cage_set
        id_of_set[cage_set] = cloth_id

    used = sum(1 << (k - 1) for k in set_of_id)
    for number, cage in cages.items():
        mask = cage.mask & ~used
        for cloth_id, cage_set in set_of_id.items():
            if number in cage_set:
                mask |= 1 << (cloth_id - 1)
        cage.write(mask)

    for prim_obj, source in followers:
        cage_set = tuple(source.cages)
        if cage_set not in id_of_set:
            prim_obj.cloth_id = format.PrimMeshClothId(0)
            continue
        prim_obj.cloth_id = format.PrimMeshClothId(id_of_set[cage_set])
        save_follower(prim_obj, source, [cages[n] for n in cage_set], cages)


def save_follower(prim_obj, source, followed, cages):
    """The records of a mesh that follows the cages followed"""
    particles, quads, offset, neighbours = [], [], {}, []
    for cage in followed:
        offset[cage.number] = sum(len(p) for p in particles)
        quads.append(cage.quads + offset[cage.number])
        particles.append(cage.positions)
        neighbours.extend({k + offset[cage.number] for k in n if k != cloth.NONE} for n in cage.neighbours)
    particles = np.concatenate(particles)
    quads = np.concatenate(quads)

    # imported particle index -> particle index now
    from_imported = {}
    start = 0
    for number in source.imported_cages:
        cage = cages.get(number)
        if cage is None or not cage.imported_count:
            from_imported = None
            break
        if number in offset:
            for old, new in cage.from_imported.items():
                from_imported[start + old] = offset[number] + new
        start += cage.imported_count

    sub_mesh = prim_obj.sub_mesh
    vertices = sub_mesh.vertexBuffer.vertices
    points = np.array([v.position[:3] for v in vertices], dtype=np.float64)
    blues = [int(v.color[2]) for v in vertices]
    imported = []
    if from_imported is not None and source.data and len(source.data) == cloth.RECORD.size * source.vertex_count:
        imported = cloth.read_records(source.data, source.vertex_count)
    keys = getattr(sub_mesh, "imported_keys", None)
    if keys is None:
        keys = (np.zeros(len(vertices), dtype=np.int32), np.ones(len(vertices), dtype=bool))
    keys, moved = keys
    # a mesh that was moved as an object still fits its cages only if they moved with it
    if any(np.abs(cage.prim_obj.sub_mesh.object_matrix - sub_mesh.object_matrix).max() > 1e-5 for cage in followed):
        moved = np.ones_like(moved)

    extras = default_cloth_extras(points, keys, imported)
    records = [None] * len(vertices)
    for i in range(len(vertices)):
        if not (0 < keys[i] <= len(imported)) or moved[i]:
            continue
        record = imported[keys[i] - 1]
        if record[0] == 0xFFFF or blues[i] == 0:
            records[i] = cloth.UNBOUND
            continue
        corners = [from_imported.get(k) for k in record[:4]]
        if None in corners or any(b not in neighbours[a] for a in corners for b in corners if a != b):
            continue
        records[i] = tuple(corners) + record[4:8] + (blues[i], blues[i]) + record[10:]
    todo = [i for i, r in enumerate(records) if r is None]
    if todo:
        bound, too_far = cloth.bind(
            points[todo],
            [blues[i] for i in todo],
            [extras[i] for i in todo],
            particles,
            quads,
            CLOTH_MAX_DISTANCE,
        )
        for i, record in zip(todo, bound):
            records[i] = record
        print(
            "%s: bound %d vertices to its cloth cages%s"
            % (
                source.name,
                sum(1 for r in bound if r[0] != 0xFFFF),
                ", %d are too far from them and do not follow the cloth" % too_far if too_far else "",
            )
        )
    sub_mesh.cloth = format.ClothData()
    sub_mesh.cloth.cloth_data = list(cloth.write_records(records))


# How far from its cloth cage a vertex can be and still follow it
CLOTH_MAX_DISTANCE = 0.1


def default_cloth_extras(points, keys, imported):
    """The last two record bytes for each vertex: its imported ones, else those of the nearest imported vertex"""
    extras = [(0xFF, 0xFF)] * len(points)
    known = [
        i
        for i in range(len(points))
        if 0 < keys[i] <= len(imported) and imported[keys[i] - 1][0] != 0xFFFF
    ]
    if not known:
        return extras
    for i in known:
        extras[i] = imported[keys[i] - 1][10:12]
    if all(extras[i] == (0xFF, 0xFF) for i in known):
        return extras
    known_points = points[known]
    for i in range(len(points)):
        if extras[i] == (0xFF, 0xFF) and not (0 < keys[i] <= len(imported)):
            nearest = known[int(np.linalg.norm(known_points - points[i], axis=1).argmin())]
            extras[i] = extras[nearest]
    return extras


def save_prim_hitboxes(prim_mesh, bounds):
    """Builds the BoxColi entries: each chunk's triangle extents, quantized to bytes within bounds"""
    positions = np.array(
        [v.position[:3] for v in prim_mesh.vertexBuffer.vertices], dtype=np.float64
    )
    triangles = np.array(prim_mesh.indices, dtype=np.int64).reshape(-1, 3)
    bb_min = np.array(bounds[0], dtype=np.float64)
    bb_diff = np.array(bounds[1], dtype=np.float64) - bb_min
    tri_per_chunk = prim_mesh.collision.tri_per_chunk
    prim_mesh.collision.box_entries = []
    for start in range(0, len(triangles), tri_per_chunk):
        corners = positions[triangles[start : start + tri_per_chunk].ravel()]
        coli_min = (corners.min(0) - bb_min) * 255
        coli_max = (corners.max(0) - bb_min) * 255
        entry = format.BoxColiEntry()
        for i in range(3):
            entry.min[i] = int(round(coli_min[i] / bb_diff[i])) if bb_diff[i] != 0 else 0
            entry.max[i] = int(round(coli_max[i] / bb_diff[i])) if bb_diff[i] != 0 else 0
        prim_mesh.collision.box_entries.append(entry)


def compare_x_axis(a, b):
    max_a = np.max([a[0].position[0], a[1].position[0], a[2].position[0]])
    max_b = np.max([b[0].position[0], b[1].position[0], b[2].position[0]])
    if max_a > max_b:
        return 1
    elif max_a < max_b:
        return -1
    else:
        return 0


def compare_y_axis(a, b):
    max_a = np.max([a[0].position[1], a[1].position[1], a[2].position[1]])
    max_b = np.max([b[0].position[1], b[1].position[1], b[2].position[1]])
    if max_a > max_b:
        return 1
    elif max_a < max_b:
        return -1
    else:
        return 0


def compare_z_axis(a, b):
    max_a = np.max([a[0].position[2], a[1].position[2], a[2].position[2]])
    max_b = np.max([b[0].position[2], b[1].position[2], b[2].position[2]])
    if max_a > max_b:
        return 1
    elif max_a < max_b:
        return -1
    else:
        return 0


def get_vertices_and_indices(blender_obj):
    if len(blender_obj.modifiers) == 0:
        mesh = blender_obj.to_mesh()
    else:
        depsgraph = bpy.context.evaluated_depsgraph_get()
        mesh_owner = blender_obj.evaluated_get(depsgraph)
        mesh = mesh_owner.to_mesh(preserve_all_data_layers=True, depsgraph=depsgraph)

    locs = get_positions(mesh, get_mesh_matrix(blender_obj))

    dot_fields = [("vertex_index", np.uint32)]

    dots = np.empty(len(mesh.loops), dtype=np.dtype(dot_fields))

    vidxs = np.empty(len(mesh.loops))
    mesh.loops.foreach_get("vertex_index", vidxs)
    dots["vertex_index"] = vidxs
    del vidxs

    # Calculate triangles and sort them into primitives.
    mesh.calc_loop_triangles()
    loop_indices = np.empty(len(mesh.loop_triangles) * 3, dtype=np.uint32)
    mesh.loop_triangles.foreach_get("loops", loop_indices)

    prim_dots = dots[loop_indices]
    prim_dots, indices = np.unique(prim_dots, return_inverse=True)
    indices = indices.tolist()

    blender_idxs = prim_dots["vertex_index"]
    vertices = np.empty((len(prim_dots), 3), dtype=np.float32)
    vertices[:, 0] = locs[blender_idxs, 0]
    vertices[:, 1] = locs[blender_idxs, 1]
    vertices[:, 2] = locs[blender_idxs, 2]
    vertices = vertices.tolist()
    vertices = [i for v in vertices for i in v]

    return vertices, indices


def write_texture_meta(output_path, texture_size, format):
    meta_data = b"\x00\x00\x00\x00\x48\x00\x00\x00"
    meta_data += format
    meta_data += b"\x00\x01"
    scaling = b"\x00\x00\x00\x00\x00"
    if texture_size == 32768 or texture_size == 65536:
        scaling = b"\x01\x01\x00\x00\x00"
    elif texture_size == 131072 or texture_size == 262144:
        scaling = b"\x02\x02\x00\x00\x00"
    elif texture_size == 524288 or texture_size == 1048576:
        scaling = b"\x03\x03\x00\x00\x00"
    elif texture_size == 2097152 or texture_size == 4194304:
        scaling = b"\x04\x04\x00\x00\x00"
    elif texture_size == 8388608 or texture_size == 16777216:
        scaling = b"\x05\x05\x00\x00\x00"
    meta_data += scaling
    with open(output_path, "wb") as f:
        f.write(meta_data)


def write_material_json(output_path, material, material_jsons):
    material_jsons_copy = copy.deepcopy(material_jsons)
    for t in material_jsons_copy.materials[material["material"]]["Material"][
        "Instance"
    ][0]["Binder"][0]["Texture"]:
        if "FriendlyName" in t:
            del t["FriendlyName"]
    for f in material_jsons_copy.materials[material["material"]]["Material"][
        "Instance"
    ][0]["Binder"][0]["Float Value"]:
        if "FriendlyName" in f:
            del f["FriendlyName"]
    for c in material_jsons_copy.materials[material["material"]]["Material"][
        "Instance"
    ][0]["Binder"][0]["Color"]:
        if "FriendlyName" in c:
            del c["FriendlyName"]
    # print("Writing material json for " + material["name"])
    for m in material_jsons_copy.materials:
        if m == material["material"]:
            material_json = material_jsons_copy.materials[m]
            material_json["MATI"] = material["ioi_path"]
            material_json["MATT"] = material["ioi_path_entitytype"]
            material_json["MATB"] = material["ioi_path_entityblueprint"]
            material_json["ERES"] = material["ERES"]
            material_json["Material"]["Instance"][0]["Name"] = material["name"]
            if "Texture" in material_json["Material"]["Instance"][0]["Binder"][0]:
                for t in material_json["Material"]["Instance"][0]["Binder"][0][
                    "Texture"
                ]:
                    if t["Texture Id"] == "diffuse":
                        if "diffuse" in material:
                            t["Texture Id"] = material["diffuse"]
                            print("Diffuse: " + material["diffuse"])
                        else:
                            t["Texture Id"] = ""
                    if t["Texture Id"] == "normal":
                        if "normal" in material:
                            t["Texture Id"] = material["normal"]
                        else:
                            t["Texture Id"] = ""
                    if t["Texture Id"] == "specular":
                        if "specular" in material:
                            t["Texture Id"] = material["specular"]
                        else:
                            t["Texture Id"] = ""
            for f in material["floats"]:
                if (
                    "Float Value"
                    in material_json["Material"]["Instance"][0]["Binder"][0]
                ):
                    for fv in material_json["Material"]["Instance"][0]["Binder"][0][
                        "Float Value"
                    ]:
                        if f.name == fv["Name"]:
                            fv["Value"] = f.value
            for c in material["colors"]:
                if "Color" in material_json["Material"]["Instance"][0]["Binder"][0]:
                    for cv in material_json["Material"]["Instance"][0]["Binder"][0][
                        "Color"
                    ]:
                        if c.name == cv["Name"]:
                            cv["Value"] = [c.value.r, c.value.g, c.value.b]

            # Flags section
            for flag in material["class_flags"]:
                material_json["Flags"]["Class"][flag["name"]] = (
                    True if flag["value"] == 1 else False
                )

            for flag in material["instance_flags"]:
                material_json["Flags"]["Instance"][flag["name"]] = (
                    True if flag["value"] == 1 else False
                )

            # Overrides section
            for texture_key, texture_id in material_json["Overrides"][
                "Texture"
            ].items():
                if texture_id in ["diffuse", "specular", "normal"]:
                    if texture_id in material:
                        material_json["Overrides"]["Texture"][texture_key] = material[
                            texture_id
                        ]
                    else:
                        material_json["Overrides"]["Texture"][texture_key] = ""
            for float_key in material_json["Overrides"]:
                if float_key in material["floats"]:
                    material_json["Overrides"][float_key] = material["floats"][
                        float_key
                    ].value
            for color_key, color_values in material_json["Overrides"]["Color"].items():
                if color_key in material["colors"]:
                    material_json["Overrides"]["Color"][color_key] = [
                        material["colors"][color_key].value.r,
                        material["colors"][color_key].value.g,
                        material["colors"][color_key].value.b,
                    ]

            with open(output_path, "w", encoding="utf-8") as f:
                json.dump(material_json, f, ensure_ascii=False, indent=4)


def get_ioi_path_and_hash(ioi_path):
    ioi_path = ioi_path.lower()
    ioi_hash = "00" + hashlib.md5(ioi_path.encode("utf-8")).hexdigest().upper()[2:16]
    return ioi_path, ioi_hash


def write_geomentity(
    collection, geom_export_path, geom_ioi_hash, prim_ioi_path, aloc_ioi_path
):
    geomentity_json = {
        "tempHash": geom_ioi_hash,
        "tbluHash": "EDIT!!!",
        "rootEntity": "2ed3aa8cc1e0b74f",
        "entities": {
            "2ed3aa8cc1e0b74f": {
                "parent": None,
                "name": "GeomEntity01",
                "factory": "EDIT!!!",
                "blueprint": "EDIT!!!",
                "properties": {
                    "m_mTransform": {
                        "type": "SMatrix43",
                        "value": {
                            "rotation": {"x": 0, "y": 0, "z": 0},
                            "position": {"x": 0, "y": 0, "z": 0},
                        },
                    },
                    "m_ResourceID": {
                        "type": "ZRuntimeResourceID",
                        "value": {"resource": prim_ioi_path, "flag": "5F"},
                    },
                },
            }
        },
        "propertyOverrides": [],
        "overrideDeletes": [],
        "pinConnectionOverrides": [],
        "pinConnectionOverrideDeletes": [],
        "externalScenes": [],
        "subType": "template",
        "quickEntityVersion": 3.1,
        "extraFactoryDependencies": [],
        "extraBlueprintDependencies": [],
        "comments": [],
    }
    if aloc_ioi_path != "":
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_CollisionResourceID"
        ] = {
            "type": "ZRuntimeResourceID",
            "value": {"resource": aloc_ioi_path, "flag": "5F"},
        }
    if int(collection.prim_collection_properties.physics_collision_type) == int(
        aloc_format.PhysicsCollisionType.NONE
    ):
        geomentity_json["tbluHash"] = "008130A85A690BE8"
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"][
            "factory"
        ] = "[modules:/zgeomentity.class].pc_entitytype"
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"][
            "blueprint"
        ] = "[modules:/zgeomentity.class].pc_entityblueprint"
    elif int(collection.prim_collection_properties.physics_collision_type) == int(
        aloc_format.PhysicsCollisionType.STATIC
    ):
        geomentity_json["tbluHash"] = "002E141E1B1C6EFE"
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"][
            "factory"
        ] = "[assembly:/templates/aspectdummy.aspect]([modules:/zgeomentity.class].entitytype,[modules:/zstaticphysicsaspect.class].entitytype,[modules:/zcollisionresourceshapeaspect.class].entitytype).pc_entitytype"
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"][
            "blueprint"
        ] = "[assembly:/templates/aspectdummy.aspect]([modules:/zgeomentity.class].entitytype,[modules:/zstaticphysicsaspect.class].entitytype,[modules:/zcollisionresourceshapeaspect.class].entitytype).pc_entityblueprint"
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_bRemovePhysics"
        ] = {
            "type": "bool",
            "value": collection.prim_collection_properties.m_bRemovePhysics,
        }
    elif int(collection.prim_collection_properties.physics_collision_type) == int(
        aloc_format.PhysicsCollisionType.RIGIDBODY
    ):
        geomentity_json["tbluHash"] = "00C7E348A80A6E6E"
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"][
            "factory"
        ] = "[assembly:/templates/aspectdummy.aspect]([modules:/zgeomentity.class].entitytype,[modules:/zdynamicphysicsaspect.class].entitytype,[modules:/zcollisionresourceshapeaspect.class].entitytype).pc_entitytype"
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"][
            "blueprint"
        ] = "[assembly:/templates/aspectdummy.aspect]([modules:/zgeomentity.class].entitytype,[modules:/zdynamicphysicsaspect.class].entitytype,[modules:/zcollisionresourceshapeaspect.class].entitytype).pc_entityblueprint"
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_bRemovePhysics"
        ] = {
            "type": "bool",
            "value": collection.prim_collection_properties.m_bRemovePhysics,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_bKinematic"
        ] = {
            "type": "bool",
            "value": collection.prim_collection_properties.m_bKinematic,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_bStartSleeping"
        ] = {
            "type": "bool",
            "value": collection.prim_collection_properties.m_bStartSleeping,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_bIgnoreCharacters"
        ] = {
            "type": "bool",
            "value": collection.prim_collection_properties.m_bIgnoreCharacters,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_bEnableCollision"
        ] = {
            "type": "bool",
            "value": collection.prim_collection_properties.m_bEnableCollision,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_bAllowKinematicKinematicContactNotification"
        ] = {
            "type": "bool",
            "value": collection.prim_collection_properties.m_bAllowKinematicKinematicContactNotification,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"]["m_fMass"] = {
            "type": "float32",
            "value": collection.prim_collection_properties.m_fMass,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"]["m_fFriction"] = {
            "type": "float32",
            "value": collection.prim_collection_properties.m_fFriction,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_fRestitution"
        ] = {
            "type": "float32",
            "value": collection.prim_collection_properties.m_fRestitution,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_fLinearDampening"
        ] = {
            "type": "float32",
            "value": collection.prim_collection_properties.m_fLinearDampening,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_fAngularDampening"
        ] = {
            "type": "float32",
            "value": collection.prim_collection_properties.m_fAngularDampening,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_fSleepEnergyThreshold"
        ] = {
            "type": "float32",
            "value": collection.prim_collection_properties.m_fSleepEnergyThreshold,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"]["m_ePriority"] = {
            "type": "ECollisionPriority",
            "value": collection.prim_collection_properties.m_ePriority,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"]["m_eCCD"] = {
            "type": "ECCDUsage",
            "value": collection.prim_collection_properties.m_eCCD,
        }
        geomentity_json["entities"]["2ed3aa8cc1e0b74f"]["properties"][
            "m_eCenterOfMass"
        ] = {
            "type": "ECOMUsage",
            "value": collection.prim_collection_properties.m_eCenterOfMass,
        }
    with open(geom_export_path, "w", encoding="utf-8") as f:
        json.dump(geomentity_json, f, ensure_ascii=False, indent=4)


def write_prim_meta(prim_path, materials):
    meta_json = {
        "hash_value": "000D4DE6CA5229F8",
        "hash_offset": 8693330,
        "hash_size": 2147486887,
        "hash_resource_type": "PRIM",
        "hash_reference_table_size": 13,
        "hash_reference_table_dummy": 0,
        "hash_size_final": 6560,
        "hash_size_in_memory": 4294967295,
        "hash_size_in_video_memory": 4294967295,
        "hash_reference_data": [],
    }
    for i in range(len(materials)):
        for m in materials:
            if i == materials[m]["index"]:
                meta_json["hash_reference_data"].append(
                    {"hash": materials[m]["ioi_path"], "flag": "5F"}
                )
    with open(prim_path + ".meta.json", "w", encoding="utf-8") as f:
        json.dump(meta_json, f, ensure_ascii=False, indent=4)
    write_metadata(
        prim_path, "PRIM", [(r["hash"], r["flag"]) for r in meta_json["hash_reference_data"]]
    )
