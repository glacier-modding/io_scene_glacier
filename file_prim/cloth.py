"""
Cloth in weighted PRIMs.

A mesh whose cloth id has the 0x80 bit is a cloth cage: a low resolution grid of quads the game simulates as
particles. The low 6 bits of its cloth id are its number. Its cloth block is:
    u16 size of the settings, u16 version (2), u32 size of the constraints
    settings: gravity, frequency, stiffness and so on, 148 bytes, or none
    constraints: per particle, 8 u16 particle indices (0xFFFF for none), its neighbours on the quad grid,
        in slots going around it: slot s and s + 4 point in opposite directions, even slots along quad
        edges, odd slots across quad diagonals, turned by where the fixed particles are
    u32 mask: bit k set when meshes with cloth id k + 1 follow this cage
    8 zero bytes

Particles are the cage's vertices ordered by group: blue 0 (fixed to the bones) first, then alpha 0, then the
rest, each group in vertex order. Blue is how far a particle can move away from where the bones put it.

Other meshes with cloth data follow the cages whose mask has their cloth id, and index the particles of those
cages one after the other, in order of cage number. They store a 20 byte record per vertex:
four particle indices (a quad of a cage), four bilinear weights summing to 65535,
the vertex colour's blue channel twice (how much the vertex follows the cloth) and two more bytes.
A vertex with blue 0 does not follow the cloth and has indices 0xFFFF and the rest 0.

This module does not use bpy.
"""

import collections
import hashlib
import struct

import numpy as np

RECORD = struct.Struct("<4H4H4B")
UNBOUND = (0xFFFF,) * 4 + (0,) * 8
CAGE_BIT = 0x80
CAGE_VERSION = 2
NONE = 0xFFFF

# Settings of the jacket cage of 47's signature suit, for new cages
DEFAULT_SETTINGS = bytes.fromhex(
    "010000000000704200000000cdcc4c3d0000000000000000b81e1dc10000803f"
    "cdcccc3d0000803f01000000000000000000003f0000003f000000000000803f"
    "0000803f0000803f9976967e9a99993f9a99993f9a99993f0100000000000000"
    "0200000000000000020000000400000006000000040000000001000100000000"
    "cdcc4c3e9a99593f00000000000000000000003f"
)


def is_cage(cloth_id):
    return cloth_id & CAGE_BIT == CAGE_BIT


def cage_number(cloth_id):
    return cloth_id & 0x3F


def particle_order(colors):
    """Vertex index of every particle"""

    def group(c):
        return 0 if c[2] == 0 else 1 if c[3] == 0 else 2

    return sorted(range(len(colors)), key=lambda k: (group(colors[k]), k))


def cage_particles(sub_mesh):
    """Particle positions and quads (as particle indices) of a cage sub mesh"""
    vertices = sub_mesh.vertexBuffer.vertices
    order = particle_order([v.color for v in vertices])
    particle_of = {v: p for p, v in enumerate(order)}
    positions = np.array([vertices[v].position[:3] for v in order], dtype=np.float64)
    quads, _ = pair_triangles(triangles(sub_mesh.indices))
    quads = [[particle_of[v] for v in quad] for quad in quads]
    return positions, np.array(quads, dtype=np.int64).reshape(-1, 4)


def triangles(indices):
    return [tuple(indices[k : k + 3]) for k in range(0, len(indices) - 2, 3)]


def pair_triangles(tris):
    """
    The quads of a cage: pairs of triangles that share an edge, as loops in the triangles' winding.
    Consecutive triangles are paired first, as the game does, then the rest by shared edges.
    Returns the quads and the triangles left over
    """
    quads, left = [], []
    t = 0
    while t < len(tris):
        quad = quad_from_triangles(tris[t], tris[t + 1]) if t + 1 < len(tris) else None
        if quad is not None:
            quads.append(quad)
            t += 2
        else:
            left.append(tris[t])
            t += 1
    if len(left) > 1:
        by_edge = collections.defaultdict(list)
        for i, tri in enumerate(left):
            for k in range(3):
                by_edge[frozenset((tri[k], tri[(k + 1) % 3]))].append(i)
        used = set()
        for i, tri in enumerate(left):
            if i in used:
                continue
            for k in range(3):
                for j in by_edge[frozenset((tri[k], tri[(k + 1) % 3]))]:
                    if j != i and j not in used and i not in used:
                        quad = quad_from_triangles(tri, left[j])
                        if quad is not None:
                            quads.append(quad)
                            used.update((i, j))
        left = [tri for i, tri in enumerate(left) if i not in used]
    return quads, left


def quad_from_triangles(a, b):
    """The quad loop of two triangles that share an edge, as the game builds them"""
    extra = [v for v in b if v not in a]
    if len(extra) != 1:
        return None
    for i in range(3):
        a0, a1, a2 = a[i], a[(i + 1) % 3], a[(i + 2) % 3]
        if a1 in b and a2 in b:
            return (a0, a1, extra[0], a2)
    return None


def read_records(data, num_vertices):
    data = bytes(data)
    return [RECORD.unpack_from(data, RECORD.size * i) for i in range(num_vertices)]


def write_records(records):
    return b"".join(RECORD.pack(*r) for r in records)


def bilinear_weights(u, v):
    return np.stack([(1 - u) * (1 - v), u * (1 - v), u * v, (1 - u) * v], axis=-1)


def project_to_quads(points, quad_positions, iterations=8):
    """
    Bilinear coordinates (u, v) of every point on every quad, clamped to the quad, and the distance to it.
    points: (n, 3), quad_positions: (m, 4, 3). Returns u, v, distance with shape (n, m)
    """
    p = points[:, None, :]
    q0, q1, q2, q3 = (quad_positions[None, :, k, :] for k in range(4))
    u = np.full(p.shape[:2], 0.5)
    v = np.full(p.shape[:2], 0.5)
    for _ in range(iterations):
        uu, vv = u[..., None], v[..., None]
        s = (1 - uu) * (1 - vv) * q0 + uu * (1 - vv) * q1 + uu * vv * q2 + (1 - uu) * vv * q3
        du = (1 - vv) * (q1 - q0) + vv * (q2 - q3)
        dv = (1 - uu) * (q3 - q0) + uu * (q2 - q1)
        r = s - p
        # Gauss-Newton step on |s(u, v) - p|^2
        a = (du * du).sum(-1)
        b = (du * dv).sum(-1)
        c = (dv * dv).sum(-1)
        gu = (du * r).sum(-1)
        gv = (dv * r).sum(-1)
        det = a * c - b * b
        det = np.where(np.abs(det) < 1e-20, 1e-20, det)
        u = np.clip(u - (c * gu - b * gv) / det, 0.0, 1.0)
        v = np.clip(v - (a * gv - b * gu) / det, 0.0, 1.0)
    w = bilinear_weights(u, v)
    s = (w[..., None] * quad_positions[None]).sum(-2)
    return u, v, np.linalg.norm(s - p, axis=-1)


def quantize_weights(w):
    """Weights as u16, truncated like the game's (they sum to 65532..65535)"""
    q = np.floor(np.asarray(w) * 65535).astype(np.int64)
    return np.clip(q, 0, 65535)


def bind(points, blues, extras, particles, quads, max_distance, chunk=512):
    """
    Records for vertices at points, following the cage particles through quads.
    blues: the vertices' colour blue channel (0..255), extras: the last two record bytes of each vertex.
    Vertices with blue 0, or further than max_distance from every quad, do not follow the cloth.
    Returns the records and the number of vertices too far away.
    """
    records = [UNBOUND] * len(points)
    if len(quads) == 0:
        return records, int(sum(1 for b in blues if b))
    quad_positions = particles[quads]
    todo = [i for i, b in enumerate(blues) if b]
    too_far = 0
    for start in range(0, len(todo), chunk):
        ids = todo[start : start + chunk]
        u, v, dist = project_to_quads(points[ids], quad_positions)
        best = dist.argmin(1)
        for row, i in enumerate(ids):
            k = best[row]
            if dist[row, k] > max_distance:
                too_far += 1
                continue
            w = quantize_weights(bilinear_weights(u[row, k], v[row, k]))
            records[i] = (
                *quads[k].tolist(),
                *w.tolist(),
                blues[i],
                blues[i],
                *extras[i],
            )
    return records, too_far


def record_error(points, records, particles):
    """Median distance between the points and where their records place them"""
    bound = [i for i, r in enumerate(records) if r[0] != 0xFFFF]
    if not bound:
        return 0.0
    rec = np.array([records[i] for i in bound])
    if rec[:, :4].max() >= len(particles):
        return np.inf
    w = rec[:, 4:8] / 65535.0
    placed = (particles[rec[:, :4]] * w[..., None]).sum(1)
    return float(np.median(np.linalg.norm(placed - points[bound], axis=1)))


def quad_pairs(tris):
    """Every pair of vertices on a side or across a diagonal of a quad"""
    pairs = set()
    for a, b, c, d in pair_triangles(tris)[0]:
        pairs.update(frozenset(p) for p in ((a, b), (b, c), (c, d), (d, a), (a, c), (b, d)))
    return pairs


def topology(tris, vertex_ids=None):
    """A fingerprint of the quads of a cage, by vertex_ids (default: vertex index)"""
    ids = (lambda v: v) if vertex_ids is None else vertex_ids.__getitem__
    pairs = sorted(tuple(sorted(ids(v) for v in pair)) for pair in quad_pairs(tris))
    return hashlib.sha1(repr(pairs).encode()).hexdigest()


def read_cage(data, num_vertices):
    """Settings, constraints (8 particle indices per particle) and follower mask of a cage's cloth block"""
    data = bytes(data)
    size = struct.unpack_from("<H", data, 0)[0]
    settings = data[8 : 8 + size]
    start = 8 + size
    constraints = [struct.unpack_from("<8H", data, start + 16 * p) for p in range(num_vertices)]
    mask = struct.unpack_from("<I", data, start + 16 * num_vertices)[0]
    return settings, constraints, mask


def write_cage(settings, constraints, mask):
    return (
        struct.pack("<HHI", len(settings), CAGE_VERSION, 16 * len(constraints))
        + bytes(settings)
        + b"".join(struct.pack("<8H", *c) for c in constraints)
        + struct.pack("<I", mask)
        + bytes(8)
    )


def followed_cages(cloth_id, masks):
    """Numbers of the cages a mesh with this cloth id follows, given each cage number's mask"""
    if not 1 <= cloth_id <= 32:
        return []
    return sorted(n for n, mask in masks.items() if mask >> (cloth_id - 1) & 1)


def _slot_relations(quad, s):
    a, b, c, d = quad
    rel = [(a, b, s), (b, c, s + 2), (c, d, s + 4), (d, a, s + 6), (a, c, s + 1), (b, d, s + 3)]
    return [(x, y, k % 8) for x, y, k in rel] + [(y, x, (k + 4) % 8) for x, y, k in rel]


def neighbour_slots(tris, hint=None, start=2):
    """
    The constraint slots of a cage from its triangles: a dict (vertex, vertex) -> slot.
    Quads are numbered around in their winding, starting with slot start on the first edge of the first quad of
    each connected part (2: then rotate_grid gives the game's own constraints). A part is turned to match hint, a dict (vertex, vertex) -> slot of an earlier version of
    the cage, where it has one; turn the others with rotate_grid.
    Returns the slots, how many could not be given (around vertices that are not in 4 quads),
    and how many triangles are not in a quad
    """
    quads, left = pair_triangles(tris)
    edge_quads = collections.defaultdict(list)
    for qi, q in enumerate(quads):
        for i in range(4):
            edge_quads[frozenset((q[i], q[(i + 1) % 4]))].append((qi, i))
    turn = [None] * len(quads)
    parts = []
    for seed in range(len(quads)):
        if turn[seed] is not None:
            continue
        turn[seed] = start
        members, stack = [seed], [seed]
        while stack:
            qi = stack.pop()
            q = quads[qi]
            for i in range(4):
                u = q[i]
                for qj, j in edge_quads[frozenset((u, q[(i + 1) % 4]))]:
                    if turn[qj] is None:
                        same = quads[qj][j] == u
                        turn[qj] = (turn[qi] + 2 * i - 2 * j + (0 if same else 4)) % 8
                        members.append(qj)
                        stack.append(qj)
        parts.append(members)
    if hint:
        for members in parts:
            votes = collections.Counter()
            for qi in members:
                for x, y, k in _slot_relations(quads[qi], turn[qi]):
                    if k % 2 == 0 and (x, y) in hint:
                        votes[(hint[(x, y)] - k) % 8] += 1
            if votes:
                r = votes.most_common(1)[0][0]
                for qi in members:
                    turn[qi] = (turn[qi] + r) % 8

    slots, taken, missed = {}, set(), 0
    for qi, q in enumerate(quads):
        for x, y, k in _slot_relations(q, turn[qi]):
            if (x, y) in slots:
                missed += slots[(x, y)] != k
            elif (x, k) in taken:
                missed += 1
            else:
                slots[(x, y)] = k
                taken.add((x, k))
    return slots, missed, len(left)


def rotate_grid(constraints, num_fixed, keep=()):
    """
    Turns each connected part of a cage's constraints as the game's own tools do (ZCLOTH_SYSTEM::RotateGrid):
    by counting how fixed particles (the first num_fixed) border the others. Parts with a particle in keep stay
    """
    n = len(constraints)
    island = [-1] * n
    islands = 0
    for s in range(n):
        if island[s] >= 0:
            continue
        island[s] = islands
        stack = [s]
        while stack:
            p = stack.pop()
            for q in constraints[p]:
                if q != NONE and island[q] < 0:
                    island[q] = islands
                    stack.append(q)
        islands += 1
    constraints = list(constraints)
    kept = {island[p] for p in keep}
    for i in range(islands):
        if i in kept:
            continue
        a = b = c = d = 0
        for p in range(min(num_fixed, n)):
            if island[p] != i:
                continue
            fixed = [q != NONE and q < num_fixed for q in constraints[p]]
            other = [q != NONE and q >= num_fixed for q in constraints[p]]
            if fixed[2]:
                a += other[4] and other[3]
                b += other[0] and other[1]
            if fixed[0]:
                c += other[6] and other[7]
                d += other[2] and other[1]
        most = max(a, b, c, d)
        r = 4 if most == a else 2 if most == d else 6 if most == c else 0
        if r:
            for p in range(n):
                if island[p] == i:
                    constraints[p] = tuple(constraints[p][(r + k) & 7] for k in range(8))
    return constraints


def constraints_from_slots(order, slots):
    """Per particle, its 8 neighbour particles, from neighbour_slots"""
    particle_of = {v: p for p, v in enumerate(order)}
    constraints = [[NONE] * 8 for _ in order]
    for (x, y), k in slots.items():
        constraints[particle_of[x]][k] = particle_of[y]
    return [tuple(c) for c in constraints]
