"""
Collision of linked meshes that break into pieces: an ALOC of data type SHATTER_LINKED
(144), with collision type SHATTER_LINKED (16) and the mesh type "BCP".

After the header comes the number of pieces, then for every piece:

    uint32   bone index in the BORG
    uint32   index of the parent bone
    char[]   bone name, ending with a zero byte
    uint32   1 for the piece that holds the whole object while it is intact, else 0
    uint32   unknown, 0
    float32  its share of the mass
    uint8    unknown, 0
    uint32   number of the pieces it touches, then their bone indices (uint32)
    uint32   size of its primitives block ("ICP"), 0 if none
    uint32   size of its convex meshes block ("CVX"), 0 if none
    the primitives block, then the convex meshes block

The intact piece (the root bone of the pieces) has boxes, the others a convex hull each.
A shape's position and rotation are those of its bone in the object, and its vertices are
in the bone's space. This file doesn't depend on Blender.
"""

import struct

HEADER = struct.pack("<II", 144, 16) + b"ID\x05\x00\x00\x00PhysXBCP\x00"
LAYER = 2  # the collision layer of the game's pieces


class Piece:
    def __init__(self, bone, parent, name):
        self.bone = bone
        self.parent = parent
        self.name = name
        self.intact = False
        self.unknown = 0
        self.mass = 0.0
        self.flag = 0
        self.neighbours = []
        self.primitives = b""  # the whole "ICP" block
        self.convex = b""  # the whole "CVX" block

    def __repr__(self):
        return "Piece(%d %s, %d neighbours)" % (self.bone, self.name, len(self.neighbours))


def read(data):
    """The pieces of a BCP ALOC (bytes)"""
    if data[:4] != HEADER[:4] or data[19:22] != b"BCP":
        raise ValueError("Not the collision of a linked mesh that breaks into pieces")
    (count,) = struct.unpack_from("<I", data, 23)
    o = 27
    pieces = []
    for _ in range(count):
        bone, parent = struct.unpack_from("<II", data, o)
        o += 8
        end = data.index(b"\0", o)
        piece = Piece(bone, parent, data[o:end].decode("utf-8", "replace"))
        o = end + 1
        intact, piece.unknown, piece.mass = struct.unpack_from("<IIf", data, o)
        piece.intact = bool(intact)
        piece.flag = data[o + 12]
        o += 13
        (n,) = struct.unpack_from("<I", data, o)
        piece.neighbours = list(struct.unpack_from("<%dI" % n, data, o + 4))
        o += 4 + 4 * n
        primitives, convex = struct.unpack_from("<II", data, o)
        o += 8
        piece.primitives = data[o : o + primitives]
        o += primitives
        piece.convex = data[o : o + convex]
        o += convex
        pieces.append(piece)
    return pieces


def write(pieces):
    out = [HEADER, struct.pack("<I", len(pieces))]
    for p in pieces:
        out.append(struct.pack("<II", p.bone, p.parent))
        out.append(p.name.encode("utf-8") + b"\0")
        out.append(struct.pack("<IIfB", int(p.intact), p.unknown, p.mass, p.flag))
        out.append(struct.pack("<I", len(p.neighbours)))
        out.append(struct.pack("<%dI" % len(p.neighbours), *p.neighbours))
        out.append(struct.pack("<II", len(p.primitives), len(p.convex)))
        out.append(p.primitives)
        out.append(p.convex)
    return b"".join(out)


def boxes_block(boxes):
    """boxes: [(half extents, position, rotation quaternion xyzw)] in the object"""
    out = [b"ICP\0", struct.pack("<I", len(boxes))]
    for half, position, rotation in boxes:
        out.append(b"BOX\0")
        out.append(struct.pack("<3fQ3f4f", *half, LAYER, *position, *rotation))
    return b"".join(out)


def convex_block(hulls):
    """hulls: cooked convex meshes from cook_hull"""
    return b"".join([b"CVX\0", struct.pack("<I", len(hulls))] + list(hulls))


def cook_hull(physics_class, vertices, position, rotation=(0.0, 0.0, 0.0, 1.0)):
    """
    A convex hull of vertices (flat list, in the bone's space), cooked by PhysX (the
    add-on's alocgen library), placed at position and rotation in the object
    """
    import os
    import tempfile

    from .format import PhysicsCollisionSettings, PhysicsCollisionType, PhysicsDataType

    physics = physics_class()
    settings = PhysicsCollisionSettings()
    settings.data_type = PhysicsDataType.CONVEX_MESH
    settings.collider_type = PhysicsCollisionType.RIGIDBODY
    physics.set_collision_settings(settings)
    count = len(vertices) // 3
    # alocgen makes the hull of the points it is given; the triangles only need to be valid
    indices = []
    for i in range(1, count - 1):
        indices += [0, i, i + 1]
    physics.add_convex_mesh(list(vertices), indices, LAYER)
    handle, path = tempfile.mkstemp(suffix=".aloc")
    os.close(handle)
    try:
        physics.write(path.encode())
        with open(path, "rb") as f:
            data = f.read()
    finally:
        os.remove(path)
    if data[19:22] != b"CVX" or struct.unpack_from("<I", data, 23)[0] != 1:
        raise ValueError("PhysX could not make a convex hull of %d points" % count)
    mesh = bytearray(data[27:])
    # layer (uint64), then position and rotation
    struct.pack_into("<3f4f", mesh, 8, *position, *rotation)
    return bytes(mesh)


def touching(bounds, margin=0.01):
    """For bounds [(min, max)], the indices each one touches (with a margin in meters)"""
    out = []
    for i, (lo, hi) in enumerate(bounds):
        near = []
        for j, (lo2, hi2) in enumerate(bounds):
            if i != j and all(
                lo[a] - margin <= hi2[a] and lo2[a] - margin <= hi[a] for a in range(3)
            ):
                near.append(j)
        out.append(near)
    return out


def build(names, parents, positions, points, intact_bone=1, physics_class=None):
    """
    The pieces of an object. names, parents and positions (in the object) are those of
    the BORG's bones; points maps a bone index to the points of its piece, in the object.
    The intact bone gets a box around every piece; every other bone with points gets a
    convex hull of them. Returns the pieces, and the bones without points as warnings.
    """
    if physics_class is None:
        from .format import Physics as physics_class
    bones = [b for b in sorted(points) if b != intact_bone and len(points[b]) >= 4]
    bounds = []
    for b in bones:
        xs = points[b]
        bounds.append(
            (
                [min(p[a] for p in xs) for a in range(3)],
                [max(p[a] for p in xs) for a in range(3)],
            )
        )
    volumes = [
        max((hi[0] - lo[0]) * (hi[1] - lo[1]) * (hi[2] - lo[2]), 1e-9) for lo, hi in bounds
    ]
    total = sum(volumes) or 1.0
    near = touching(bounds)

    root = Piece(intact_bone, max(parents[intact_bone], 0), names[intact_bone])
    root.intact = True
    root.mass = 1.0
    root.primitives = boxes_block(
        [
            (
                [(hi[a] - lo[a]) / 2 for a in range(3)],
                [(hi[a] + lo[a]) / 2 for a in range(3)],
                (0.0, 0.0, 0.0, 1.0),
            )
            for lo, hi in bounds
        ]
    )
    pieces = [root]
    for k, b in enumerate(bones):
        piece = Piece(b, max(parents[b], 0), names[b])
        piece.mass = volumes[k] / total
        piece.neighbours = [bones[j] for j in near[k]]
        origin = positions[b]
        local = [c - origin[i % 3] for p in points[b] for i, c in enumerate(p)]
        piece.convex = convex_block([cook_hull(physics_class, local, origin)])
        pieces.append(piece)
    skipped = [
        names[b]
        for b in range(len(names))
        if b not in (0, intact_bone) and b not in bones
    ]
    return pieces, skipped
