"""
Reader/writer for MJBA (Morpheme joint animation) files.

Layout, verified against HITMAN 3 (World of Assassination) files:

0x00    int64 reference index of the MRTR, int64 reference index of the ATMD (-1 = none)
0x10    3x4 float matrix: the start of the take in its scene. Its rows are the x, y
        and z axes, the last one the position in meters. Camera takes are placed with
        it, the trajectory moves them from there.
0x40    field of view: uint64 data offset, uint32 count, uint32 fps, float[count]
        (degrees, vertical, camera takes only)
        bone scales:  uint64 data offset, uint32 frames, uint32 bones, uint32 fps (the
                      whole part of the frame rate of the animation), pad, float3[frames][bones]
        bone map:     uint32 rig bone count, uint32 animated bone count, uint64 offset x2,
                      uint16 rig->animation (0xFFFF = not animated), uint16 animation->rig
        ...           aligned to 128 bytes, then the animation source header
                      (ZAnimSourceIOI, 0x50 bytes). Its uint64 at 0x40 is the offset of
                      the facial animation from the start of the header, 0 = none.
        the animation itself, the trajectory (root motion, 8 floats a frame: rotation
        xyzw, position xyz in centimeters, pad), then the facial animation (face.py)

Rotations are 4x uint16: value / 32767 - 1.
Positions are three signed 21 bit integers (z, y, x from the lowest bit) times a
per-axis scale, in centimeters.

Bones flagged in the bind mask are stored relative to two bind transforms:
    local rotation = pre_rotation @ rotation @ post_rotation
    local position = pre_position + pre_rotation @ position
Bones that aren't flagged store their local transform directly.

This file doesn't depend on Blender.
"""

import struct

import numpy as np

from .face import FaceAnimation

PAD = b"\xcd"
# The animation source header (ZAnimSourceIOI) is the same in every file, apart from the
# offset of the facial animation at 0x40
SOURCE_HEADER = bytes.fromhex(
    "00" * 24 + "cd" * 24 + "0100" + "cd" * 6 + "48" + "00" * 23
)
POSITION_STEPS = 1 << 20


class MjbaError(Exception):
    pass


def _decode_rotations(data):
    return np.frombuffer(data, "<u2").reshape(-1, 4) / 32767.0 - 1.0


def _encode_rotations(values):
    ints = np.rint((np.asarray(values, float) + 1.0) * 32767.0)
    return np.clip(ints, 0, 65535).astype("<u2").reshape(-1, 4)


def _decode_positions(data):
    packed = np.frombuffer(data, "<u8")
    ints = np.stack(
        [(packed >> np.uint64(21 * i)) & np.uint64(0x1FFFFF) for i in (2, 1, 0)], -1
    ).astype(np.int64)
    return np.where(ints >= POSITION_STEPS, ints - 2 * POSITION_STEPS, ints)


def _encode_positions(values, scale):
    ints = np.rint(np.asarray(values, float).reshape(-1, 3) / scale)
    ints = np.clip(ints, -POSITION_STEPS, POSITION_STEPS - 1).astype(np.int64)
    ints = (ints & 0x1FFFFF).astype(np.uint64)
    packed = (
        ints[:, 2] | (ints[:, 1] << np.uint64(21)) | (ints[:, 0] << np.uint64(42))
    )
    return packed.astype("<u8")


def _mask_to_bools(data, count):
    return np.unpackbits(np.frombuffer(data, np.uint8), bitorder="little")[
        :count
    ].astype(bool)


def _bools_to_mask(bools, size):
    return np.packbits(bools, bitorder="little").tobytes().ljust(size, b"\0")


def resample(track, count):
    """Stretch a per-frame track to a different number of frames."""
    track = np.asarray(track)
    if len(track) == count or len(track) == 0:
        return track
    nearest = np.rint(np.linspace(0, len(track) - 1, count)).astype(int)
    return track[nearest]


class Mjba:
    def __init__(self):
        self.mrtr_index = 0
        self.atmd_index = -1
        self.transform = (1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0, 0, 0, 0)
        self.curve_header = (0, 0)  # data offset, fps
        self.curve = np.zeros(0, "<f4")
        self.scales = np.zeros((0, 0, 3), "<f4")
        self.rig_bone_count = 0
        self.bones = []  # rig index of every animated bone
        self.fps = 30
        self.rotations = None  # [frame, bone, xyzw]
        self.positions = None  # [frame, bone, xyz]
        self.position_scale = np.ones(3)
        self.static_rotations = None
        self.static_positions = None
        self.uses_bind = None  # one bool per animated bone
        self.bind = None  # (post rot, pre rot, pre pos, post pos) or None
        self.trajectory = None  # [frame, rotation xyzw + position xyz + 0]
        self._header = b""
        self.face = None  # FaceAnimation
        self.has_trajectory = True

    @property
    def frame_count(self):
        return len(self.rotations)

    # -------------------------------------------------------------- reading

    @classmethod
    def load(cls, path):
        with open(path, "rb") as f:
            return cls.from_bytes(f.read())

    @classmethod
    def from_bytes(cls, data):
        """Reads HITMAN 3 MJBAs, and Hitman: Absolution ones (see absolution.py)"""
        from .absolution import AbsolutionMjba, is_absolution

        if is_absolution(data):
            return AbsolutionMjba.from_bytes(data)
        try:
            return cls()._read(data)
        except (struct.error, ValueError, IndexError, OverflowError) as error:
            raise MjbaError("Not a supported MJBA file (%s)" % error)

    def _read(self, data):
        def get(fmt, offset):
            return struct.unpack_from("<" + fmt, data, offset)

        def take(size):
            nonlocal pos
            if size < 0 or pos + size > len(data):
                raise MjbaError("The MJBA file is truncated or has an unknown layout")
            pos += size
            return data[pos - size : pos]

        self.mrtr_index, self.atmd_index = get("2q", 0)
        self.transform = get("12f", 0x10)
        offset, count, curve_fps = get("QII", 0x40)
        self.curve_header = (offset, curve_fps)
        pos = 0x50
        self.curve = np.frombuffer(take(count * 4), "<f4")

        _, frames, channels, whole_fps = get("QIII", pos)
        pos += 24
        self.scales = np.frombuffer(take(frames * channels * 12), "<f4").reshape(
            frames, channels, 3
        )

        base = pos
        self.rig_bone_count, bone_count, _, bones_offset = get("IIQQ", base)
        self.bones = list(get("%dH" % bone_count, base + bones_offset))
        pos = base + (bones_offset + bone_count * 2 + 127) // 128 * 128
        self._header = take(0x50)
        anim = pos

        stored_count, = get("H", anim + 4)
        frame_count, fps, size = get("IfI", anim + 16)
        static_rot_count, static_pos_count = get("2H", anim + 36)
        self.position_scale = np.array(get("3f", anim + 40), float)
        has_bind = data[anim + 52]
        end = anim + 24 + size
        # The animation's frame rate can have a fraction (29.97), the bone scale header
        # only keeps the whole part
        if stored_count != bone_count or int(fps) != whole_fps or frame_count == 0:
            raise MjbaError("Unknown MJBA layout")
        self.fps = fps if fps != int(fps) else int(fps)

        pos = anim + 56
        mask_size = (bone_count + 63) // 64 * 8
        self.static_rotations = _mask_to_bools(take(mask_size), bone_count)
        self.static_positions = _mask_to_bools(take(mask_size), bone_count)
        self.uses_bind = np.zeros(bone_count, bool)
        if has_bind:
            bind_mask = take((bone_count + 31) // 32 * 8)
            self.uses_bind = _mask_to_bools(bind_mask, bone_count)
        if (
            self.static_rotations.sum() != static_rot_count
            or self.static_positions.sum() != static_pos_count
        ):
            raise MjbaError("Unknown MJBA layout")

        def channel(static, decode, width):
            statics = int(static.sum())
            out = np.zeros((frame_count, bone_count, width))
            out[:, static] = decode(take(8 * statics))
            moving = bone_count - statics
            out[:, ~static] = decode(take(8 * moving * frame_count)).reshape(
                frame_count, moving, width
            )
            bind = decode(take(16 * bone_count)) if has_bind else None
            return out, bind

        self.rotations, bind_rot = channel(self.static_rotations, _decode_rotations, 4)
        positions, bind_pos = channel(self.static_positions, _decode_positions, 3)
        self.positions = positions * self.position_scale
        if has_bind:
            bind_pos = bind_pos * self.position_scale
            self.bind = (
                bind_rot[0::2],
                bind_rot[1::2],
                bind_pos[:bone_count],
                bind_pos[bone_count:],
            )
        # Some single pose files have no size, no padding and no trajectory
        self.has_trajectory = size != 0
        if not self.has_trajectory:
            self.trajectory = np.zeros((frame_count, 8))
            self.trajectory[:, 3] = 1
        else:
            if not 0 <= end - pos < 16:
                raise MjbaError("Unknown MJBA layout")
            pos = end
            self.trajectory = (
                np.frombuffer(take(frame_count * 32), "<f4")
                .reshape(-1, 8)
                .astype(float)
            )
        face_offset, = struct.unpack_from("<Q", self._header, 0x40)
        if face_offset:
            if anim - 0x50 + face_offset != pos:
                raise MjbaError("Unknown MJBA layout (facial animation)")
            self.face = FaceAnimation.from_bytes(data[pos:])
        elif pos != len(data):
            raise MjbaError("Unknown MJBA layout")
        return self

    # -------------------------------------------------------------- writing

    def update_static(self):
        """Find the channels that never change, these are only stored once."""
        rot = _encode_rotations(self.rotations).reshape(self.rotations.shape)
        self.static_rotations = (rot == rot[:1]).all(axis=(0, 2))

        largest = np.abs(self.positions).max(axis=(0, 1))
        if self.bind is not None:
            for bind in self.bind[2:]:
                largest = np.maximum(largest, np.abs(bind).max(axis=0))
        # The game's files always have 5% of headroom
        largest[largest < 1e-6] = 1.0
        self.position_scale = np.array(largest * 1.05 / POSITION_STEPS, "<f4").astype(
            float
        )
        pos = _encode_positions(self.positions, self.position_scale).reshape(
            self.positions.shape[:2]
        )
        self.static_positions = (pos == pos[:1]).all(axis=0)

    def set_fps(self, fps):
        fps = float(np.float32(fps))
        self.fps = int(fps) if fps == int(fps) else fps
        if len(self.curve):
            # The data follows the header. A file without a curve can have offset 0.
            self.curve_header = (16, int(round(self.fps)))

    def save(self, path):
        data = self.to_bytes()
        with open(path, "wb") as f:
            f.write(data)

    def to_bytes(self):
        frames, bone_count = self.rotations.shape[:2]
        out = bytearray()

        def align(size, base=0):
            out.extend(PAD * (-(len(out) - base) % size))

        out += struct.pack("<2q12f", self.mrtr_index, self.atmd_index, *self.transform)
        out += struct.pack(
            "<QII", self.curve_header[0], len(self.curve), self.curve_header[1]
        )
        out += np.asarray(self.curve, "<f4").tobytes()
        scale_frames, scale_bones = self.scales.shape[:2]
        out += struct.pack("<QIII", 0x18, scale_frames, scale_bones, int(self.fps))
        out += PAD * 4
        out += np.asarray(self.scales, "<f4").tobytes()

        base = len(out)
        bones_offset = (0x18 + self.rig_bone_count * 2 + 3) // 4 * 4
        out += struct.pack(
            "<IIQQ", self.rig_bone_count, bone_count, 0x18, bones_offset
        )
        rig_to_anim = [0xFFFF] * self.rig_bone_count
        for i, bone in enumerate(self.bones):
            rig_to_anim[bone] = i
        out += np.array(rig_to_anim, "<u2").tobytes()
        align(4, base)
        out += np.array(self.bones, "<u2").tobytes()
        align(128, base)

        header_start = len(out)
        out += self._header
        anim = len(out)
        has_bind = self.bind is not None
        out += struct.pack("<fH10x", (frames - 1) / self.fps, bone_count)
        out += struct.pack("<IfIII", frames, self.fps, 0, 0, frames)
        out += struct.pack(
            "<HH3fB",
            int(self.static_rotations.sum()),
            int(self.static_positions.sum()),
            *self.position_scale,
            has_bind,
        )
        out += PAD * 3
        mask_size = (bone_count + 63) // 64 * 8
        out += _bools_to_mask(self.static_rotations, mask_size)
        out += _bools_to_mask(self.static_positions, mask_size)
        if has_bind:
            out += _bools_to_mask(self.uses_bind, (bone_count + 31) // 32 * 8)

        def encode_positions(values):
            return _encode_positions(values, self.position_scale).tobytes()

        static = self.static_rotations
        out += _encode_rotations(self.rotations[0, static]).tobytes()
        out += _encode_rotations(self.rotations[:, ~static]).tobytes()
        if has_bind:
            pairs = np.stack(self.bind[:2], axis=1)
            out += _encode_rotations(pairs).tobytes()
        static = self.static_positions
        out += encode_positions(self.positions[0, static])
        out += encode_positions(self.positions[:, ~static])
        if has_bind:
            out += encode_positions(self.bind[2]) + encode_positions(self.bind[3])
        if self.has_trajectory:
            align(16, base)
            struct.pack_into("<I", out, anim + 24, len(out) - anim - 24)
            out += np.asarray(self.trajectory, "<f4").tobytes()
        # The offset is relative to the start of the animation source header
        face_offset = 0
        if self.face is not None and len(self.face.names):
            face_offset = len(out) - header_start
            out += self.face.to_bytes(face_offset)
        struct.pack_into("<Q", out, header_start + 0x40, face_offset)
        return bytes(out)
