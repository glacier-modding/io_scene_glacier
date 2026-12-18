"""
Cloth in weighted PRIMs.

A mesh whose cloth id has the 0x80 bit is a cloth cage: a low resolution mesh the game simulates as particles.
Its cloth block holds the simulation settings and constraints, written back unchanged.

Other meshes with cloth data follow one or more cages. They store a 20 byte record per vertex:
four particle indices (a quad of the cage), four bilinear weights summing to 65535,
the vertex colour's blue channel twice (how much the vertex follows the cloth) and two more bytes.
A vertex with blue 0 does not follow the cloth and has indices 0xFFFF and the rest 0.

Particles are the cage's vertices ordered by group: blue 0 (fixed) first, then alpha 0, then the rest,
each group in vertex order. A mesh that follows several cages indexes their particles one after the other,
in order of the cages' cloth ids.

This module does not use bpy.
"""

import itertools
import struct

import numpy as np

RECORD = struct.Struct("<4H4H4B")
UNBOUND = (0xFFFF,) * 4 + (0,) * 8
CAGE_BIT = 0x80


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
    quads = []
    idx = sub_mesh.indices
    tris = [tuple(idx[k : k + 3]) for k in range(0, len(idx) - 2, 3)]
    for a, b in zip(tris[0::2], tris[1::2]):
        quad = quad_from_triangles(a, b)
        if quad is not None:
            quads.append([particle_of[v] for v in quad])
    return positions, np.array(quads, dtype=np.int64).reshape(-1, 4)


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


def find_cages(points, records, cages, cloth_id, tolerance=0.05):
    """
    Which cages (keys of cages, a dict key -> (cloth id, particles)) a mesh with these records follows.
    Old style cages (no 0x40 bit) are chosen by number, the others by trying every combination.
    Returns a list of keys in particle order, or None
    """
    bound = [r for r in records if r[0] != 0xFFFF]
    if not bound:
        return None
    by_number = [k for k, (cid, _) in cages.items() if cage_number(cid) == cloth_id]
    if by_number and not cages[by_number[0]][0] & 0x40:
        return by_number
    highest = max(max(r[:4]) for r in bound)
    ordered = sorted(cages, key=lambda k: cage_number(cages[k][0]))
    best = None
    for count in range(1, min(len(ordered), 4) + 1):
        for combo in itertools.combinations(ordered, count):
            sizes = [len(cages[k][1]) for k in combo]
            if sum(sizes) <= highest or sum(sizes[:-1]) > highest:
                continue
            particles = np.concatenate([cages[k][1] for k in combo])
            err = record_error(points, records, particles)
            if best is None or err < best[0]:
                best = (err, list(combo))
    if best is None or best[0] > tolerance:
        return None
    return best[1]
