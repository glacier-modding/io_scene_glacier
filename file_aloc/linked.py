"""
Collision of linked meshes that break into pieces: an ALOC of data type SHATTER_LINKED
(144), with collision type SHATTER_LINKED (16) and the mesh type "BCP".

After the header comes the number of pieces, then for every piece:

    uint32   bone index in the BORG
    uint32   index of the parent bone
    char[]   bone name, ending with a zero byte
    uint32   1 for a piece that stays in place when the object breaks, such as the glass left
             in a frame, and in HITMAN for the intact object, else 0
    uint32   unknown, 0
    uint32   First Light only: unknown, 0
    float32  its share of the mass
    float32  First Light only: its share of the mass of the piece it is a part of
    char[]   path of the effect it breaks with, ending with a zero byte, mostly empty
    uint32   number of the pieces it touches, then their bone indices (uint32)
    uint32   size of its primitives block ("ICP"), 0 if none
    uint32   size of its convex meshes block ("CVX"), 0 if none
    the primitives block, then the convex meshes block
    float32  First Light only: its bounds in the object, 3 for the minimum and 3 for the
             maximum

One piece holds the whole object while it is intact: the parent of the others, which isn't
a part of another piece. Pieces have boxes, capsules, spheres and convex hulls. A shape's position and rotation are those of its bone in the object, and its vertices are
in the bone's space. This file doesn't depend on Blender.
"""

import struct

HEADER = struct.pack("<II", 144, 16) + b"ID\x05\x00\x00\x00PhysXBCP\x00"
LAYER = 2  # the collision layer of the game's pieces
GAMES = ("HM3", "KNT")
# their sizes, then the collision layer, flags this module doesn't know, position and rotation
SHAPES = {b"BOX": "<3f2I3f4f", b"CAP": "<2f2I3f4f", b"SPH": "<f2I3f4f"}


class Shape:
    """
    A box (size: its half extents), capsule (its radius and length), sphere (its radius)
    or convex hull (vertices, in the space of its position and rotation) of a piece
    """

    def __init__(self, kind, layer, position, rotation, size=(), vertices=(), flags=0):
        self.kind = kind  # "BOX", "CAP", "SPH" or "CVX"
        self.layer = layer
        self.flags = flags
        self.position = tuple(position)
        self.rotation = tuple(rotation)  # a quaternion, xyzw
        self.size = tuple(size)
        self.vertices = list(vertices)


class Piece:
    def __init__(self, bone, parent, name):
        self.bone = bone
        self.parent = parent
        self.name = name
        self.stays = False
        self.unknown = 0
        self.unknown2 = 0  # First Light
        self.mass = 0.0
        self.part = 1.0  # First Light: its share of the mass of its parent
        self.effect = ""
        self.neighbours = []
        self.primitives = b""  # the whole "ICP" block
        self.convex = b""  # the whole "CVX" block
        self.bounds = (0.0,) * 6  # First Light

    def __repr__(self):
        return "Piece(%d %s, %d neighbours)" % (self.bone, self.name, len(self.neighbours))

    def shapes(self):
        """Its boxes, capsules, spheres and convex hulls"""
        shapes = []
        if self.primitives:
            (count,) = struct.unpack_from("<I", self.primitives, 4)
            o = 8
            for _ in range(count):
                kind = self.primitives[o : o + 3]
                layout = SHAPES[kind]
                values = struct.unpack_from(layout, self.primitives, o + 4)
                o += 4 + struct.calcsize(layout)
                layer, flags = values[-9:-7]
                shapes.append(
                    Shape(
                        kind.decode(),
                        layer,
                        values[-7:-4],
                        values[-4:],
                        size=values[:-9],
                        flags=flags,
                    )
                )
        if self.convex:
            (count,) = struct.unpack_from("<I", self.convex, 4)
            o = 8
            for _ in range(count):
                # each hull has its layer, flags, position and rotation before PhysX's data
                mesh = self.convex.index(b"NXS\x01", o)
                layer, flags, *place = struct.unpack_from("<2I3f4f", self.convex, mesh - 36)
                o = mesh + 16
                while self.convex[o : o + 4] == b"ICE\x01":
                    o += 12  # chunks with a version, of which First Light has one less
                (vertices,) = struct.unpack_from("<I", self.convex, o)
                o += 16
                points = struct.unpack_from("<%df" % (3 * vertices), self.convex, o)
                o += 12 * vertices
                shapes.append(
                    Shape(
                        "CVX",
                        layer,
                        place[:3],
                        place[3:],
                        vertices=[points[i : i + 3] for i in range(0, len(points), 3)],
                        flags=flags,
                    )
                )
        return shapes


def read_string(data, o):
    end = data.index(b"\0", o)
    return data[o:end].decode("utf-8", "replace"), end + 1


def read_pieces(data, game):
    knt = game == "KNT"
    (count,) = struct.unpack_from("<I", data, 23)
    o = 27
    pieces = []
    for _ in range(count):
        bone, parent = struct.unpack_from("<II", data, o)
        name, o = read_string(data, o + 8)
        piece = Piece(bone, parent, name)
        if knt:
            values = struct.unpack_from("<IIIff", data, o)
            stays, piece.unknown, piece.unknown2, piece.mass, piece.part = values
            o += 20
        else:
            stays, piece.unknown, piece.mass = struct.unpack_from("<IIf", data, o)
            o += 12
        piece.stays = bool(stays)
        piece.effect, o = read_string(data, o)
        (n,) = struct.unpack_from("<I", data, o)
        piece.neighbours = list(struct.unpack_from("<%dI" % n, data, o + 4))
        o += 4 + 4 * n
        primitives, convex = struct.unpack_from("<II", data, o)
        o += 8
        piece.primitives = data[o : o + primitives]
        o += primitives
        piece.convex = data[o : o + convex]
        o += convex
        if (primitives and piece.primitives[:4] != b"ICP\0") or (
            convex and piece.convex[:4] != b"CVX\0"
        ):
            raise ValueError("A piece has no shapes where they should be")
        if knt:
            piece.bounds = struct.unpack_from("<6f", data, o)
            o += 24
        pieces.append(piece)
    if o != len(data):
        raise ValueError("The pieces end at byte %d of %d" % (o, len(data)))
    return pieces


def read(data):
    """The pieces of a BCP ALOC (bytes), and the game it is of: "HM3" or "KNT" (First Light)"""
    if data[:4] != HEADER[:4] or data[19:22] != b"BCP":
        raise ValueError("Not the collision of a linked mesh that breaks into pieces")
    # Nothing in the header tells the games apart, but only one layout fits a file
    for game in GAMES:
        try:
            return read_pieces(data, game), game
        except (ValueError, struct.error):
            continue
    raise ValueError("Its pieces are not laid out like those of HITMAN or 007 First Light")


def intact_pieces(pieces):
    """
    The pieces whose shapes are the object while it is intact: those that aren't a part of
    another, or the parts of one that has no shapes
    """
    bones = {piece.bone for piece in pieces}
    parts = {}
    roots = []
    for piece in pieces:
        if piece.parent in bones and piece.parent != piece.bone:
            parts.setdefault(piece.parent, []).append(piece)
        else:
            roots.append(piece)
    found = []
    seen = set()
    while roots:
        piece = roots.pop(0)
        if piece.bone in seen:
            continue
        seen.add(piece.bone)
        if piece.primitives or piece.convex:
            found.append(piece)
        else:
            roots += parts.get(piece.bone, [])
    return found


def write(pieces, game="HM3", collision_type=16):
    knt = game == "KNT"
    out = [HEADER[:4], struct.pack("<I", collision_type), HEADER[8:], struct.pack("<I", len(pieces))]
    for p in pieces:
        out.append(struct.pack("<II", p.bone, p.parent))
        out.append(p.name.encode("utf-8") + b"\0")
        out.append(struct.pack("<II", int(p.stays), p.unknown))
        if knt:
            out.append(struct.pack("<Iff", p.unknown2, p.mass, p.part))
        else:
            out.append(struct.pack("<f", p.mass))
        out.append(p.effect.encode("utf-8") + b"\0")
        out.append(struct.pack("<I", len(p.neighbours)))
        out.append(struct.pack("<%dI" % len(p.neighbours), *p.neighbours))
        out.append(struct.pack("<II", len(p.primitives), len(p.convex)))
        out.append(p.primitives)
        out.append(p.convex)
        if knt:
            out.append(struct.pack("<6f", *p.bounds))
    return b"".join(out)


def primitives_block(shapes):
    """The block of boxes, capsules and spheres (Shape)"""
    out = [b"ICP\0", struct.pack("<I", len(shapes))]
    for s in shapes:
        kind = s.kind.encode()
        out.append(kind + b"\0")
        out.append(struct.pack(SHAPES[kind], *s.size, s.layer, s.flags, *s.position, *s.rotation))
    return b"".join(out)


def convex_block(hulls):
    """hulls: cooked convex meshes from cook_hull"""
    return b"".join([b"CVX\0", struct.pack("<I", len(hulls))] + list(hulls))


def cook_hull(
    physics_class, vertices, position, rotation=(0.0, 0.0, 0.0, 1.0), layer=LAYER, flags=0
):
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
    physics.add_convex_mesh(list(vertices), indices, layer)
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
    struct.pack_into("<2I3f4f", mesh, 0, layer, flags, *position, *rotation)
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
    root.stays = True
    root.mass = 1.0
    root.primitives = primitives_block(
        [
            Shape(
                "BOX",
                LAYER,
                [(hi[a] + lo[a]) / 2 for a in range(3)],
                (0.0, 0.0, 0.0, 1.0),
                size=[(hi[a] - lo[a]) / 2 for a in range(3)],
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
