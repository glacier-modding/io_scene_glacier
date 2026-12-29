import copy
import enum
import io
import struct
import sys

# The games whose PRIMs this module reads and writes: HM3 is HITMAN 2016, 2 and 3 (World of
# Assassination), KNT is 007 First Light. First Light's PRIMs are HITMAN 3's with these changes:
# - the header has an offset (0xFFFFFFFF for none) before the object count
# - an object is one record, its mesh and sub mesh share one PrimObject (whose LOD mask and
#   properties bytes are swapped), the sub mesh's counts and offsets follow it, then the scales,
#   then the cloth id, a byte, the number of UV channels and a byte
# - weighted (and linked) records have 32 more bytes
# - a weighted vertex has up to four bones out of 1024: the first three are 10 bit indices in a
#   block of 8 bytes per vertex after the other vertex data (with the four weights), the fourth
#   is the w of its position. In place of HITMAN 3's weights the vertex has 8 bytes this module
#   keeps but doesn't know (EMPTY_KNT_VERTEX_DATA for new vertices). The fourth bone is only
#   used by meshes with an extra block this module also keeps but doesn't know, so new meshes
#   get three bones per vertex
# - the bone info maps 1024 bones, with 16 bit entries
GAMES = ("HM3", "KNT")
KNT_MAX_BONES = 1024
HM3_MAX_BONES = 255
# What the game has for the unknown vertex data of vertices that follow one bone
EMPTY_KNT_VERTEX_DATA = bytes([129, 1, 1, 32, 40, 24, 250, 14])


def max_influences(game, has_knt_block=False):
    """How many bones a weighted vertex can have"""
    if game == "KNT":
        return 4 if has_knt_block else 3
    return 6


def max_bones(game):
    return KNT_MAX_BONES if game == "KNT" else HM3_MAX_BONES


def write_shared(br, kind, write):
    """
    Writes a block once per file: meshes with identical blocks (like the LODs of a mesh)
    point at the same data, as in the game's files. Returns the block's offset.
    """
    block = type(br)(io.BytesIO())
    write(block)
    data = block.file.getvalue()
    if not hasattr(br, "shared_blocks"):
        br.shared_blocks = {}
    offset = br.shared_blocks.get((kind, data))
    if offset is None:
        offset = br.tell()
        br.writeHex(data)
        br.shared_blocks[(kind, data)] = offset
    return offset


"""
The RenderPrimitive format:

RenderPrimitive ↴
    PrimObjectHeader
    Objects ↴
        PrimMesh ↴
            PrimObject
            PrimSubMesh ↴
                PrimObject
        ...
"""


class PrimObjectSubtype(enum.IntEnum):
    """
    Enum defining a subtype. All objects inside a prim have a subtype
    The StandarduvX types are not used within the H2016, H2 and H3 games,
    a probable cause for this is the introduction of a num_uvchannels variable.
    """

    Standard = 0
    Linked = 1
    Weighted = 2
    Standarduv2 = 3
    Standarduv3 = 4
    Standarduv4 = 5


class PrimType(enum.IntEnum):
    """
    A type property attached to all headers found within the prim format
    """

    Unknown = 0
    ObjectHeader = 1
    Mesh = 2
    Decal = 3
    Sprites = 4
    Shape = 5
    Unused = 6


class PrimMeshClothId:
    """
    Which cloth a mesh belongs to. Cloth cages have bit 0x80 set (usually 0xC0 + the cage's number in the low
    6 bits); meshes that follow cloth cages have their group id (1 to 32). See cloth.py
    """

    def __init__(self, value):
        self.bitfield = value

    def isSmoll(self):  # thank PawRep for this amazing name :)
        return self.bitfield & 0x80 == 0x80

    def write(self, br):
        br.writeUInt(self.bitfield)


class PrimObjectHeaderPropertyFlags:
    """Global properties defined in the main header of a RenderPrimitive."""

    def __init__(self, val: int):
        self.bitfield = val

    def hasBones(self):
        return self.bitfield & 0b1 == 1

    def hasFrames(self):
        return self.bitfield & 0b10 == 2

    def isLinkedObject(self):
        return self.bitfield & 0b100 == 4

    def isWeightedObject(self):
        return self.bitfield & 0b1000 == 8

    def useBounds(self):
        return self.bitfield & 0b100000000 == 256

    def hasHighResolution(self):
        return self.bitfield & 0b1000000000 == 512

    def write(self, br):
        br.writeUInt(self.bitfield)

    def toString(self):
        return (
            "Object Header property flags:\n"
            + "\thas bones:\t\t"
            + str(self.hasBones())
            + "\n"
            + "\thas frames:\t\t"
            + str(self.hasFrames())
            + "\n"
            + "\tis linked object:\t"
            + str(self.isLinkedObject())
            + "\n"
            + "\tis weighted object:\t"
            + str(self.isWeightedObject())
            + "\n"
            + "\tuse bounds:\t\t"
            + str(self.useBounds())
            + "\n"
            + "\thas high resolution:\t"
            + str(self.hasHighResolution())
            + "\n"
        )


class PrimObjectPropertyFlags:
    """Mesh specific properties, used in Mesh and SubMesh."""

    def __init__(self, value: int):
        self.bitfield = value

    def isXaxisLocked(self):
        return self.bitfield & 0b1 == 1

    def isYaxisLocked(self):
        return self.bitfield & 0b10 == 2

    def isZaxisLocked(self):
        return self.bitfield & 0b100 == 4

    def isHighResolution(self):
        return self.bitfield & 0b1000 == 8

    def hasPs3Edge(self):
        return self.bitfield & 0b10000 == 16

    def useColor1(self):
        return self.bitfield & 0b100000 == 32

    def hasNoPhysicsProp(self):
        return self.bitfield & 0b1000000 == 64

    def setXaxisLocked(self):
        self.bitfield |= 0b1

    def setYaxisLocked(self):
        self.bitfield |= 0b10

    def setZaxisLocked(self):
        self.bitfield |= 0b100

    def setHighResolution(self):
        self.bitfield |= 0b1000

    def setColor1(self):
        self.bitfield |= 0b100000

    def setNoPhysics(self):
        self.bitfield |= 0b1000000

    def write(self, br):
        br.writeUByte(self.bitfield)

    def toString(self):
        return (
            "Object property flags:\n"
            + "\tX axis locked:\t\t"
            + str(self.isXaxisLocked())
            + "\n"
            + "\tY axis locked:\t\t"
            + str(self.isYaxisLocked())
            + "\n"
            + "\tZ axis locked:\t\t"
            + str(self.isZaxisLocked())
            + "\n"
            + "\tis high resolution:\t"
            + str(self.isHighResolution())
            + "\n"
            + "\thas ps3 edge:\t\t"
            + str(self.hasPs3Edge())
            + "\n"
            + "\tuses color1:\t\t"
            + str(self.useColor1())
            + "\n"
            + "\thas no physics props:\t"
            + str(self.hasNoPhysicsProp())
            + "\n"
        )


class BoxColiEntry:
    """Helper class for BoxColi, defines an entry to store BoxColi"""

    def __init__(self):
        self.min = [0] * 3
        self.max = [0] * 3

    def read(self, br):
        self.min = br.readUByteVec(3)
        self.max = br.readUByteVec(3)

    def write(self, br):
        br.writeUByteVec(self.min)
        br.writeUByteVec(self.max)


class BoxColi:
    """Used to store and array of BoxColi. Used for bullet collision"""

    def __init__(self):
        self.tri_per_chunk = 0x20
        self.box_entries = []

    def read(self, br):
        num_chunks = br.readUShort()
        self.tri_per_chunk = br.readUShort()
        self.box_entries = [-1] * num_chunks
        self.box_entries = [BoxColiEntry() for _ in range(num_chunks)]
        for box_entry in self.box_entries:
            box_entry.read(br)

    def write(self, br):
        br.writeUShort(len(self.box_entries))
        br.writeUShort(self.tri_per_chunk)
        for entry in self.box_entries:
            entry.write(br)
        br.align(4)



class LinkedBoneInfo:
    """
    The bones of a linked mesh, whose triangles are in the order of their bones: the highest
    bone, a mask of the bones, and how many indices each has
    """

    def __init__(self):
        self.bones = []  # (bone, number of indices)

    def read(self, br):
        size = br.readUShort()
        count = br.readUShort()
        br.readUInt()  # highest bone
        mask = br.readUIntVec(3)
        counts = [br.readUInt()]
        for _ in range(count - 1):
            br.readUInt()  # start
            counts.append(br.readUInt())
        bones = [b for b in range(96) if mask[b // 32] >> (b % 32) & 1]
        self.bones = list(zip(bones, counts))

    def write(self, br):
        bones = [b for b, _ in self.bones]
        mask = [0, 0, 0]
        for b in bones:
            if b >= 96:
                raise ValueError(
                    "Bone index %d is too high for a linked mesh, which can follow the first 96 bones" % b
                )
            mask[b // 32] |= 1 << (b % 32)
        br.writeUShort(20 + 4 + 8 * (len(bones) - 1))
        br.writeUShort(len(bones))
        br.writeUInt(max(bones) if bones else 0)
        br.writeUIntVec(mask)
        start = 0
        for i, (_, n) in enumerate(self.bones):
            if i:
                br.writeUInt(start)
            br.writeUInt(n)
            start += n
        br.align(16)


class LinkedCollision:
    """
    The collision of a linked mesh: a BoxColi for the triangles of each of its bones
    """

    def __init__(self):
        self.chunks = 0
        self.boxes = []  # BoxColi
        self.triangles = []  # number of triangles of each

    def read(self, br):
        start = br.tell()
        br.readUShort()  # size
        count = br.readUShort()
        self.chunks = br.readUShort()
        offsets = [br.readUShort() for _ in range(count)]
        self.triangles = [br.readUShort() for _ in range(count)]
        self.boxes = []
        for offset in offsets:
            br.seek(start + offset)
            box = BoxColi()
            box.read(br)
            self.boxes.append(box)

    def write(self, br):
        out = io.BytesIO()
        b = type(br)(out)
        header = 6 + 4 * len(self.boxes)
        offsets = []
        position = (header + 15) & ~15
        for box in self.boxes:
            offsets.append(position)
            position = (position + 4 + 6 * len(box.box_entries) + 15) & ~15
        b.writeUShort(position)
        b.writeUShort(len(self.boxes))
        b.writeUShort(self.chunks)
        for offset in offsets:
            b.writeUShort(offset)
        for n in self.triangles:
            b.writeUShort(n)
        for offset, box in zip(offsets, self.boxes):
            b.writeUByteVec([0] * (offset - out.tell()))
            box.write(b)
        b.writeUByteVec([0] * (position - out.tell()))
        br.writeUByteVec(list(out.getvalue()))

    @staticmethod
    def build(positions, triangles, triangle_bones, bb_min, bb_max, tri_per_chunk=0x20):
        """From the triangles of the mesh, in the order of their bones"""
        coll = LinkedCollision()
        diff = [bb_max[i] - bb_min[i] for i in range(3)]

        def quantize(value, axis):
            if diff[axis] == 0:
                return 0
            return max(0, min(255, int(round((value - bb_min[axis]) * 255 / diff[axis]))))

        groups = []
        for t, bone in zip(triangles, triangle_bones):
            if not groups or groups[-1][0] != bone:
                groups.append((bone, []))
            groups[-1][1].append(t)
        for _, tris in groups:
            box = BoxColi()
            box.tri_per_chunk = tri_per_chunk
            for c in range(0, len(tris), tri_per_chunk):
                corners = [positions[v] for t in tris[c : c + tri_per_chunk] for v in t]
                entry = BoxColiEntry()
                entry.min = [quantize(min(p[i] for p in corners), i) for i in range(3)]
                entry.max = [quantize(max(p[i] for p in corners), i) for i in range(3)]
                box.box_entries.append(entry)
            coll.boxes.append(box)
            coll.triangles.append(len(tris))
        coll.chunks = (sum(len(b.box_entries) for b in coll.boxes) + 3) & ~3
        return coll

class Vertex:
    """A vertex with all field found inside a RenderPrimitive file"""

    def __init__(self):
        self.position = [0] * 4
        self.weight = [[0] * 4 for _ in range(2)]
        self.joint = [[0] * 4 for _ in range(2)]
        self.normal = [1] * 4
        self.tangent = [1] * 4
        self.bitangent = [1] * 4
        self.uv = [[0] * 2]
        self.color = [0xFF] * 4


class PrimMesh:
    """A subMesh wrapper class, used to store information about a mesh, as well as the mesh itself (called sub_mesh)"""

    def __init__(self):
        self.prim_object = PrimObject(2)
        self.pos_scale = [
            1.0
        ] * 4  # TODO: Remove this, should be calculated when exporting
        self.pos_bias = [0.0] * 4  # TODO: No need to keep these around
        self.tex_scale_bias = [1.0, 1.0, 0.0, 0.0]  # TODO: This can also go
        self.cloth_id = PrimMeshClothId(0)
        self.sub_mesh = PrimSubMesh()
        self.preferred_tex_scale_bias = None
        self.preferred_bounds = None
        self.game = "HM3"
        # First Light: the two bytes of the record this module doesn't know
        self.knt_record = (0, 0)
        # First Light: data some meshes have that this module doesn't know, kept as it is
        self.knt_side_data = None

    KNT_RECORD_SIZE = 128
    KNT_EXTRA_SIZE = 32

    def read_knt(self, br, flags):
        """Reads the record of an object of a First Light PRIM, and its mesh"""
        start = br.tell()
        self.game = self.read_game = "KNT"
        self.prim_object.read(br, "KNT")
        (num_vertices, vertices_offset, num_indices, num_additional_indices, indices_offset,
         collision_offset, cloth_offset, unknown) = [br.readUInt() for _ in range(8)]
        self.pos_scale = br.readFloatVec(4)
        self.pos_bias = br.readFloatVec(4)
        self.tex_scale_bias = br.readFloatVec(4)
        cloth_id, byte1, num_uvchannels, byte3 = br.readUByteVec(4)
        self.cloth_id = PrimMeshClothId(cloth_id)
        self.knt_record = (byte1, byte3)
        self.knt_side_data = None
        if unknown != 0xFFFFFFFF:
            self.knt_side_data = KntSideData()
            self.knt_side_data.read(br, unknown)
            br.seek(start + 76)
        self.read_bounds = (
            list(self.prim_object.min),
            list(self.prim_object.max),
            list(self.pos_scale),
            list(self.pos_bias),
            list(self.tex_scale_bias),
        )
        self.read_knt_extra(br)
        self.sub_mesh.read_knt(
            br, self, flags, num_vertices, vertices_offset, num_indices,
            num_additional_indices, indices_offset, collision_offset, cloth_offset,
            num_uvchannels,
        )
        br.seek(start + self.KNT_RECORD_SIZE)

    def read_knt_extra(self, br):
        """
        The 32 bytes a weighted or linked record has after the others. A linked mesh's point
        to 32 bytes with the bone it is linked to and its number of indices, kept as they are
        """
        if self.prim_object.sub_type == PrimObjectSubtype.Linked:
            record = br.tell() - self.KNT_RECORD_SIZE
            extra = br.file.read(self.KNT_EXTRA_SIZE)
            old = br.tell()
            block_offset = struct.unpack_from("<I", extra, 4)[0]
            # the bone table of the mesh (LinkedBoneInfo), which starts with its size
            br.seek(block_offset)
            size = (br.readUShort() + 15) & ~15
            br.seek(block_offset)
            self.knt_linked = (extra, br.file.read(size))
            br.seek(old)

    def write_knt_record(self, br, offsets):
        """
        Writes the record of a First Light object. @p offsets has the sub mesh's
        (vertices, indices, collision, cloth) offsets
        """
        vertices_offset, indices_offset, collision_offset, cloth_offset = offsets
        side_data_offset = 0xFFFFFFFF
        if self.knt_side_data is not None:
            side_data_offset = self.knt_side_data.write(br)
        header_offset = br.tell()
        self.prim_object.write(br, "KNT")
        sub_mesh = self.sub_mesh
        num_vertices = len(sub_mesh.vertexBuffer.vertices)
        br.writeUInt(num_vertices)
        br.writeUInt(vertices_offset)
        br.writeUInt(len(sub_mesh.indices) - sub_mesh.num_additional_indices)
        br.writeUInt(sub_mesh.num_additional_indices)
        br.writeUInt(indices_offset)
        br.writeUInt(collision_offset)
        br.writeUInt(cloth_offset)
        br.writeUInt(side_data_offset)
        br.writeFloatVec(self.pos_scale)
        br.writeFloatVec(self.pos_bias)
        br.writeFloatVec(self.tex_scale_bias)
        br.writeUByte(self.cloth_id.bitfield & 0xFF)
        br.writeUByte(self.knt_record[0])
        br.writeUByte(sub_mesh.num_uv_channels())
        br.writeUByte(self.knt_record[1])
        return header_offset

    def write_knt(self, br, flags):
        self.update()
        linked = getattr(self, "knt_linked", None)
        if self.prim_object.sub_type == PrimObjectSubtype.Linked and linked is None:
            # First Light has the same bone table and collision as HITMAN
            if getattr(self, "linked_info", None) is None or not isinstance(
                self.sub_mesh.collision, LinkedCollision
            ):
                self.build_linked_tables()
            self.sub_mesh.knt_linked_collision = None
            out = io.BytesIO()
            self.linked_info.write(type(br)(out))
            linked = (bytes(32), out.getvalue())
        offsets = self.sub_mesh.write_knt(br, self, flags)
        if self.prim_object.sub_type == PrimObjectSubtype.Linked and linked is not None:
            extra, block = linked
            block_offset = write_shared(br, "linked bones", lambda b: b.writeHex(block))
            header_offset = self.write_knt_record(br, offsets)
            br.writeHex(extra[:4] + struct.pack("<I", block_offset) + extra[8:])
            return header_offset
        return self.write_knt_record(br, offsets)

    def read(self, br, flags):
        self.game = self.read_game = "HM3"
        self.prim_object.read(br)

        # this will point to a table of submeshes, this is not really usefull since this table will always contain a
        # single pointer if the table were to contain multiple pointer we'd have no way of knowing since the table
        # size is never defined. to improve readability sub_mesh_table is not an array
        sub_mesh_table_offset = br.readUInt()

        self.pos_scale = br.readFloatVec(4)
        self.pos_bias = br.readFloatVec(4)
        self.tex_scale_bias = br.readFloatVec(4)

        self.cloth_id = PrimMeshClothId(br.readUInt())
        self.read_bounds = (
            list(self.prim_object.min),
            list(self.prim_object.max),
            list(self.pos_scale),
            list(self.pos_bias),
            list(self.tex_scale_bias),
        )

        old_offset = br.tell()
        br.seek(sub_mesh_table_offset)
        sub_mesh_offset = br.readUInt()
        br.seek(sub_mesh_offset)
        self.sub_mesh.read(br, self, flags)
        br.seek(
            old_offset
        )  # reset offset to end of header, this is required for WeightedPrimMesh
        if self.prim_object.sub_type == PrimObjectSubtype.Linked:
            # like the bone data of weighted meshes, a table of the bones
            num_copy_bones, copy_bones, bone_indices, info_offset = br.readUIntVec(4)
            br.seek(info_offset)
            self.linked_info = LinkedBoneInfo()
            self.linked_info.read(br)
            br.seek(old_offset + 16)

    def write(self, br, flags):
        if self.game == "KNT":
            return self.write_knt(br, flags)
        self.update()

        linked = self.prim_object.sub_type == PrimObjectSubtype.Linked
        if linked and getattr(self, "linked_info", None) is None:
            self.build_linked_tables()

        sub_mesh_offset = self.sub_mesh.write(br, self, flags)

        if linked:
            info_offset = write_shared(br, "linked bones", self.linked_info.write)

        header_offset = br.tell()

        self.prim_object.write(br)

        br.writeUInt(sub_mesh_offset)

        br.writeFloatVec(self.pos_scale)
        br.writeFloatVec(self.pos_bias)
        br.writeFloatVec(self.tex_scale_bias)

        self.cloth_id.write(br)

        if linked:
            br.writeUIntVec([0, 0, 0, info_offset])

        br.align(16)

        return header_offset

    def update(self):
        bb = self.calc_bounds(self.sub_mesh)
        bb_min = bb[0]
        bb_max = bb[1]

        # Unchanged meshes keep the exact values they were read with
        stored = getattr(self, "read_bounds", None)
        if inside_bounds(bb, stored) and inside_bounds(self.sub_mesh.calc_UVbb(), uv_bounds(stored[4])):
            self.prim_object.min, self.prim_object.max = list(stored[0]), list(stored[1])
            self.pos_scale, self.pos_bias = list(stored[2]), list(stored[3])
            self.tex_scale_bias = list(stored[4])
            if getattr(self, "read_game", self.game) != self.game:
                self.update_w_scale_bias()
            return

        # set bounding box
        self.prim_object.min = bb_min
        self.prim_object.max = bb_max

        if self.prim_object.properties.isHighResolution():
            self.pos_scale = [1.0] * 4
            self.pos_bias = [0.0] * 4
        else:
            self.update_pos_scale_bias(bb_min, bb_max)

        self.update_tex_scale_bias()

    def calc_bounds(self, sub_mesh):
        """The preferred bounds while every vertex still lies inside them, otherwise the vertex extents"""
        bb = sub_mesh.calc_bb()
        if self.preferred_bounds is None:
            return bb
        preferred_min, preferred_max = self.preferred_bounds[:3], self.preferred_bounds[3:]
        for axis in range(3):
            tolerance = 0.0
            if not self.prim_object.properties.isHighResolution():
                half_extent = (preferred_max[axis] - preferred_min[axis]) * 0.5
                tolerance = (half_extent if half_extent > 0.0 else 0.5) / 0x7FFF
            if bb[0][axis] < preferred_min[axis] - tolerance or bb[1][axis] > preferred_max[axis] + tolerance:
                return bb
        return [list(preferred_min), list(preferred_max)]

    def update_pos_scale_bias(self, bb_min, bb_max):
        # set position scale
        self.pos_scale[0] = (bb_max[0] - bb_min[0]) * 0.5
        self.pos_scale[1] = (bb_max[1] - bb_min[1]) * 0.5
        self.pos_scale[2] = (bb_max[2] - bb_min[2]) * 0.5
        self.pos_scale[3] = 0.5
        for i in range(3):
            self.pos_scale[i] = 0.5 if self.pos_scale[i] <= 0.0 else self.pos_scale[i]

        # set position bias
        self.pos_bias[0] = (bb_max[0] + bb_min[0]) * 0.5
        self.pos_bias[1] = (bb_max[1] + bb_min[1]) * 0.5
        self.pos_bias[2] = (bb_max[2] + bb_min[2]) * 0.5
        self.pos_bias[3] = 0.5
        self.update_w_scale_bias()

    def bone_in_w(self):
        """
        Linked vertices keep the index of their bone in the w of their position, and so do
        First Light's weighted vertices
        """
        if self.prim_object.sub_type == PrimObjectSubtype.Linked:
            return True
        return self.game == "KNT" and self.prim_object.sub_type == PrimObjectSubtype.Weighted

    def is_hm3_linked(self):
        return self.game == "HM3" and self.prim_object.sub_type == PrimObjectSubtype.Linked

    def vertex_bones(self):
        """The bone of each vertex of a linked mesh"""
        return [int(round(v.position[3])) for v in self.sub_mesh.vertexBuffer.vertices]

    def build_linked_tables(self):
        """
        Puts the triangles of a linked mesh in the order of their bones, the way the game has
        them, and builds the bone table and the collision of each bone from them
        """
        bones = self.vertex_bones()
        indices = self.sub_mesh.indices
        triangles = [indices[i : i + 3] for i in range(0, len(indices) - 2, 3)]
        for t in triangles:
            if len({bones[v] for v in t}) != 1:
                raise ValueError(
                    "A triangle of a linked mesh has vertices of different bones, "
                    "each part of a linked mesh must follow one bone"
                )
        triangles.sort(key=lambda t: bones[t[0]])
        self.sub_mesh.indices = [i for t in triangles for i in t]
        counts = {}
        for t in triangles:
            counts[bones[t[0]]] = counts.get(bones[t[0]], 0) + 1
        self.linked_info = LinkedBoneInfo()
        self.linked_info.bones = [(bone, 3 * n) for bone, n in sorted(counts.items())]
        positions = [v.position[:3] for v in self.sub_mesh.vertexBuffer.vertices]
        self.sub_mesh.collision = LinkedCollision.build(
            positions, triangles, [bones[t[0]] for t in triangles], self.prim_object.min, self.prim_object.max
        )

    def update_w_scale_bias(self):
        if self.prim_object.properties.isHighResolution():
            return
        if self.bone_in_w():
            # stored as it is
            self.pos_scale[3], self.pos_bias[3] = float(0x7FFF), 0.0
        else:
            # w is 1, stored as 0x7FFF
            self.pos_scale[3], self.pos_bias[3] = 0.5, 0.5

    def update_tex_scale_bias(self):
        bb_uv = self.sub_mesh.calc_UVbb()
        bb_uv_min = bb_uv[0]
        bb_uv_max = bb_uv[1]

        if self.preferred_tex_scale_bias is not None and uv_bb_fits(
            bb_uv_min, bb_uv_max, self.preferred_tex_scale_bias
        ):
            self.tex_scale_bias = list(self.preferred_tex_scale_bias)
            return

        # set UV scale
        self.tex_scale_bias[0] = (bb_uv_max[0] - bb_uv_min[0]) * 0.5
        self.tex_scale_bias[1] = (bb_uv_max[1] - bb_uv_min[1]) * 0.5
        for i in range(2):
            self.tex_scale_bias[i] = (
                0.5 if self.tex_scale_bias[i] <= 0.0 else self.tex_scale_bias[i]
            )

        # set UV bias
        self.tex_scale_bias[2] = (bb_uv_max[0] + bb_uv_min[0]) * 0.5
        self.tex_scale_bias[3] = (bb_uv_max[1] + bb_uv_min[1]) * 0.5


def uv_bb_fits(bb_uv_min, bb_uv_max, tex_scale_bias):
    for axis in range(2):
        scale, bias = tex_scale_bias[axis], tex_scale_bias[axis + 2]
        tolerance = abs(scale) * 1e-5
        if scale <= 0.0:
            return False
        if bb_uv_min[axis] < bias - scale - tolerance or bb_uv_max[axis] > bias + scale + tolerance:
            return False
    return True


def inside_bounds(computed, stored):
    """True when computed bounds [min, max] lie inside stored bounds"""
    if stored is None:
        return False
    for lo, hi, slo, shi in zip(computed[0], computed[1], stored[0], stored[1]):
        tolerance = 1e-4 * max(shi - slo, 1e-3) + 1e-6 * max(abs(slo), abs(shi))
        if lo < slo - tolerance or hi > shi + tolerance:
            return False
    return True


def uv_bounds(tex_scale_bias):
    scale, bias = tex_scale_bias[0:2], tex_scale_bias[2:4]
    return [[b - s for s, b in zip(scale, bias)], [b + s for s, b in zip(scale, bias)]]


class PrimMeshWeighted(PrimMesh):
    """A different variant of PrimMesh. In addition to PrimMesh it also stores bone data"""

    def __init__(self):
        super().__init__()
        self.prim_mesh = PrimMesh()
        self.num_copy_bones = 0
        self.copy_bones = 0
        self.bone_indices = BoneIndices()
        self.bone_info = BoneInfo()
        # First Light: a block this module doesn't know, which meshes whose vertices have a
        # fourth bone have (bytes, or None)
        self.knt_block = None

    MAX_INFLUENCES = 6

    @staticmethod
    def pack_weights(vertex, influences, limit=MAX_INFLUENCES):
        """
        Stores up to @p limit (6 at most) (bone index, weight) influences on a vertex the way
        the game does: heaviest first, as bytes that add up to 255, unused slots zeroed
        """
        influences = sorted(
            ((b, w) for b, w in influences if w > 0), key=lambda x: -x[1]
        )[:limit]
        if not influences:
            influences = [(0, 1.0)]
        total = sum(w for _, w in influences)
        exact = [w * 255 / total for _, w in influences]
        quantized = [round(x) for x in exact]
        # make the bytes add up to 255, adjusting the ones rounding moved the most
        while sum(quantized) != 255:
            step = 1 if sum(quantized) < 255 else -1
            i = max(range(len(exact)), key=lambda i: (exact[i] - quantized[i]) * step)
            quantized[i] += step
        packed = sorted(
            ((b, q) for (b, _), q in zip(influences, quantized) if q > 0),
            key=lambda x: -x[1],
        )
        slots = packed + [(0, 0)] * (PrimMeshWeighted.MAX_INFLUENCES - len(packed))
        vertex.joint = [[b for b, _ in slots[0:4]], [b for b, _ in slots[4:6]] + [0, 0]]
        vertex.weight = [
            [q / 255 for _, q in slots[0:4]],
            [q / 255 for _, q in slots[4:6]] + [0, 0],
        ]

    def build_bone_tables(self):
        """
        Builds the bone info and bone indices from the vertex weights, the way the game does:
        every triangle is listed under the main bone (first slot) of each of its vertices
        """
        limit = max_bones(self.game)
        vertices = self.sub_mesh.vertexBuffer.vertices
        main_bone = [v.joint[0][0] for v in vertices]
        indices = self.sub_mesh.indices
        triangles = [indices[i : i + 3] for i in range(0, len(indices) - 2, 3)]

        bones = sorted({main_bone[v] for t in triangles for v in t})
        lists = {b: [] for b in bones}
        for t in triangles:
            for b in sorted({main_bone[v] for v in t}):
                lists[b].extend(t)

        self.bone_info = BoneInfo(self.game)
        data = [0, 0]  # total count, as a uint
        for local, bone in enumerate(bones):
            if bone >= limit:
                raise ValueError(
                    "Bone index %d is too high for a weighted mesh of %s, which can have %d bones"
                    % (bone, "007 First Light" if self.game == "KNT" else "HITMAN", limit)
                )
            self.bone_info.bone_remap[bone] = local
            # the accel entry has the real count, this u16 one wraps on huge meshes
            data.append((len(lists[bone]) + 1) & 0xFFFF)
            entry = BoneAccel()
            entry.offset = len(data)
            entry.num_indices = len(lists[bone])
            self.bone_info.accel_entries.append(entry)
            data.extend(lists[bone])
        data[0], data[1] = len(data) & 0xFFFF, len(data) >> 16
        self.bone_info.total_size = 4 + self.bone_info.remap_size() + 8 * len(bones)
        self.bone_indices = BoneIndices()
        self.bone_indices.bone_indices = data

    def read_knt_extra(self, br):
        bone_indices_offset = br.readUInt()
        bone_info_offset = br.readUInt()
        block_size = br.readUInt()
        block_offset = br.readUInt()
        self.knt_skin_offset = br.readUInt()
        br.file.read(12)
        old = br.tell()
        br.seek(bone_indices_offset)
        self.bone_indices.read(br)
        br.seek(bone_info_offset)
        self.bone_info = BoneInfo("KNT")
        self.bone_info.read(br)
        self.knt_block = None
        if block_size:
            br.seek(block_offset)
            self.knt_block = br.file.read(block_size)
        br.seek(old)

    def write_knt(self, br, flags):
        self.update()
        offsets = self.sub_mesh.write_knt(br, self, flags)
        bone_info_offset = write_shared(br, "bone info", self.bone_info.write)
        bone_indices_offset = write_shared(br, "bone indices", self.bone_indices.write)
        block_offset = 0
        if self.knt_block:
            def write_block(b):
                b.writeHex(self.knt_block)
                b.align(16)

            block_offset = write_shared(br, "knt block", write_block)

        def write_skin(b):
            self.sub_mesh.vertexBuffer.write_knt_skin(b)
            b.align(16)

        skin_offset = write_shared(br, "skin", write_skin)
        header_offset = self.write_knt_record(br, offsets)
        br.writeUInt(bone_indices_offset)
        br.writeUInt(bone_info_offset)
        br.writeUInt(len(self.knt_block) if self.knt_block else 0)
        br.writeUInt(block_offset)
        br.writeUInt(skin_offset)
        br.writeHex(bytes(12))
        return header_offset

    def read(self, br, flags):
        super().read(br, flags)
        self.num_copy_bones = br.readUInt()
        copy_bones_offset = br.readUInt()

        bone_indices_offset = br.readUInt()
        bone_info_offset = br.readUInt()

        br.seek(copy_bones_offset)
        self.copy_bones = 0  # empty, because unknown

        br.seek(bone_indices_offset)
        self.bone_indices.read(br)

        br.seek(bone_info_offset)
        self.bone_info.read(br)

    def write(self, br, flags):
        if self.game == "KNT":
            return self.write_knt(br, flags)
        self.update()
        sub_mesh_offset = self.sub_mesh.write(br, self, flags)

        bone_info_offset = write_shared(br, "bone info", self.bone_info.write)
        bone_indices_offset = write_shared(br, "bone indices", self.bone_indices.write)

        header_offset = br.tell()
        self.prim_object.write(br)

        br.writeUInt(sub_mesh_offset)

        br.writeFloatVec(self.pos_scale)
        br.writeFloatVec(self.pos_bias)
        br.writeFloatVec(self.tex_scale_bias)

        self.cloth_id.write(br)

        br.writeUInt(self.num_copy_bones)
        br.writeUInt(0)  # copy_bones offset PLACEHOLDER

        br.writeUInt(bone_indices_offset)
        br.writeUInt(bone_info_offset)

        br.align(16)
        return header_offset


def has_vertex_colors(mesh_flags, sub_mesh_flags, flags, game):
    """Whether the vertices have a colour stream. Meshes that use color1 have none, except
    weighted meshes, and in First Light meshes that also have bit 0x80 set"""
    if flags.isWeightedObject():
        return True
    if game == "KNT" and (mesh_flags.bitfield | sub_mesh_flags.bitfield) & 0x80:
        return True
    return not mesh_flags.useColor1() and not sub_mesh_flags.useColor1()


class VertexBuffer:
    """A helper class used to store and manage the vertices found inside a PrimSubMesh"""

    def __init__(self):
        self.vertices = []

    def read(
        self,
        br,
        num_vertices: int,
        num_uvchannels: int,
        mesh: PrimMesh,
        sub_mesh_color1: [],
        sub_mesh_flags: PrimObjectPropertyFlags,
        flags: PrimObjectHeaderPropertyFlags,
        game="HM3",
    ):
        self.vertices = [Vertex() for _ in range(num_vertices)]
        knt_weighted = game == "KNT" and flags.isWeightedObject()

        for vertex in self.vertices:
            if knt_weighted and not mesh.prim_object.properties.isHighResolution():
                x, y, z, w = (br.readShort() for _ in range(4))
                vertex.position = [
                    x * mesh.pos_scale[0] / 0x7FFF + mesh.pos_bias[0],
                    y * mesh.pos_scale[1] / 0x7FFF + mesh.pos_bias[1],
                    z * mesh.pos_scale[2] / 0x7FFF + mesh.pos_bias[2],
                    1,
                ]
                # the fourth bone, its weight is in the skin block
                vertex.joint[0][3] = w
            elif mesh.prim_object.properties.isHighResolution():
                vertex.position[0] = (
                    br.readFloat() * mesh.pos_scale[0]
                ) + mesh.pos_bias[0]
                vertex.position[1] = (
                    br.readFloat() * mesh.pos_scale[1]
                ) + mesh.pos_bias[1]
                vertex.position[2] = (
                    br.readFloat() * mesh.pos_scale[2]
                ) + mesh.pos_bias[2]
                vertex.position[3] = 1
            else:
                vertex.position = br.readShortQuantizedVecScaledBiased(
                    4, mesh.pos_scale, mesh.pos_bias
                )

        if knt_weighted:
            for vertex in self.vertices:
                vertex.knt_data = br.file.read(8)
        elif flags.isWeightedObject():
            for vertex in self.vertices:
                vertex.weight[0][0] = br.readUByte() / 255
                vertex.weight[0][1] = br.readUByte() / 255
                vertex.weight[0][2] = br.readUByte() / 255
                vertex.weight[0][3] = br.readUByte() / 255

                vertex.joint[0][0] = br.readUByte()
                vertex.joint[0][1] = br.readUByte()
                vertex.joint[0][2] = br.readUByte()
                vertex.joint[0][3] = br.readUByte()

                vertex.weight[1][0] = br.readUByte() / 255
                vertex.weight[1][1] = br.readUByte() / 255
                vertex.weight[1][2] = 0
                vertex.weight[1][3] = 0

                vertex.joint[1][0] = br.readUByte()
                vertex.joint[1][1] = br.readUByte()
                vertex.joint[1][2] = 0
                vertex.joint[1][3] = 0

        for vertex in self.vertices:
            vertex.normal = br.readUByteQuantizedVec(4)
            vertex.tangent = br.readUByteQuantizedVec(4)
            vertex.bitangent = br.readUByteQuantizedVec(4)
            vertex.uv = [0] * num_uvchannels
            for uv in range(num_uvchannels):
                vertex.uv[uv] = br.readShortQuantizedVecScaledBiased(
                    2, mesh.tex_scale_bias[0:2], mesh.tex_scale_bias[2:4]
                )

        if has_vertex_colors(mesh.prim_object.properties, sub_mesh_flags, flags, game):
            for vertex in self.vertices:
                vertex.color = br.readUByteVec(4)
        elif not mesh.prim_object.properties.useColor1():
            for vertex in self.vertices:
                vertex.color[0] = sub_mesh_color1[0]
                vertex.color[1] = sub_mesh_color1[1]
                vertex.color[2] = sub_mesh_color1[2]
                vertex.color[3] = sub_mesh_color1[3]

    def read_knt_skin(self, br):
        """
        The bones of First Light's weighted vertices: four weight bytes, and three 10 bit
        bone indices (the fourth is in the position)
        """
        for vertex in self.vertices:
            weights = br.readUByteVec(4)
            packed = br.readUInt()
            vertex.weight = [[w / 255 for w in weights], [0, 0, 0, 0]]
            # the game keeps the fourth bone of vertices that don't use it
            fourth = vertex.joint[0][3]
            vertex.joint = [
                [packed & 0x3FF, (packed >> 10) & 0x3FF, (packed >> 20) & 0x3FF, fourth],
                [0, 0, 0, 0],
            ]
            vertex.knt_skin_bits = packed >> 30

    def write_knt_skin(self, br):
        for vertex in self.vertices:
            for w in vertex.weight[0]:
                br.writeUByte(br.IOI_round(w))
            j = vertex.joint[0]
            for bone in j[:3]:
                if bone >= KNT_MAX_BONES:
                    raise ValueError("Bone index %d is too high for 007 First Light" % bone)
            br.writeUInt(
                j[0] | (j[1] << 10) | (j[2] << 20) | (getattr(vertex, "knt_skin_bits", 0) << 30)
            )

    def write(
        self,
        br,
        mesh,
        sub_mesh_flags: PrimObjectPropertyFlags,
        flags: PrimObjectHeaderPropertyFlags,
        game="HM3",
    ):
        if len(self.vertices) > 0:
            num_uvchannels = len(self.vertices[0].uv)
        else:
            num_uvchannels = 0
        knt_weighted = game == "KNT" and flags.isWeightedObject()
        # positions
        for vertex in self.vertices:
            if knt_weighted and not mesh.prim_object.properties.isHighResolution():
                # w is the fourth bone
                br.writeShortQuantizedVecScaledBiased(
                    vertex.position[:3], mesh.pos_scale, mesh.pos_bias
                )
                br.writeShort(vertex.joint[0][3])
            elif mesh.prim_object.properties.isHighResolution():
                br.writeFloat(
                    (vertex.position[0] - mesh.pos_bias[0]) / mesh.pos_scale[0]
                )
                br.writeFloat(
                    (vertex.position[1] - mesh.pos_bias[1]) / mesh.pos_scale[1]
                )
                br.writeFloat(
                    (vertex.position[2] - mesh.pos_bias[2]) / mesh.pos_scale[2]
                )
            else:
                br.writeShortQuantizedVecScaledBiased(
                    vertex.position, mesh.pos_scale, mesh.pos_bias
                )

        # joints and weights
        if knt_weighted:
            for vertex in self.vertices:
                br.writeHex(getattr(vertex, "knt_data", EMPTY_KNT_VERTEX_DATA))
        elif flags.isWeightedObject():
            for vertex in self.vertices:
                br.writeUByte(br.IOI_round(vertex.weight[0][0]))
                br.writeUByte(br.IOI_round(vertex.weight[0][1]))
                br.writeUByte(br.IOI_round(vertex.weight[0][2]))
                br.writeUByte(br.IOI_round(vertex.weight[0][3]))

                br.writeUByte(vertex.joint[0][0])
                br.writeUByte(vertex.joint[0][1])
                br.writeUByte(vertex.joint[0][2])
                br.writeUByte(vertex.joint[0][3])

                br.writeUByte(br.IOI_round(vertex.weight[1][0]))
                br.writeUByte(br.IOI_round(vertex.weight[1][1]))
                br.writeUByte(vertex.joint[1][0])
                br.writeUByte(vertex.joint[1][1])

        # ntb + uv
        for vertex in self.vertices:
            br.writeUByteQuantizedVec(vertex.normal)
            br.writeUByteQuantizedVec(vertex.tangent)
            br.writeUByteQuantizedVec(vertex.bitangent)
            for uv in range(num_uvchannels):
                br.writeShortQuantizedVecScaledBiased(
                    vertex.uv[uv], mesh.tex_scale_bias[0:2], mesh.tex_scale_bias[2:4]
                )

        # color
        if has_vertex_colors(mesh.prim_object.properties, sub_mesh_flags, flags, game):
            for vertex in self.vertices:
                br.writeUByteVec(vertex.color)


class PrimSubMesh:
    """Stores the mesh data. as well as the BoxColi and ClothData"""

    def __init__(self):
        self.prim_object = PrimObject(0)
        self.num_vertices = 0
        self.num_indices = 0
        self.num_additional_indices = 0
        self.num_uvchannels = 1
        self.dummy1 = bytes([0, 0, 0])
        self.vertexBuffer = VertexBuffer()
        self.indices = [0] * 0
        self.collision = BoxColi()
        self.cloth = -1
        self.num_additional_indices = 0

    def num_uv_channels(self):
        if len(self.vertexBuffer.vertices) > 0:
            return len(self.vertexBuffer.vertices[0].uv)
        return 0

    def read_knt(self, br, mesh, flags, num_vertices, vertices_offset, num_indices,
                 num_additional_indices, indices_offset, collision_offset, cloth_offset,
                 num_uvchannels):
        """Reads the mesh of a First Light object, whose record @p mesh has read"""
        # The record has one PrimObject for the mesh and its sub mesh
        self.prim_object = copy.copy(mesh.prim_object)
        self.prim_object.prims = Prims(0)
        self.num_uvchannels = num_uvchannels
        self.num_vertices = num_vertices
        self.num_additional_indices = num_additional_indices
        self.read_bounds = (list(self.prim_object.min), list(self.prim_object.max))
        br.seek(vertices_offset)
        self.vertexBuffer.read(
            br, num_vertices, num_uvchannels, mesh, self.prim_object.color1,
            self.prim_object.properties, flags, "KNT",
        )
        if mesh.prim_object.sub_type == PrimObjectSubtype.Weighted:
            br.seek(mesh.knt_skin_offset)
            self.vertexBuffer.read_knt_skin(br)
        br.seek(indices_offset)
        self.indices = [br.readUShort() for _ in range(num_indices + num_additional_indices)]
        br.seek(collision_offset)
        if mesh.prim_object.sub_type == PrimObjectSubtype.Linked:
            # First Light's linked meshes have a collision block of their own, kept as it is
            size = br.readUShort()
            br.seek(collision_offset)
            self.knt_linked_collision = br.file.read(size)
        else:
            self.collision.read(br)
        if cloth_offset != 0:
            br.seek(cloth_offset)
            self.cloth = ClothData()
            self.cloth.read(br, mesh, self)
        else:
            self.cloth = -1

    def write_knt(self, br, mesh, flags):
        """Writes the blocks of a First Light object. Returns their offsets for its record"""
        game = "KNT"

        def write_indices(b):
            for index in self.indices:
                b.writeUShort(index)
            b.align(16)

        def write_vertices(b):
            self.vertexBuffer.write(b, mesh, self.prim_object.properties, flags, game)
            b.align(16)

        def write_cloth(b):
            self.cloth.write(b, mesh)
            b.align(16)

        def write_collision(b):
            linked_collision = getattr(self, "knt_linked_collision", None)
            if linked_collision is not None and mesh.prim_object.sub_type == PrimObjectSubtype.Linked:
                b.writeHex(linked_collision)
            else:
                self.collision.write(b)
            b.align(16)

        # The record keeps the mesh's PrimObject, with the properties of both and what
        # HITMAN keeps in the sub mesh's: the variant, and the colour of meshes that have one
        mesh.prim_object.properties = PrimObjectPropertyFlags(
            mesh.prim_object.properties.bitfield | self.prim_object.properties.bitfield
        )
        mesh.prim_object.variant_id = self.prim_object.variant_id
        if self.prim_object.properties.useColor1():
            mesh.prim_object.color1 = list(self.prim_object.color1)
        self.prim_object.properties = mesh.prim_object.properties
        # In the game's order: linked meshes have their collision first, weighted meshes
        # their cloth before their collision, standard meshes after
        sub_type = mesh.prim_object.sub_type
        cloth_offset = 0

        def cloth():
            if self.cloth != -1:
                return write_shared(br, "cloth", write_cloth)
            return 0

        if sub_type == PrimObjectSubtype.Linked:
            coll_offset = write_shared(br, "collision", write_collision)
        index_offset = write_shared(br, "indices", write_indices)
        vert_offset = write_shared(br, "vertices", write_vertices)
        if sub_type == PrimObjectSubtype.Weighted:
            cloth_offset = cloth()
        if sub_type != PrimObjectSubtype.Linked:
            coll_offset = write_shared(br, "collision", write_collision)
        if sub_type != PrimObjectSubtype.Weighted:
            cloth_offset = cloth()
        return vert_offset, index_offset, coll_offset, cloth_offset

    def read(self, br, mesh: PrimMesh, flags: PrimObjectHeaderPropertyFlags):
        self.prim_object.read(br)

        num_vertices = br.readUInt()
        vertices_offset = br.readUInt()
        num_indices = br.readUInt()
        num_additional_indices = br.readUInt()
        indices_offset = br.readUInt()
        collision_offset = br.readUInt()
        cloth_offset = br.readUInt()
        self.num_uvchannels = num_uvchannels = br.readUInt()
        self.num_vertices = num_vertices
        self.num_additional_indices = num_additional_indices
        self.read_bounds = (list(self.prim_object.min), list(self.prim_object.max))

        # detour for vertices
        br.seek(vertices_offset)
        self.vertexBuffer.read(
            br,
            num_vertices,
            num_uvchannels,
            mesh,
            self.prim_object.color1,
            self.prim_object.properties,
            flags,
        )

        # detour for indices
        br.seek(indices_offset)
        self.indices = [-1] * (num_indices + num_additional_indices)
        for index in range(num_indices + num_additional_indices):
            self.indices[index] = br.readUShort()

        # detour for collision info
        br.seek(collision_offset)
        if mesh.prim_object.sub_type == PrimObjectSubtype.Linked:
            self.collision = LinkedCollision()
        self.collision.read(br)

        # The cloth block is kept as bytes here, cloth.py reads and writes what is in it
        if cloth_offset != 0:
            br.seek(cloth_offset)
            self.cloth = ClothData()
            self.cloth.read(br, mesh, self)
        else:
            self.cloth = -1

    def write(self, br, mesh, flags: PrimObjectHeaderPropertyFlags):
        def write_indices(b):
            for index in self.indices:
                b.writeUShort(index)
            b.align(16)

        def write_vertices(b):
            self.vertexBuffer.write(b, mesh, self.prim_object.properties, flags)
            b.align(16)

        def write_cloth(b):
            self.cloth.write(b, mesh)
            b.align(16)

        def write_collision(b):
            self.collision.write(b)
            b.align(16)

        cloth_offset = 0
        if mesh.prim_object.sub_type == PrimObjectSubtype.Linked:
            # the game has the collision of linked meshes first
            coll_offset = write_shared(br, "collision", write_collision)
            index_offset = write_shared(br, "indices", write_indices)
            vert_offset = write_shared(br, "vertices", write_vertices)
        else:
            index_offset = write_shared(br, "indices", write_indices)
            vert_offset = write_shared(br, "vertices", write_vertices)
            if self.cloth != -1:
                cloth_offset = write_shared(br, "cloth", write_cloth)
            coll_offset = write_shared(br, "collision", write_collision)
        header_offset = write_shared(
            br,
            "submesh",
            lambda b: self.write_header(
                b, mesh, index_offset, vert_offset, coll_offset, cloth_offset
            ),
        )

        def write_table(b):
            b.writeUInt(header_offset)
            b.writeUInt(0)  # padding
            b.writeUInt64(0)  # padding

        return write_shared(br, "submesh table", write_table)

    def write_header(self, br, mesh, index_offset, vert_offset, coll_offset, cloth_offset):
        # IOI uses a cleared primMesh object. so let's clear it here as well
        self.prim_object.lodmask = 0x0
        self.prim_object.wire_color = 0x0

        bb = mesh.calc_bounds(self)
        stored = getattr(self, "read_bounds", None)
        self.prim_object.min, self.prim_object.max = (
            stored if inside_bounds(bb, stored) else (bb[0], bb[1])
        )
        self.prim_object.write(br)

        num_vertices = len(self.vertexBuffer.vertices)
        br.writeUInt(num_vertices)
        br.writeUInt(vert_offset)
        br.writeUInt(len(self.indices))
        br.writeUInt(
            0
        )  # additional indices kept at 0, because we do not know their purpose
        br.writeUInt(index_offset)
        br.writeUInt(coll_offset)
        br.writeUInt(cloth_offset)

        if num_vertices > 0:
            num_uvchannels = len(self.vertexBuffer.vertices[0].uv)
        else:
            num_uvchannels = 0

        br.writeUInt(num_uvchannels)
        br.align(16)

    def calc_bb(self):
        bb_max = [-sys.float_info.max] * 3
        bb_min = [sys.float_info.max] * 3
        for vert in self.vertexBuffer.vertices:
            for axis in range(3):
                if bb_max[axis] < vert.position[axis]:
                    bb_max[axis] = vert.position[axis]

                if bb_min[axis] > vert.position[axis]:
                    bb_min[axis] = vert.position[axis]
        return [bb_min, bb_max]

    def calc_UVbb(self):
        bb_max = [-sys.float_info.max] * 3
        bb_min = [sys.float_info.max] * 3
        for vert in self.vertexBuffer.vertices:
            for uv in vert.uv:
                for axis in range(2):
                    bb_max[axis] = max(bb_max[axis], uv[axis])
                    bb_min[axis] = min(bb_min[axis], uv[axis])
        return [bb_min, bb_max]


class PrimObject:
    """A header class used to store information about PrimMesh and PrimSubMesh"""

    def __init__(self, type_preset: int):
        self.prims = Prims(type_preset)
        self.sub_type = PrimObjectSubtype(0)
        self.properties = PrimObjectPropertyFlags(0)
        self.lodmask = 0xFF
        self.variant_id = 0
        self.zbias = 0
        self.zoffset = 0
        self.material_id = 0
        self.wire_color = 0xFFFFFFFF
        self.color1 = [
            0xFF
        ] * 4  # global color used when useColor1 is set. only works inside PrimSubMesh
        self.min = [0] * 3
        self.max = [0] * 3

    def read(self, br, game="HM3"):
        self.prims.read(br)
        self.sub_type = PrimObjectSubtype(br.readUByte())
        if game == "KNT":
            self.lodmask = br.readUByte()
            self.properties = PrimObjectPropertyFlags(br.readUByte())
        else:
            self.properties = PrimObjectPropertyFlags(br.readUByte())
            self.lodmask = br.readUByte()
        self.variant_id = br.readUByte()
        self.zbias = br.readUByte()  # draws mesh in front of others
        self.zoffset = (
            br.readUByte()
        )  # will move the mesh towards the camera depending on the distance to it
        self.material_id = br.readUShort()
        self.wire_color = br.readUInt()

        # global color used when useColor1 is set. will only work when defined inside PrimSubMesh
        self.color1 = br.readUByteVec(4)

        self.min = br.readFloatVec(3)
        self.max = br.readFloatVec(3)

    def write(self, br, game="HM3"):
        self.prims.write(br)
        br.writeUByte(self.sub_type)
        if game == "KNT":
            br.writeUByte(self.lodmask)
            self.properties.write(br)
        else:
            self.properties.write(br)
            br.writeUByte(self.lodmask)
        br.writeUByte(self.variant_id)
        br.writeUByte(self.zbias)
        br.writeUByte(self.zoffset)
        br.writeUShort(self.material_id)
        br.writeUInt(self.wire_color)
        br.writeUByteVec(self.color1)

        br.writeFloatVec(self.min)
        br.writeFloatVec(self.max)


class BoneAccel:
    def __init__(self):
        self.offset = 0
        self.num_indices = 0

    def read(self, br):
        self.offset = br.readUInt()
        self.num_indices = br.readUInt()

    def write(self, br):
        br.writeUInt(self.offset)
        br.writeUInt(self.num_indices)


class BoneInfo:
    """
    Which bones the triangles are listed under (accel entries). HITMAN maps 255 bones with
    bytes (0xFF for none), First Light 1024 with 16 bit entries (0xFFFF for none)
    """

    def __init__(self, game="HM3"):
        self.game = game
        self.total_size = 0
        if game == "KNT":
            self.bone_remap = [0xFFFF] * KNT_MAX_BONES
        else:
            self.bone_remap = [0xFF] * 255
        self.pad = 0
        self.accel_entries = []

    def remap_size(self):
        return 2 * KNT_MAX_BONES if self.game == "KNT" else 256

    def read(self, br):
        self.total_size = br.readUShort()
        num_accel_entries = br.readUShort()
        if self.game == "KNT":
            self.bone_remap = [br.readUShort() for _ in range(KNT_MAX_BONES)]
        else:
            self.bone_remap = [0] * 255
            for i in range(255):
                self.bone_remap[i] = br.readUByte()
            self.pad = br.readUByte()

        self.accel_entries = [BoneAccel() for _ in range(num_accel_entries)]
        for accel_entry in self.accel_entries:
            accel_entry.read(br)

    def write(self, br):
        br.writeUShort(self.total_size)
        br.writeUShort(len(self.accel_entries))
        if self.game == "KNT":
            for entry in self.bone_remap:
                br.writeUShort(entry)
        else:
            for i in range(255):
                br.writeUByte(self.bone_remap[i])
            br.writeUByte(self.pad)

        for entry in self.accel_entries:
            entry.write(br)

        br.align(16)


class BoneIndices:
    def __init__(self):
        self.bone_indices = []

    def read(self, br):
        num_indices = br.readUInt()
        self.bone_indices = [0] * num_indices
        br.seek(
            br.tell() - 4
        )  # aligns the data to match the offset defined in the BonAccel entries
        for i in range(num_indices):
            self.bone_indices[i] = br.readUShort()

    def write(self, br):
        for index in self.bone_indices:
            br.writeUShort(index)

        br.align(16)


class ClothData:
    """
    The cloth block of a sub-mesh, as bytes: a cage's settings, constraints and mask (sized), or 20 bytes per
    vertex of a mesh that follows cages. cloth.py reads and writes what is in it
    """

    def __init__(self):
        self.size = 0
        self.cloth_data = [0] * self.size

    def read(self, br, mesh: PrimMesh, sub_mesh: PrimSubMesh):
        if mesh.cloth_id.isSmoll():
            self.size = br.readUInt()
            if mesh.game == "KNT":
                # First Light's size counts itself
                self.size -= 4
        else:
            self.size = 0x14 * sub_mesh.num_vertices
        self.cloth_data = [0] * self.size
        for i in range(self.size):
            self.cloth_data[i] = br.readUByte()

    def write(self, br, mesh):
        if mesh.cloth_id.isSmoll():
            br.writeUInt(len(self.cloth_data) + (4 if mesh.game == "KNT" else 0))
        for b in self.cloth_data:
            br.writeUByte(b)


class PrimHeader:
    """Small header class used by other header classes"""

    def __init__(self, type_preset):
        self.draw_destination = 0
        self.pack_type = 0
        self.type = PrimType(type_preset)

    def read(self, br):
        self.draw_destination = br.readUByte()
        self.pack_type = br.readUByte()
        self.type = PrimType(br.readUShort())

    def write(self, br):
        br.writeUByte(self.draw_destination)
        br.writeUByte(self.pack_type)
        br.writeUShort(self.type)


class Prims:
    """
    Wrapper class for PrimHeader.
    I'm not quite sure why it exists, but here it is :)
    """

    def __init__(self, type_preset: int):
        self.prim_header = PrimHeader(type_preset)

    def read(self, br):
        self.prim_header.read(br)

    def write(self, br):
        self.prim_header.write(br)


def object_table_fits(count, offset, header_offset):
    """Whether a table of @p count object offsets at @p offset fits before the header"""
    return 0 <= count < 0x10000 and offset % 4 == 0 and 16 <= offset and \
        offset + 4 * count <= header_offset


class KntSideData:
    """
    Data some First Light meshes have that this module doesn't know: a record of 48 bytes
    with four offsets (and counts) into the data before it, kept as it is
    """

    OFFSETS = (0, 2, 4, 6)

    def __init__(self):
        self.record = b""
        self.data = b""

    def read(self, br, offset):
        br.seek(offset)
        self.record = br.file.read(48)
        start = struct.unpack_from("<I", self.record)[0]
        br.seek(start)
        self.data = br.file.read(offset - start)

    def write(self, br):
        br.align(16)
        start = br.tell()
        br.writeHex(self.data)
        values = list(struct.unpack("<12I", self.record))
        shift = start - values[0]
        for i in self.OFFSETS:
            values[i] += shift
        offset = br.tell()
        br.writeHex(struct.pack("<12I", *values))
        return offset


# First Light's header flag of PRIMs that have a volume (see KntVolume)
KNT_HEADER_FLAG_VOLUME = 0x10


class KntVolume:
    """
    A grid of bytes some First Light PRIMs have, with its size and a few numbers, kept as it
    is. Their header has the flag KNT_HEADER_FLAG_VOLUME
    """

    def __init__(self):
        self.record = b""
        self.grid = b""

    def read(self, br, offset, end):
        br.seek(offset)
        self.record = br.file.read(end - offset)
        grid_offset, x, y, z = struct.unpack_from("<4I", self.record)
        br.seek(grid_offset)
        self.grid = br.file.read(x * y * z)

    def write(self, br):
        grid_offset = br.tell()
        br.writeHex(self.grid)
        br.align(16)
        offset = br.tell()
        br.writeHex(struct.pack("<I", grid_offset) + self.record[4:])
        return offset


class PrimObjectHeader:
    """Global RenderPrimitive header. used by all objects defined"""

    def __init__(self):
        self.prims = Prims(1)
        self.property_flags = PrimObjectHeaderPropertyFlags(0)
        self.bone_rig_resource_index = 0xFFFFFFFF
        self.min = [sys.float_info.max] * 3
        self.max = [-sys.float_info.max] * 3
        self.object_table = []
        # The game the PRIM is for, see GAMES
        self.game = "HM3"
        self.knt_volume = None

    def read(self, br):
        header_offset = br.tell()
        self.prims.read(br)
        self.property_flags = PrimObjectHeaderPropertyFlags(br.readUInt())
        self.bone_rig_resource_index = br.readUInt()
        fields = [br.readUInt() for _ in range(3)]
        # First Light's header has an offset before the object count. The object table is
        # before the header, so only one of the two readings fits
        self.game = "HM3"
        if not object_table_fits(fields[0], fields[1], header_offset) and \
                object_table_fits(fields[1], fields[2], header_offset):
            self.game = "KNT"
        self.read_game = self.game
        if self.game == "KNT":
            volume_offset, num_objects, object_table_offset = fields
        else:
            num_objects, object_table_offset = fields[:2]
            br.seek(br.tell() - 4)

        self.min = br.readFloatVec(3)
        self.max = br.readFloatVec(3)

        self.knt_volume = None
        if self.game == "KNT" and volume_offset != 0xFFFFFFFF:
            self.knt_volume = KntVolume()
            self.knt_volume.read(br, volume_offset, object_table_offset)

        br.seek(object_table_offset)
        object_table_offsets = [-1] * num_objects
        for obj in range(num_objects):
            object_table_offsets[obj] = br.readInt()

        self.object_table = [-1] * num_objects
        for obj in range(num_objects):
            br.seek(object_table_offsets[obj])
            if self.game == "KNT":
                if br.file.read(5)[4] == PrimObjectSubtype.Weighted:
                    self.object_table[obj] = PrimMeshWeighted()
                else:
                    self.object_table[obj] = PrimMesh()
                br.seek(object_table_offsets[obj])
                self.object_table[obj].read_knt(br, self.property_flags)
            elif self.property_flags.isWeightedObject():
                self.object_table[obj] = PrimMeshWeighted()
                self.object_table[obj].read(br, self.property_flags)
            else:
                self.object_table[obj] = PrimMesh()
                self.object_table[obj].read(br, self.property_flags)

    def write(self, br):
        knt = self.game == "KNT"
        obj_offsets = []
        for obj in self.object_table:
            if obj is not None:
                obj.game = self.game
                if knt:
                    self.prepare_knt(obj)
                else:
                    self.prepare_hm3(obj)
                obj_offsets.append(obj.write(br, self.property_flags))

                self.append_bb(obj.prim_object.min, obj.prim_object.max)

        # HITMAN's PRIMs have frames, First Light's don't have the flag
        if knt:
            self.property_flags.bitfield &= ~0x2
        elif getattr(self, "read_game", "HM3") == "KNT":
            self.property_flags.bitfield |= 0x2

        volume_offset = 0xFFFFFFFF
        if knt and self.knt_volume is not None:
            br.align(16)
            volume_offset = self.knt_volume.write(br)
            self.property_flags.bitfield |= KNT_HEADER_FLAG_VOLUME
        else:
            # HITMAN doesn't have this flag
            self.property_flags.bitfield &= ~KNT_HEADER_FLAG_VOLUME

        obj_table_offset = br.tell()
        for offset in obj_offsets:
            br.writeUInt(offset)

        br.align(16)

        header_offset = br.tell()
        self.prims.write(br)
        self.property_flags.write(br)

        if self.bone_rig_resource_index < 0:
            br.writeUInt(0xFFFFFFFF)
        else:
            br.writeUInt(self.bone_rig_resource_index)

        if knt:
            br.writeUInt(volume_offset)
        br.writeUInt(len(obj_offsets))
        br.writeUInt(obj_table_offset)

        br.writeFloatVec(self.min)
        br.writeFloatVec(self.max)

        if br.tell() % 8 != 0:
            br.writeUInt(0)
        return header_offset

    def prepare_knt(self, obj):
        """
        Gets a mesh read from a HITMAN PRIM ready to be written for First Light: what doesn't
        fit is left out
        """
        if obj.prim_object.sub_type == PrimObjectSubtype.Weighted:
            limit = max_influences("KNT", obj.knt_block is not None)
            packed = False
            for vertex in obj.sub_mesh.vertexBuffer.vertices:
                influences = [
                    (j, w)
                    for js, ws in zip(vertex.joint, vertex.weight)
                    for j, w in zip(js, ws)
                    if w > 0
                ]
                if len(influences) > limit or any(w > 0 for w in vertex.weight[1]):
                    PrimMeshWeighted.pack_weights(vertex, influences, limit)
                    packed = True
            if packed or obj.bone_info.game != "KNT":
                obj.build_bone_tables()

    def prepare_hm3(self, obj):
        """Gets a mesh read from a First Light PRIM ready to be written for HITMAN"""
        if obj.prim_object.sub_type == PrimObjectSubtype.Weighted:
            if obj.bone_info.game == "HM3":
                return
            for vertex in obj.sub_mesh.vertexBuffer.vertices:
                for joints, weights in zip(vertex.joint, vertex.weight):
                    for k in range(4):
                        if weights[k] <= 0:
                            joints[k] = 0
                        elif joints[k] >= HM3_MAX_BONES:
                            raise ValueError(
                                "Bone index %d is too high for a weighted mesh of HITMAN, "
                                "which can have %d bones" % (joints[k], HM3_MAX_BONES)
                            )
            obj.build_bone_tables()

    def append_bb(self, bb_min: [], bb_max: []):
        for axis in range(3):
            if bb_min[axis] < self.min[axis]:
                self.min[axis] = bb_min[axis]
            if bb_max[axis] > self.max[axis]:
                self.max[axis] = bb_max[axis]


def readHeader(br):
    """ "Global function to read only the header of a RenderPrimitive, used to fast file identification"""
    offset = br.readUInt()
    br.seek(offset)
    header_values = PrimObjectHeader()
    header_values.prims.read(br)
    header_values.property_flags = PrimObjectHeaderPropertyFlags(br.readUInt())
    header_values.bone_rig_resource_index = br.readUInt()
    fields = [br.readUInt() for _ in range(3)]
    if not object_table_fits(fields[0], fields[1], offset) and \
            object_table_fits(fields[1], fields[2], offset):
        header_values.game = "KNT"
    else:
        br.seek(br.tell() - 4)
    header_values.min = br.readFloatVec(3)
    header_values.max = br.readFloatVec(3)
    return header_values


class RenderPrimitive:
    """
    RenderPrimitive class, represents the .prim file format.
    It contains a multitude of meshes and properties.
    The RenderPrimitive format has built-in support for: armatures, bounding boxes, collision and cloth physics.
    """

    def __init__(self):
        self.header = PrimObjectHeader()

    def read(self, br):
        offset = br.readUInt()
        br.seek(offset)
        self.header.read(br)

    def write(self, br):
        br.writeUInt64(420)  # PLACEHOLDER
        br.writeUInt64(0)  # padding
        header_offset = self.header.write(br)
        br.seek(0)
        br.writeUInt64(header_offset)

    def num_objects(self):
        num = 0
        for obj in self.header.object_table:
            if obj is not None:
                num = num + 1

        return num
