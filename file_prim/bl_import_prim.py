import os
import bpy
import numpy as np

from . import format as prim_format
from . import cloth
from ..file_borg import format as borg_format
from .. import io_binary


def load_prim(operator, context, collection, filepath, use_rig, rig_filepath):
    """Imports a mesh from the given path"""

    prim_name = bpy.path.display_name_from_filepath(filepath)
    print("Started reading: " + str(prim_name) + "\n")

    fp = os.fsencode(filepath)
    file = open(fp, "rb")
    br = io_binary.BinaryReader(file)
    prim = prim_format.RenderPrimitive()
    prim.read(br)
    br.close()

    collection.prim_collection_properties.game = prim.header.game
    # An export for the same game keeps its references
    collection["glacier_prim"] = os.path.abspath(filepath)
    collection["glacier_prim_game"] = prim.header.game
    if prim.header.bone_rig_resource_index == 0xFFFFFFFF:
        collection.prim_collection_properties.bone_rig_resource_index = -1
    else:
        collection.prim_collection_properties.bone_rig_resource_index = (
            prim.header.bone_rig_resource_index
        )
    collection.prim_collection_properties.has_bones = (
        prim.header.property_flags.hasBones()
    )
    collection.prim_collection_properties.has_frames = (
        prim.header.property_flags.hasFrames()
    )
    collection.prim_collection_properties.is_weighted = (
        prim.header.property_flags.isWeightedObject()
    )
    collection.prim_collection_properties.is_linked = (
        prim.header.property_flags.isLinkedObject()
    )
    collection.prim_collection_properties.imported_header_flags = (
        prim.header.property_flags.bitfield
    )

    borg = None
    if use_rig:
        borg_name = bpy.path.display_name_from_filepath(filepath)
        print("Started reading: " + str(borg_name) + "\n")
        fp = os.fsencode(rig_filepath)
        file = open(fp, "rb")
        br = io_binary.BinaryReader(file)
        borg = borg_format.BoneRig()
        borg.read(br)

    objects = []
    for meshIndex in range(prim.num_objects()):
        mesh = load_prim_mesh(prim, borg, prim_name, meshIndex)
        obj = bpy.data.objects.new(mesh.name, mesh)
        objects.append(obj)

        # coli testing
        # load_prim_coli(prim, prim_name, meshIndex)

    assign_cloth_cages(prim, [obj.data for obj in objects])

    return objects


def assign_cloth_cages(prim, meshes):
    """Stores the particle order of every cloth cage, and on every mesh that follows cloth which cages it follows"""
    objs = prim.header.object_table
    masks = {}
    for i, o in enumerate(objs):
        if o.sub_mesh.cloth == -1 or not cloth.is_cage(o.cloth_id.bitfield):
            continue
        vertices = o.sub_mesh.vertexBuffer.vertices
        masks[cloth.cage_number(o.cloth_id.bitfield)] = cloth.read_cage(o.sub_mesh.cloth.cloth_data, len(vertices))[2]
        order = cloth.particle_order([v.color for v in vertices])
        meshes[i].prim_properties.imported_cloth_particles = ",".join(str(v) for v in order)
        meshes[i].prim_properties.imported_cloth_topology = cloth.topology(cloth.triangles(o.sub_mesh.indices))
    for i, o in enumerate(objs):
        if o.sub_mesh.cloth == -1 or cloth.is_cage(o.cloth_id.bitfield):
            continue
        numbers = ",".join(str(n) for n in cloth.followed_cages(o.cloth_id.bitfield, masks))
        if not numbers:
            print("Mesh %d follows cloth, but none of the cloth cages drive it" % i)
        meshes[i].prim_properties.cloth_cages = numbers
        meshes[i].prim_properties.imported_cloth_cages = numbers


def load_prim_coli(prim, prim_name: str, mesh_index: int):
    """Testing class for the prim BoxColi"""
    for b, boxColi in enumerate(prim.header.object_table[mesh_index].sub_mesh.collision.box_entries):
        x, y, z = boxColi.min
        x1, y1, z1 = boxColi.max

        bb_min = prim.header.object_table[mesh_index].prim_object.min
        bb_max = prim.header.object_table[mesh_index].prim_object.max

        x = (x / 255) * (bb_max[0] - bb_min[0])
        y = (y / 255) * (bb_max[1] - bb_min[1])
        z = (z / 255) * (bb_max[2] - bb_min[2])

        x1 = (x1 / 255) * (bb_max[0] - bb_min[0])
        y1 = (y1 / 255) * (bb_max[1] - bb_min[1])
        z1 = (z1 / 255) * (bb_max[2] - bb_min[2])

        box_x = (x1 + x) / 2 + bb_min[0]
        box_y = (y1 + y) / 2 + bb_min[1]
        box_z = (z1 + z) / 2 + bb_min[2]

        scale_x = (x1 - x) / 2
        scale_y = (y1 - y) / 2
        scale_z = (z1 - z) / 2

        bpy.ops.mesh.primitive_cube_add(
            scale=(scale_x, scale_y, scale_z),
            calc_uvs=True,
            align="WORLD",
            location=(box_x, box_y, box_z),
        )
        ob = bpy.context.object
        me = ob.data
        ob.name = str(prim_name) + "_" + str(mesh_index) + "_Coli_" + str(b)
        me.name = "CUBEMESH"


def load_prim_mesh(prim, borg, prim_name: str, mesh_index: int):
    """
    Turn the prim data structure into a Blender mesh.
    Returns the generated Mesh
    """
    mesh = bpy.data.meshes.new(name=(str(prim_name) + "_" + str(mesh_index)))

    use_rig = False
    if borg is not None:
        use_rig = True

    vert_locs = []
    loop_vidxs = []
    loop_uvs = [[] for _ in range(prim.header.object_table[mesh_index].sub_mesh.num_uvchannels)]
    loop_cols = []

    num_joint_sets = 0

    if prim.header.property_flags.isWeightedObject() and use_rig:
        num_joint_sets = 2

    sub_mesh = prim.header.object_table[mesh_index].sub_mesh
    # Each part of a linked mesh follows one bone, kept in the w of its vertices
    linked = (
        use_rig
        and prim.header.object_table[mesh_index].prim_object.sub_type
        == prim_format.PrimObjectSubtype.Linked
    )
    if linked:
        num_joint_sets = 1

    vert_joints = [
        [[0] * 4 for _ in range(len(sub_mesh.vertexBuffer.vertices))]
        for _ in range(num_joint_sets)
    ]
    vert_weights = [
        [[0] * 4 for _ in range(len(sub_mesh.vertexBuffer.vertices))]
        for _ in range(num_joint_sets)
    ]

    loop_vidxs.extend(sub_mesh.indices)

    for i, vert in enumerate(sub_mesh.vertexBuffer.vertices):
        vert_locs.extend([vert.position[0], vert.position[1], vert.position[2]])

        if linked:
            vert_joints[0][i] = [int(round(vert.position[3])), 0, 0, 0]
            vert_weights[0][i] = [1, 0, 0, 0]
            continue
        for j in range(num_joint_sets):
            vert_joints[j][i] = vert.joint[j]
            vert_weights[j][i] = vert.weight[j]

    for index in sub_mesh.indices:
        vert = sub_mesh.vertexBuffer.vertices[index]
        loop_cols.extend(
            [
                vert.color[0] / 255,
                vert.color[1] / 255,
                vert.color[2] / 255,
                vert.color[3] / 255,
            ]
        )
        for uv_i in range(sub_mesh.num_uvchannels):
            loop_uvs[uv_i].extend([vert.uv[uv_i][0], 1 - vert.uv[uv_i][1]])

    mesh.vertices.add(len(vert_locs) // 3)
    mesh.vertices.foreach_set("co", vert_locs)

    mesh.loops.add(len(loop_vidxs))
    mesh.loops.foreach_set("vertex_index", loop_vidxs)

    num_faces = len(sub_mesh.indices) // 3
    mesh.polygons.add(num_faces)

    loop_starts = np.arange(0, 3 * num_faces, step=3)
    loop_totals = np.full(num_faces, 3)
    mesh.polygons.foreach_set("loop_start", loop_starts)
    mesh.polygons.foreach_set("loop_total", loop_totals)

    for uv_i in range(sub_mesh.num_uvchannels):
        name = "UVMap" if uv_i == 0 else "UVMap.%03d" % uv_i
        layer = mesh.uv_layers.new(name=name)
        layer.data.foreach_set("uv", loop_uvs[uv_i])

    # Skinning
    ob = bpy.data.objects.new("temp_obj", mesh)
    if num_joint_sets and use_rig:
        for bone in borg.bone_definitions:
            ob.vertex_groups.new(name=bone.name.decode("utf-8"))

        vgs = list(ob.vertex_groups)

        for i in range(num_joint_sets):
            js = vert_joints[i]
            ws = vert_weights[i]
            for vi in range(len(vert_locs) // 3):
                w0, w1, w2, w3 = ws[vi]
                j0, j1, j2, j3 = js[vi]
                if w0 != 0:
                    vgs[j0].add((vi,), w0, "REPLACE")
                if w1 != 0:
                    vgs[j1].add((vi,), w1, "REPLACE")
                if w2 != 0:
                    vgs[j2].add((vi,), w2, "REPLACE")
                if w3 != 0:
                    vgs[j3].add((vi,), w3, "REPLACE")
    bpy.data.objects.remove(ob)

    # Float storage keeps the colour bytes exact; byte colours go through an sRGB conversion.
    layer = mesh.color_attributes.new("Col", "FLOAT_COLOR", "CORNER")
    layer.data.foreach_set("color", loop_cols)

    mesh.validate()
    mesh.update()

    store_imported_vertex_data(mesh, sub_mesh.vertexBuffer.vertices)
    if prim.header.object_table[mesh_index].prim_object.sub_type == prim_format.PrimObjectSubtype.Linked:
        mesh.attributes.new("glacier_linked_bone", "INT", "POINT").data.foreach_set(
            "value", [int(round(v.position[3])) for v in sub_mesh.vertexBuffer.vertices]
        )

    # write the additional properties to the blender structure
    prim_mesh_obj = prim.header.object_table[mesh_index].prim_object
    prim_sub_mesh_obj = prim.header.object_table[mesh_index].sub_mesh.prim_object

    lod = prim_mesh_obj.lodmask
    mask = []
    for bit in range(8):
        mask.append(0 != (lod & (1 << bit)))
    mesh.prim_properties.lod = mask

    mesh.prim_properties.material_id = prim_mesh_obj.material_id
    mesh.prim_properties.prim_type = str(prim_mesh_obj.prims.prim_header.type.name)
    mesh.prim_properties.prim_subtype = str(prim_mesh_obj.sub_type.name)

    mesh.prim_properties.axis_lock = [
        prim_mesh_obj.properties.isXaxisLocked(),
        prim_mesh_obj.properties.isYaxisLocked(),
        prim_mesh_obj.properties.isZaxisLocked(),
    ]
    mesh.prim_properties.no_physics = prim_mesh_obj.properties.hasNoPhysicsProp()
    mesh.prim_properties.high_resolution = prim_mesh_obj.properties.isHighResolution()
    mesh.prim_properties.imported_wire_color = int.from_bytes(
        prim_mesh_obj.wire_color.to_bytes(4, "little"), "little", signed=True
    )
    mesh.prim_properties.imported_mesh_color1 = prim_mesh_obj.color1
    mesh.prim_properties.imported_bounds = list(prim_mesh_obj.min) + list(prim_mesh_obj.max)
    mesh.prim_properties.imported_tex_scale_bias = prim.header.object_table[
        mesh_index
    ].tex_scale_bias
    mesh.prim_properties.imported_mesh_index = mesh_index
    mesh.prim_properties.imported_cloth_id = prim.header.object_table[mesh_index].cloth_id.bitfield
    if sub_mesh.cloth != -1:
        mesh.prim_properties.imported_cloth_data = bytes(sub_mesh.cloth.cloth_data).hex()
        mesh.prim_properties.imported_cloth_vertex_count = len(sub_mesh.vertexBuffer.vertices)

    mesh.prim_properties.variant_id = prim_sub_mesh_obj.variant_id
    mesh.prim_properties.z_bias = prim_mesh_obj.zbias
    mesh.prim_properties.z_offset = prim_mesh_obj.zoffset
    mesh.prim_properties.use_mesh_color = prim_sub_mesh_obj.properties.useColor1()
    mesh.prim_properties.mesh_color = [
        prim_sub_mesh_obj.color1[0] / 255,
        prim_sub_mesh_obj.color1[1] / 255,
        prim_sub_mesh_obj.color1[2] / 255,
        prim_sub_mesh_obj.color1[3] / 255,
    ]

    return mesh


IMPORTED_VERTEX_INDEX = "prim_vertex_index"
IMPORTED_POSITION = "prim_imported_position"
IMPORTED_FRAME = ("prim_normal", "prim_tangent", "prim_bitangent")
# A scrambled copy of the PRIM index. Blender fills attributes of new vertices with a blend of their
# neighbours' values (subdividing, for example), which keeps the index looking valid but breaks this check.
IMPORTED_VERTEX_CHECK = "prim_vertex_check"


def vertex_check(indices):
    return (np.asarray(indices, dtype=np.int64) * 2654435761 % 2147483647).astype(np.int32)


def store_imported_vertex_data(mesh, vertices):
    """Keeps each vertex's PRIM index, position and tangent frame so the exporter can reproduce them"""
    # Stored 1-based so that vertices Blender creates later, which get 0, are recognisable.
    indices = np.arange(1, len(vertices) + 1, dtype=np.int32)
    mesh.attributes.new(IMPORTED_VERTEX_INDEX, "INT", "POINT").data.foreach_set("value", indices)
    mesh.attributes.new(IMPORTED_VERTEX_CHECK, "INT", "POINT").data.foreach_set("value", vertex_check(indices))
    columns = {
        IMPORTED_POSITION: [v.position[:3] for v in vertices],
        IMPORTED_FRAME[0]: [v.normal[:3] for v in vertices],
        IMPORTED_FRAME[1]: [v.tangent[:3] for v in vertices],
        IMPORTED_FRAME[2]: [v.bitangent[:3] for v in vertices],
    }
    for name, values in columns.items():
        mesh.attributes.new(name, "FLOAT_VECTOR", "POINT").data.foreach_set(
            "vector", np.asarray(values, dtype=np.float32).ravel()
        )
