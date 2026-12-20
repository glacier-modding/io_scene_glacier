"""
Reader/writer for Hitman: Absolution MJBA files. These are a 32 bit memory image of
Morpheme's runtime animation structures, with pointers stored as offsets.

0x00    3x4 float matrix (sequence origin)
0x30    FoV:          uint32 pointer, int32 frames, int32 fps, float[frames]
        bone scales:  uint32 pointer, int32 frames, int32 channels, int32 fps,
                      float3[frames][channels]
        bone map:     uint32 rig bone count, uint32 animated bone count, uint32 offset x2,
                      uint16 rig->animation (0xFFFF = not animated), uint16 animation->rig,
                      padded to 128 bytes
        ZAnimSourceIOI, 128 byte aligned, all the following offsets are relative to it:
          +0x14 uint16 type (0 = QSA, 1 = MBA), uint16, uint16, int16 bind pose count
          +0x1C offset of the animation, of the face poses, of the bind pose and of the
                bind pose bit array
        The animation, either:
          MBA: uncompressed rotation and position keys for every bone
          QSA: compressed: unchanging channels, sampled channels (one quantised key per
               frame) and spline channels (quantised Bezier knots). Sampled and spline
               rotations are relative to the root of the animation, the others are local.

Positions are in centimeters, like HITMAN 3's.

This file doesn't depend on Blender.
"""

import struct

import numpy as np

from .format import MjbaError

PAD = b"\xcd"


class AbsolutionError(MjbaError):
    pass


# ------------------------------------------------------------------- math helpers


def qmul(a, b):
    """Hamilton product of xyzw quaternions, broadcasting"""
    ax, ay, az, aw = np.moveaxis(a, -1, 0)
    bx, by, bz, bw = np.moveaxis(b, -1, 0)
    return np.stack(
        [
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by + ay * bw + az * bx - ax * bz,
            aw * bz + az * bw + ax * by - ay * bx,
            aw * bw - ax * bx - ay * by - az * bz,
        ],
        -1,
    )


def qconj(q):
    return q * np.array([-1, -1, -1, 1.0])


def qexp(v):
    """Quaternion exponential of a half-angle rotation vector"""
    angle = np.linalg.norm(v, axis=-1, keepdims=True)
    safe = np.where(angle < 1e-12, 1.0, angle)
    xyz = np.where(angle < 1e-12, v, v * np.sin(angle) / safe)
    return np.concatenate([xyz, np.cos(angle)], -1)


def qlog(q):
    s = np.linalg.norm(q[..., :3], axis=-1, keepdims=True)
    safe = np.where(s < 1e-12, 1.0, s)
    return np.where(s < 1e-12, 0.0, q[..., :3] * np.arctan2(s, q[..., 3:]) / safe)


def from_tqa(v, w_negative=None):
    """Tan quarter angle rotation vector to a quaternion"""
    mag2 = (v * v).sum(-1, keepdims=True)
    q = np.concatenate([2 * v, 1 - mag2], -1) / (1 + mag2)
    if w_negative is not None:
        q = np.where(np.asarray(w_negative)[..., None], -q, q)
    return q


def to_tqa(q):
    q = np.where(q[..., 3:] < 0, -q, q)
    return q[..., :3] / (1 + q[..., 3:])


def _steps(precision):
    precision = np.asarray(precision, np.int64)
    return np.where(precision == 0, 2.0**31, (1 << precision) - 1.0)


# -------------------------------------------------------------------- the reader


class _View:
    def __init__(self, data):
        self.data = data

    def get(self, fmt, offset):
        if offset < 0 or offset + struct.calcsize("<" + fmt) > len(self.data):
            raise AbsolutionError("The MJBA file is truncated or has an unknown layout")
        return struct.unpack_from("<" + fmt, self.data, offset)

    def array(self, dtype, count, offset):
        dtype = np.dtype(dtype)
        if offset < 0 or offset + dtype.itemsize * count > len(self.data):
            raise AbsolutionError("The MJBA file is truncated or has an unknown layout")
        return np.frombuffer(self.data, dtype, count, offset)

    def bits(self, offset, bit_offsets, widths, rows, stride):
        """Read little endian bit fields, one row of fields every stride bytes"""
        raw = np.frombuffer(self.data, np.uint8)
        byte = offset + np.asarray(rows)[:, None] * stride + (bit_offsets >> 3)[None]
        if byte.size and (byte.min() < 0 or byte.max() + 3 > len(raw)):
            raise AbsolutionError("The MJBA file is truncated or has an unknown layout")
        word = (
            raw[byte].astype(np.uint32)
            | raw[byte + 1].astype(np.uint32) << 8
            | raw[byte + 2].astype(np.uint32) << 16
        )
        mask = (np.uint32(1) << widths.astype(np.uint32)) - np.uint32(1)
        return ((word >> (bit_offsets & 7).astype(np.uint32)) & mask).astype(float)


def _align(value, size, base=0):
    return base + (value - base + size - 1) // size * size


def is_absolution(data):
    """HITMAN 3 MJBAs start with two reference indices, Absolution ones with a matrix"""
    if len(data) < 0x4C:
        return False
    fov_frames, = struct.unpack_from("<i", data, 0x34)
    if not 0 <= fov_frames < 1 << 20:
        return False
    scales = 0x30 + _align(4 * fov_frames, 4) + 12
    if scales + 16 + 16 > len(data):
        return False
    frames, channels = struct.unpack_from("<ii", data, scales + 4)
    if not (0 <= frames < 1 << 20 and 0 <= channels < 1 << 12):
        return False
    bone_map = scales + _align(12 * frames * channels, 4) + 16
    if bone_map + 16 > len(data):
        return False
    rig, animated, rig_offset = struct.unpack_from("<III", data, bone_map)
    if not (rig_offset == 16 and 0 < animated <= rig < 1 << 12):
        return False
    size = (_align(2 * rig, 4) + _align(2 * animated, 4) + 143) // 128 * 128
    ioi = bone_map + size
    if ioi + 0x20 > len(data):
        return False
    kind, = struct.unpack_from("<H", data, ioi + 0x14)
    anim, = struct.unpack_from("<I", data, ioi + 0x1C)
    return kind in (0, 1) and anim == 0x80


class AbsolutionMjba:
    """
    Holds the same values as format.Mjba for the Blender side: rotations and positions
    for every frame and animated bone, local to the parent bone, in centimeters.
    """

    def __init__(self):
        self.origin = (1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0, 0, 0, 0)
        self.fov_fps = 0
        self.curve = np.zeros(0, "<f4")  # field of view in degrees, per frame
        self.scales = np.zeros((0, 0, 3), "<f4")
        self.scales_fps = 0
        self.rig_bone_count = 0
        self.bones = []  # rig index of every animated bone
        self.fps = 30.0
        self.rotations = None  # [frame, bone, xyzw]
        self.positions = None  # [frame, bone, xyz]
        self.trajectory = None  # [frame, rotation xyzw + position xyz + 0]
        self.uses_bind = None
        self.bind = None
        self.source_type = "MBA"
        self.bind_pose = None  # raw float16 [bone, 7] or None
        self.bind_pose_used = None  # one bool per animated bone or None
        self.face_poses = b""
        self.has_trajectory = True
        self._data = b""

    @property
    def frame_count(self):
        return len(self.rotations)

    @property
    def needs_rig(self):
        """Compressed animations can only be read once the rig is known"""
        return self.rotations is None

    @classmethod
    def load(cls, path, rig_rotations=None, rig_parents=None):
        with open(path, "rb") as f:
            return cls.from_bytes(f.read(), rig_rotations, rig_parents)

    @classmethod
    def from_bytes(cls, data, rig_rotations=None, rig_parents=None):
        mjba = cls()
        mjba._data = data
        mjba._wrap(rig_rotations, rig_parents)
        return mjba

    def use_rig(self, rig_rotations, rig_parents):
        """Decompress a QSA animation with the rest pose and parents of the rig"""
        if self.needs_rig:
            self._wrap(rig_rotations, rig_parents)

    def _wrap(self, *args):
        try:
            self._read(self._data, *args)
        except (struct.error, ValueError, IndexError, OverflowError) as error:
            raise AbsolutionError("Not a supported Absolution MJBA file (%s)" % error)

    def _read(self, data, rig_rotations, rig_parents):
        view = _View(data)
        self.origin = view.get("12f", 0)

        _, fov_frames, self.fov_fps = view.get("Iii", 0x30)
        self.curve = view.array("<f4", fov_frames, 0x3C).copy()
        pos = 0x30 + _align(4 * fov_frames, 4) + 12

        _, frames, channels, self.scales_fps = view.get("Iiii", pos)
        self.scales = view.array("<f4", frames * channels * 3, pos + 16)
        self.scales = self.scales.reshape(frames, channels, 3).copy()
        pos += _align(12 * frames * channels, 4) + 16

        bone_map = pos
        self.rig_bone_count, bone_count, rig_offset, anim_offset = view.get("4I", pos)
        rig_to_anim = view.array("<u2", self.rig_bone_count, pos + rig_offset)
        self.bones = view.array("<u2", bone_count, pos + anim_offset).tolist()
        size = (
            _align(2 * self.rig_bone_count, 4) + _align(2 * bone_count, 4) + 143
        ) // 128 * 128
        ioi = bone_map + size
        for i, bone in enumerate(self.bones):
            if bone >= self.rig_bone_count or rig_to_anim[bone] != i:
                raise AbsolutionError("Unknown MJBA layout (bone map)")

        kind, _, _, bind_count = view.get("HHHh", ioi + 0x14)
        base, face, bind, bind_used = view.get("4I", ioi + 0x1C)
        if kind not in (0, 1):
            raise AbsolutionError("Unknown animation type %d" % kind)
        self.source_type = ("QSA", "MBA")[kind]
        anim = ioi + base

        if bind:
            self.bind_pose = view.array("<u2", bind_count * 7, ioi + bind)
            self.bind_pose = self.bind_pose.reshape(bind_count, 7).copy()
        if bind_used:
            bits, uints = view.get("II", ioi + bind_used)
            words = view.array("<u4", uints, ioi + bind_used + 8)
            # BitArray: the highest bit of each word comes first
            self.bind_pose_used = np.array(
                [bool(words[i >> 5] & (0x80000000 >> (i & 31))) for i in range(bits)]
            )
        if face:
            end = min(
                [x for x in (bind, bind_used) if x > face] or [len(data) - ioi]
            )
            self.face_poses = data[ioi + face : ioi + end]

        if self.source_type == "MBA":
            self._read_mba(view, anim, ioi, bone_count)
        elif rig_rotations is not None and rig_parents is not None:
            self._read_qsa(
                view, anim, bone_count, rig_to_anim, rig_rotations, rig_parents
            )
        self.uses_bind = np.zeros(bone_count, bool)
        return self

    # ---------------------------------------------------------------------- MBA

    def _read_mba(self, view, anim, ioi, bone_count):
        duration, self.fps, _, sections, _, _, channel_sets, trajectory, _ = view.get(
            "ffIIIIIII", anim + 20
        )
        if channel_sets != bone_count:
            raise AbsolutionError("Unknown MJBA layout (channel count)")
        info = _align(anim + 56, 16, ioi)
        starts = [view.get("II", info + 8 * i)[0] for i in range(sections)]
        pointers = _align(info + 8 * sections, 16, ioi)
        section = _align(pointers + 4 * sections, 128, ioi)
        rotations, positions = [], []
        for i in range(sections):
            count, _ = view.get("II", section)
            if count != bone_count:
                raise AbsolutionError("Unknown MJBA layout (section)")
            channel = _align(section + 8, 16, ioi)
            pos = channel + 16 * count
            rot, loc = [], []
            for j in range(count):
                keys, _, pos_keys, _ = view.get("4I", channel + 16 * j)
                pos = _align(pos, 16, ioi)
                rot.append(view.array("<f4", keys * 4, pos).reshape(keys, 4))
                pos = _align(pos + 16 * keys, 16, ioi)
                loc.append(view.array("<f4", pos_keys * 4, pos).reshape(pos_keys, 4))
                pos = _align(pos + 16 * pos_keys, 16, ioi)
            # Every section after the first one repeats the last frame of the one before
            skip = 1 if i else 0
            rotations.append(np.stack(rot, 1)[skip:])
            positions.append(np.stack(loc, 1)[skip:, :, :3])
            section = _align(pos, 128, ioi)
        self.rotations = np.concatenate(rotations).astype(float)
        self.positions = np.concatenate(positions).astype(float)
        self._mba_sections = starts

        frames = len(self.rotations)
        self.trajectory = np.zeros((frames, 8))
        self.trajectory[:, 3] = 1
        self.has_trajectory = bool(trajectory)
        if trajectory:
            traj = _align(section, 16, ioi)
            freq, = view.get("f", traj + 8)
            keys, _, pos_keys, _ = view.get("4I", traj + 12)
            pos = _align(traj + 32, 16, ioi)
            rot = view.array("<f4", keys * 4, pos).reshape(keys, 4)
            pos = _align(pos + 16 * keys, 16, ioi)
            loc = view.array("<f4", pos_keys * 4, pos).reshape(pos_keys, 4)
            if keys == frames and pos_keys == frames:
                self.trajectory[:, :4] = rot
                self.trajectory[:, 4:7] = loc[:, :3]

    # ---------------------------------------------------------------------- QSA

    def _read_qsa(self, view, anim, bone_count, rig_to_anim, rig_rotations, rig_parents):
        (duration, self.fps, channel_sets, _, sections, info_offset, sets_offset,
         refs_offset, trajectory, _) = view.get("ffIIIIIIII", anim + 20)
        if channel_sets != bone_count:
            raise AbsolutionError("Unknown MJBA layout (channel count)")
        rig_count = self.rig_bone_count
        if len(rig_rotations) != rig_count:
            raise AbsolutionError(
                "The rig has %d bones, the animation is for %d"
                % (len(rig_rotations), rig_count)
            )

        sets = anim + sets_offset
        root_quat = np.array(view.get("4f", sets), float)
        counts = view.get("8B", sets + 16)
        root_id = counts[0]
        unch_pos, unch_quat, samp_pos, samp_quat, spl_pos, spl_quat = counts[2:]
        unch_pos_q = np.array(view.get("6f", sets + 48)).reshape(2, 3)
        unch_quat_q = np.array(view.get("6f", sets + 72)).reshape(2, 3)
        maps = _align(sets + 112, 4)
        names = ("unch_pos", "unch_quat", "samp_pos", "samp_quat", "spl_pos", "spl_quat")
        sizes = counts[2:]
        to_rig = {}
        for name, size in zip(names, sizes):
            to_rig[name] = view.array(np.uint8, size, maps).astype(int)
            maps += size
        unchanging = _align(maps, 4)
        unch_pos_data = view.array("<u2", unch_pos * 3, unchanging).reshape(-1, 3)
        if unch_pos:
            unchanging = _align(unchanging + 6 * unch_pos, 4)
        unch_quat_data = view.array("<u2", unch_quat * 3, unchanging).reshape(-1, 3)

        for name in names:
            if (to_rig[name] >= rig_count).any() or (rig_to_anim[to_rig[name]] == 0xFFFF).any():
                raise AbsolutionError("Unknown MJBA layout (channel map)")

        total = []
        for i in range(sections):
            start, _ = view.get("II", anim + info_offset + 8 * i)
            ref, = view.get("I", anim + refs_offset + 4 * i)
            total.append(
                self._read_qsa_section(view, anim + ref, counts, to_rig, rig_count)
            )

        frames = sum(len(p[1]) for p, _ in total) - (sections - 1)
        pos_out = np.zeros((frames, rig_count, 3))
        quat_out = np.zeros((frames, rig_count, 4))
        world = np.zeros((frames, rig_count), bool)
        quat_out[:] = np.asarray(rig_rotations, float)

        # Unchanging channels
        if unch_pos:
            lo, hi = unch_pos_q
            pos_out[:, to_rig["unch_pos"]] = unch_pos_data * (hi - lo) / 65535 + lo
        if unch_quat:
            lo, hi = unch_quat_q
            quat_out[:, to_rig["unch_quat"]] = from_tqa(unch_quat_data * (hi - lo) / 65535 + lo)

        frame = 0
        for i, ((pos_rows, pos_values), (quat_rows, quat_values)) in enumerate(total):
            # Every section after the first one repeats the last frame of the one before
            skip = 1 if i else 0
            n = len(pos_values) - skip
            pos_out[frame : frame + n][:, pos_rows] = pos_values[skip:]
            quat_out[frame : frame + n][:, quat_rows] = quat_values[skip:]
            world[frame : frame + n][:, quat_rows] = True
            frame += n

        # Sampled and spline rotations are in the space of the animation's root bone
        parents = np.asarray(rig_parents)
        root_saved = quat_out[:, root_id].copy()
        quat_out[:, root_id] = root_quat
        world[:, root_id] = True
        world[:, 0] = True
        for bone in range(rig_count - 1, root_id, -1):
            if rig_to_anim[bone] == 0xFFFF or not world[0, bone]:
                continue
            parent = parents[bone]
            parent_world = quat_out[:, parent]
            while not world[0, parent]:
                parent = parents[parent]
                parent_world = qmul(quat_out[:, parent], parent_world)
            quat_out[:, bone] = qmul(qconj(parent_world), quat_out[:, bone])
        quat_out[:, root_id] = root_saved

        self.rotations = quat_out[:, self.bones]
        self.positions = pos_out[:, self.bones]
        self.trajectory = np.zeros((frames, 8))
        self.trajectory[:, 3] = 1
        self.has_trajectory = bool(trajectory)
        if trajectory:
            self._read_qsa_trajectory(view, anim + trajectory, frames)

    def _read_qsa_section(self, view, section, counts, to_rig, rig_count):
        (_, start, frames, samp_pos, samp_quat, knots, spl_pos, spl_quat,
         samp_pos_stride, samp_quat_stride, spl_pos_stride, wneg_stride,
         spl_quat_keys_stride, spl_quat_tan_stride, samp_pos_sets, samp_quat_sets,
         spl_pos_sets, spl_quat_key_sets, spl_quat_tan_sets) = view.get("19H", section)
        pos_means = np.array(view.get("6f", section + 40)).reshape(2, 3)
        tan_means = np.array(view.get("6f", section + 64)).reshape(2, 3)
        pos = _align(section + 176, 4)

        def quantisation(sets, channels):
            nonlocal pos
            info = np.array(view.array("<f4", sets * 6, pos)).reshape(sets, 2, 3)
            pos = _align(pos + 24 * sets, 4)
            data = view.array(np.uint8, channels * 6, pos).reshape(channels, 6)
            pos = _align(pos + 6 * channels, 4)
            sums = view.array("<u2", channels * 3, pos).astype(np.int64)
            pos = _align(pos + 6 * channels, 4)
            ends = sums
            starts = np.concatenate([[0], sums[:-1]])
            widths = ends - starts
            axis = np.tile(np.arange(3), channels)
            qset = data[:, 3:].reshape(-1)
            lo = info[qset, 0, axis]
            hi = info[qset, 1, axis]
            scale = (hi - lo) / _steps(widths)
            means = data[:, :3].astype(float)
            return dict(starts=starts, widths=widths, scale=scale, offset=lo, means=means)

        frame_rows = np.arange(frames)
        pos_list, pos_vals, quat_list, quat_vals = [], [], [], []

        mean_lo, mean_hi = pos_means
        if samp_pos:
            q = quantisation(samp_pos_sets, samp_pos)
            values = view.bits(pos, q["starts"], q["widths"], frame_rows, samp_pos_stride)
            values = values * q["scale"] + q["offset"]
            mean = q["means"] * (mean_hi - mean_lo) / 255 + mean_lo
            pos_list.append(to_rig["samp_pos"])
            pos_vals.append(values.reshape(frames, samp_pos, 3) + mean)
            pos = _align(pos + frames * samp_pos_stride, 4)
        if samp_quat:
            q = quantisation(samp_quat_sets, samp_quat)
            values = view.bits(pos, q["starts"], q["widths"], frame_rows, samp_quat_stride)
            values = (values * q["scale"] + q["offset"]).reshape(frames, samp_quat, 3)
            mean = from_tqa(q["means"] * 2 / 255 - 1)
            quat_list.append(to_rig["samp_quat"])
            quat_vals.append(qmul(mean, from_tqa(values)))
            pos = _align(pos + frames * samp_quat_stride, 4)

        if knots:
            knot_frames = view.array("<u2", knots, pos).astype(int)
            pos = _align(pos + 2 * knots, 4)
            f = np.arange(start, start + frames)
            interval = np.clip(np.searchsorted(knot_frames, f, "right") - 1, 0, knots - 2)
            u = (f - knot_frames[interval]) / (
                knot_frames[interval + 1] - knot_frames[interval]
            )
            omu = 1 - u
            pos_basis = np.stack([omu**3, 3 * u * omu**2, 3 * u**2 * omu, u**3], -1)
            quat_basis = np.stack(
                [np.ones_like(u), 1 - omu**3, 3 * u**2 - 2 * u**3, u**3], -1
            )

        if spl_pos:
            q = quantisation(spl_pos_sets, spl_pos)
            stride = spl_pos_stride

            def rows(first):
                values = view.bits(pos, q["starts"], q["widths"], first, stride)
                return (values * q["scale"] + q["offset"]).reshape(-1, spl_pos, 3)

            a = rows(interval)
            b = rows(interval + 1)
            c = rows(knots + interval)
            d = rows(2 * knots - 1 + interval)
            mean = q["means"] * (mean_hi - mean_lo) / 255 + mean_lo
            value = (
                a * pos_basis[:, :1, None]
                + c * pos_basis[:, 1:2, None]
                + d * pos_basis[:, 2:3, None]
                + b * pos_basis[:, 3:, None]
            )
            pos_list.append(to_rig["spl_pos"])
            pos_vals.append(value + mean)
            pos = _align(pos + stride * (3 * knots - 2), 4)

        if spl_quat:
            q = quantisation(spl_quat_key_sets, spl_quat)
            wnegs = view.array(np.uint8, knots * wneg_stride, pos).reshape(knots, wneg_stride)
            wnegs = np.unpackbits(wnegs, axis=1, bitorder="little")[:, :spl_quat].astype(bool)
            pos = _align(pos + knots * wneg_stride, 4)
            keys = view.bits(pos, q["starts"], q["widths"], np.arange(knots), spl_quat_keys_stride)
            keys = (keys * q["scale"] + q["offset"]).reshape(knots, spl_quat, 3)
            key_mean = from_tqa(q["means"] * 2 / 255 - 1)
            pos = _align(pos + knots * spl_quat_keys_stride, 4)
            t = quantisation(spl_quat_tan_sets, spl_quat)
            tan_lo, tan_hi = tan_means
            tan_mean = t["means"] * (tan_hi - tan_lo) / 255 + tan_lo
            tangents = view.bits(
                pos, t["starts"], t["widths"], np.arange(2 * (knots - 1)), spl_quat_tan_stride
            )
            tangents = (tangents * t["scale"] + t["offset"]).reshape(-1, spl_quat, 3)
            tangents = tangents + tan_mean
            pos = _align(pos + 2 * (knots - 1) * spl_quat_tan_stride, 4)

            q0 = from_tqa(keys[interval], wnegs[interval])
            q3 = from_tqa(keys[interval + 1], wnegs[interval + 1])
            w1 = tangents[interval]
            w3 = tangents[knots - 1 + interval]
            q1 = qmul(q0, qexp(w1))
            q2 = qmul(q3, qconj(qexp(w3)))
            w2 = qlog(qmul(qconj(q1), q2))
            value = qmul(
                q0,
                qmul(
                    qexp(w1 * quat_basis[:, 1:2, None]),
                    qmul(qexp(w2 * quat_basis[:, 2:3, None]), qexp(w3 * quat_basis[:, 3:, None])),
                ),
            )
            quat_list.append(to_rig["spl_quat"])
            quat_vals.append(qmul(key_mean, value))

        def join(rows, values, width):
            if not rows:
                return np.zeros(0, int), np.zeros((frames, 0, width))
            return np.concatenate(rows), np.concatenate(values, 1)

        return join(pos_list, pos_vals, 3), join(quat_list, quat_vals, 4)

    def _read_qsa_trajectory(self, view, traj, frames):
        freq, count, flags = view.get("fHH", traj + 8)
        pos_info = np.array(view.get("6f", traj + 16)).reshape(2, 3)
        pos_prec = np.array(view.get("3B", traj + 40), np.int64)
        quat_info = np.array(view.get("6f", traj + 44)).reshape(2, 3)
        quat_ptr, = view.get("I", traj + 76)
        count = min(count, frames)
        if flags & 0xFF:
            starts = np.concatenate([[0], np.cumsum(pos_prec)[:2]])
            stride_bits = int(pos_prec.sum())
            rows = np.arange(count)
            values = np.zeros((count, 3))
            raw = np.frombuffer(view.data, np.uint8)
            for axis in range(3):
                bit = rows * stride_bits + starts[axis]
                byte = traj + 80 + (bit >> 3)
                word = (
                    raw[byte].astype(np.uint32)
                    | raw[byte + 1].astype(np.uint32) << 8
                    | raw[byte + 2].astype(np.uint32) << 16
                    | raw[byte + 3].astype(np.uint32) << 24
                )
                mask = (1 << int(pos_prec[axis])) - 1
                values[:, axis] = (word >> (bit & 7).astype(np.uint32)) & mask
            self.trajectory[:count, 4:7] = values * pos_info[0] + pos_info[1]
        else:
            self.trajectory[:, 4:7] = pos_info[0]
        if flags >> 8:
            keys = view.array("<u2", count * 3, traj + quat_ptr).reshape(count, 3)
            self.trajectory[:count, :4] = from_tqa(keys * quat_info[0] + quat_info[1])
        else:
            self.trajectory[:, :4] = np.array(view.get("4f", traj + 44))

    # -------------------------------------------------------------- writing

    def set_fps(self, fps):
        self.fps = float(fps)
        if len(self.curve):
            self.fov_fps = int(round(self.fps))
        if len(self.scales):
            self.scales_fps = int(round(self.fps))

    def update_static(self):
        pass

    def save(self, path):
        data = self.to_bytes()
        with open(path, "wb") as f:
            f.write(data)

    def to_bytes(self):
        """Always writes the uncompressed (MBA) layout"""
        frames, bone_count = self.rotations.shape[:2]
        out = bytearray()

        def align(size, base=0):
            out.extend(PAD * (-(len(out) - base) % size))

        out += struct.pack("<12f", *self.origin)
        out += struct.pack("<Iii", 12, len(self.curve), self.fov_fps)
        out += np.asarray(self.curve, "<f4").tobytes()
        scale_frames, channels = self.scales.shape[:2]
        out += struct.pack("<Iiii", 16, scale_frames, channels, self.scales_fps)
        out += np.asarray(self.scales, "<f4").tobytes()

        bone_map = len(out)
        rig_size = _align(2 * self.rig_bone_count, 4)
        out += struct.pack("<4I", self.rig_bone_count, bone_count, 16, 16 + rig_size)
        rig_to_anim = [0xFFFF] * self.rig_bone_count
        for i, bone in enumerate(self.bones):
            rig_to_anim[bone] = i
        out += np.array(rig_to_anim, "<u2").tobytes()
        align(4, bone_map)
        out += np.array(self.bones, "<u2").tobytes()
        size = (rig_size + _align(2 * bone_count, 4) + 143) // 128 * 128
        out += PAD * (bone_map + size - len(out))

        # Everything below is aligned relative to the start of ZAnimSourceIOI, the game
        # copies it to 128 byte aligned memory
        ioi = len(out)
        out += PAD * 0x80
        anim = len(out)
        out += bytes(20 + 36)  # filled in below
        align(16, ioi)
        info = len(out)
        out += bytes(8)
        align(16, ioi)
        pointers = len(out)
        out += bytes(4)
        align(128, ioi)

        section = len(out)
        out += bytes(8)
        align(16, ioi)
        headers = len(out)
        struct.pack_into("<II", out, section, bone_count, headers - ioi)
        out += bytes(16 * bone_count)
        rotations = np.asarray(self.rotations, "<f4")
        positions = np.asarray(self.positions, "<f4")
        for j in range(bone_count):
            align(16, ioi)
            rot = len(out)
            out += rotations[:, j].tobytes()
            align(16, ioi)
            pos = len(out)
            for frame in range(frames):
                out += positions[frame, j].tobytes() + PAD * 4
            struct.pack_into(
                "<4I", out, headers + 16 * j, frames, rot - ioi, frames, pos - ioi
            )
        align(128, ioi)
        section_size = len(out) - section

        trajectory = 0
        if self.has_trajectory:
            align(16, ioi)
            trajectory = len(out)
            out += bytes(4) + PAD * 4 + struct.pack("<f", self.fps)
            out += bytes(16) + PAD * 4
            align(16, ioi)
            rot = len(out)
            out += np.asarray(self.trajectory[:, :4], "<f4").tobytes()
            align(16, ioi)
            pos = len(out)
            for frame in range(frames):
                out += np.asarray(self.trajectory[frame, 4:7], "<f4").tobytes() + PAD * 4
            struct.pack_into(
                "<4I", out, trajectory + 12, frames, rot - ioi, frames, pos - ioi
            )

        face = 0
        if self.face_poses:
            align(16, ioi)
            face = len(out) - ioi
            out += self.face_poses
        bind = used = bind_count = 0
        if self.bind_pose is not None:
            align(128, ioi)
            bind = len(out) - ioi
            bind_count = len(self.bind_pose)
            out += np.asarray(self.bind_pose, "<u2").tobytes()
        if self.bind_pose_used is not None:
            align(4, ioi)
            used = len(out) - ioi
            bits = len(self.bind_pose_used)
            words = [0] * ((bits + 31) // 32)
            for i, flag in enumerate(self.bind_pose_used):
                if flag:
                    words[i >> 5] |= 0x80000000 >> (i & 31)
            out += struct.pack("<II%dI" % len(words), bits, len(words), *words)

        # ZAnimSourceIOI
        out[ioi : ioi + 4] = bytes(4)
        struct.pack_into(
            "<HHHh4I", out, ioi + 0x14, 1, 0, section - ioi, bind_count,
            anim - ioi, face, bind, used,
        )

        # AnimSourceMBA. The game finds its pointers again when it loads it (the game's
        # files have absolute addresses there), only whether the trajectory is there
        # matters. These are offsets from ZAnimSourceIOI.
        struct.pack_into(
            "<ffIIIIIII",
            out,
            anim + 20,
            (frames - 1) / self.fps,
            self.fps,
            section - anim,
            1,
            pointers - ioi,
            info - ioi,
            bone_count,
            trajectory - ioi if trajectory else 0,
            0,
        )
        struct.pack_into("<II", out, info, 0, section_size)
        struct.pack_into("<I", out, pointers, section - ioi)
        return bytes(out)
