"""
Facial animation in MJBA files (SFacePoseFloatChannelCollection): one weight per face
pose (Jaw_Open, Eye_L_Blink, ...) for every frame. The poses themselves, the bone
offsets a weight of 1 adds, are in the BORG of the character.

Layout, offsets relative to the start of the block:

0x00    uint64 offset of the channels, uint64 offset of the sections
0x10    uint32 (unused), uint16 channel count, uint16 frame count
        channels: uint64 name offset, uint32 id (CRC32 of the name), uint32 pad
        sections: uint64 offset, uint64 size, one for every 32 frames
        names, 0 terminated
        sections, 128 byte aligned relative to the animation source header

A section stores 32 frames of every channel. A channel is a uint32 mask and a uint16
for every set bit, padded to 4 bytes. The values are the coefficients of a Haar wavelet
transform of the 32 weights, quantized to -10..10. Bit 0 is the average, the rest are
the differences between the two halves of a span, depth first: the 32 frame span, then
everything in its first half, then everything in its second half. Coefficients smaller
than 0.001 aren't stored. Frames past the end of the animation repeat the average.

This file doesn't depend on Blender.
"""

import struct
import zlib

import numpy as np

PAD = b"\xcd"
SECTION_FRAMES = 32
RANGE = 20.0
THRESHOLD = 0.001


def pose_id(name):
    return zlib.crc32(name.encode("utf-8"))


def _decode_channel(mask, raw):
    values = iter(np.asarray(raw, float) * RANGE / 65535 - RANGE / 2)
    coefficients = [next(values) if mask >> i & 1 else 0.0 for i in range(32)]
    out = np.full(SECTION_FRAMES, coefficients[0])
    position = [1]

    def node(start, span):
        difference = coefficients[position[0]]
        position[0] += 1
        out[start : start + span // 2] += difference
        out[start + span // 2 : start + span] -= difference
        if span > 2:
            node(start, span // 2)
            node(start + span // 2, span // 2)

    node(0, SECTION_FRAMES)
    return out


def _encode_channel(weights):
    weights = np.asarray(weights, float)
    if len(weights) < SECTION_FRAMES:
        weights = np.concatenate(
            [weights, np.full(SECTION_FRAMES - len(weights), weights.mean())]
        )
    coefficients = [weights.mean()]

    def node(values):
        half = len(values) // 2
        coefficients.append((values[:half].mean() - values[half:].mean()) / 2)
        if len(values) > 2:
            node(values[:half])
            node(values[half:])

    node(weights)
    mask, raw = 0, []
    for i, value in enumerate(coefficients):
        if abs(value) > THRESHOLD:
            mask |= 1 << i
            quantized = (min(max(value, -9.99999), 9.99999) + RANGE / 2) / RANGE
            raw.append(int(quantized * 65535 + 0.5))
    data = struct.pack("<I%dH" % len(raw), mask, *raw)
    return data + bytes(-len(data) % 4)


class FaceAnimation:
    """weights: [frame, channel] floats, names: one per channel"""

    def __init__(self, names=(), weights=None, ids=None):
        self.names = list(names)
        self.ids = list(ids) if ids is not None else [pose_id(n) for n in self.names]
        self.weights = (
            np.zeros((0, len(self.names))) if weights is None else np.asarray(weights)
        )
        self._raw = None
        self._decoded = None

    @classmethod
    def from_bytes(cls, data):
        channels, sections, _, count, frames = struct.unpack_from("<QQIHH", data, 0)
        names, ids = [], []
        for i in range(count):
            name, uid = struct.unpack_from("<QI", data, channels + 16 * i)
            names.append(data[name : data.index(b"\0", name)].decode("utf-8", "replace"))
            ids.append(uid)
        weights = np.zeros(((frames + 31) // 32 * 32, count))
        for s in range((frames + 31) // 32):
            position, _ = struct.unpack_from("<QQ", data, sections + 16 * s)
            for c in range(count):
                (mask,) = struct.unpack_from("<I", data, position)
                n = bin(mask).count("1")
                raw = np.frombuffer(data, "<u2", n, position + 4)
                weights[32 * s : 32 * s + 32, c] = _decode_channel(mask, raw)
                position += (2 * n + 7) & ~3
        face = cls(names, weights[:frames], ids)
        face._raw = bytes(data)
        face._decoded = face.weights.copy()
        return face

    @property
    def frame_count(self):
        return len(self.weights)

    def to_bytes(self, start):
        """start: where the block begins, relative to the animation source header"""
        if (
            self._raw is not None
            and self._decoded.shape == np.shape(self.weights)
            and np.array_equal(self._decoded, self.weights)
        ):
            return self._raw
        frames, count = np.shape(self.weights)
        sections = (frames + 31) // 32
        out = bytearray(struct.pack("<QQ", 0x18, 0x18 + 16 * count))
        out += PAD * 4 + struct.pack("<HH", count, frames)
        names = bytearray()
        name_offsets = []
        names_start = 0x18 + 16 * count + 16 * sections
        for name in self.names:
            name_offsets.append(names_start + len(names))
            names += name.encode("utf-8") + b"\0"
        for offset, uid in zip(name_offsets, self.ids):
            out += struct.pack("<QI", offset, uid) + PAD * 4
        table = len(out)
        out += bytes(16 * sections)
        out += names
        for s in range(sections):
            out += PAD * (-(start + len(out)) % 128)
            section = bytearray()
            for c in range(count):
                section += _encode_channel(self.weights[32 * s : 32 * s + 32, c])
            section += bytes(-len(section) % 128)
            struct.pack_into("<QQ", out, table + 16 * s, len(out), len(section))
            out += section
        return bytes(out)


def _quat_matrix(q):
    """xyzw quaternions [..., 4] to rotation matrices [..., 3, 3]"""
    x, y, z, w = np.moveaxis(np.asarray(q, float), -1, 0)
    rows = [
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ]
    return np.moveaxis(np.array(rows), [0, 1], [-2, -1])


class FacePoses:
    """
    The face poses of a BORG (bone rig). A pose moves some bones of the face; the game
    blends them with the weights of the animation, for every bone of a pose:

        local rotation = local rotation * (sin(-weight * w) * xyz, cos(-weight * w))
        local position = local position + weight * position

    where xyzw is the stored rotation: an axis and a (half) angle. Positions are in
    meters, like the BORG.
    """

    def __init__(self, borg):
        self.names = [_text(n) for n in borg.names_list]
        self.bone_names = [_text(b.name) for b in borg.bone_definitions]
        self.parents = [b.prev_bone_nr for b in borg.bone_definitions]
        self.poses = {}
        for i, name in enumerate(self.names):
            start, count = borg.pose_entry_index[i], borg.pose_bone_count_array[i]
            self.poses[name] = [
                (
                    borg.pose_bone_indices[k],
                    np.array(borg.pose_bones[k].quat, float),
                    np.array(borg.pose_bones[k].pos[:3], float),
                )
                for k in range(start, start + count)
            ]
        self.rest_local = []
        for svq in borg.bind_poses:
            matrix = np.eye(4)
            matrix[:3, :3] = _quat_matrix(svq.rotation)
            matrix[:3, 3] = svq.position[:3]
            self.rest_local.append(matrix)
        self.rest_global = []
        for i, parent in enumerate(self.parents):
            local = self.rest_local[i]
            self.rest_global.append(
                local if parent < 0 or parent >= i else self.rest_global[parent] @ local
            )
        self.bones = sorted({bone for pose in self.poses.values() for bone, _, _ in pose})

    @classmethod
    def load(cls, path):
        from .. import io_binary
        from ..file_borg.format import BoneRig

        borg = BoneRig()
        with open(path, "rb") as f:
            borg.read(io_binary.BinaryReader(f))
        return cls(borg)

    def deltas(self, names, weights):
        """
        weights: [frame, channel] for the poses called names.
        Returns {BORG bone: [frame, 4, 4]}, the change of every moved bone relative to
        its rest pose, in the bone's own space.
        """
        weights = np.asarray(weights, float)
        frames = len(weights)
        rotations = {b: np.repeat(np.eye(3)[None], frames, 0) for b in self.bones}
        moves = {b: np.zeros((frames, 3)) for b in self.bones}
        for c, name in enumerate(names):
            pose = self.poses.get(name)
            if pose is None:
                continue
            w = weights[:, c]
            used = np.abs(w) >= THRESHOLD
            for bone, q, position in pose:
                angle = -w * q[3]
                quats = np.zeros((frames, 4))
                quats[:, :3] = np.sin(angle)[:, None] * q[:3]
                quats[:, 3] = np.cos(angle)
                quats[~used] = (0, 0, 0, 1)
                rotations[bone] = rotations[bone] @ _quat_matrix(quats)
                moves[bone] += (w * used)[:, None] * position
        out = {}
        for bone in self.bones:
            matrices = np.repeat(np.eye(4)[None], frames, 0)
            matrices[:, :3, :3] = rotations[bone]
            # The move is in the space of the parent
            matrices[:, :3, 3] = moves[bone] @ self.rest_local[bone][:3, :3]
            out[bone] = matrices
        return out


def _text(value):
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
