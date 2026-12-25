"""
Converts between the poses in a MJBA and the poses of a Blender armature.

Both the rig (MRTR) and the mesh skeleton (BORG) use the same bone axes, but they can
have different proportions, units and a different rest pose. Blender armatures can also
have their bones turned in steps of 90 degrees to make them look nicer.

This file doesn't depend on Blender. Quaternions are xyzw, like in the game files.
"""

import itertools
import re

import numpy as np

from .format import MjbaError

# Mesh skeletons have helper bones that animations don't move, the game poses them from
# the limbs. Twist bones follow the limb they lie along, align bones sit halfway across
# a joint. Without this the skin around shoulders, elbows and hips folds.
TWIST_BONE = re.compile(r"([lr])_?(uparm|fore|thigh)twist\d*")
TWIST_LIMB = {"uparm": "%s_upperarm", "fore": "%s_forearm", "thigh": "%s_thigh"}
ALIGN_BONE = re.compile(r"xtra_align_([lr])_(elbow|knee|ass)")
ALIGN_JOINT = {
    "elbow": ("%s_upperarm", "%s_forearm"),
    "knee": ("%s_thigh", "%s_calf"),
    "ass": ("pelvis", "%s_thigh"),
}


def helper_drivers(name):
    """Names of the bones that pose a helper bone, or None"""
    match = TWIST_BONE.fullmatch(name.lower())
    if match:
        return [TWIST_LIMB[match[2]] % match[1]]
    match = ALIGN_BONE.fullmatch(name.lower())
    if match:
        return [n.replace("%s", match[1]) for n in ALIGN_JOINT[match[2]]]
    return None


def quat_multiply(a, b):
    ax, ay, az, aw = np.moveaxis(np.asarray(a, float), -1, 0)
    bx, by, bz, bw = np.moveaxis(np.asarray(b, float), -1, 0)
    return np.stack(
        [
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz,
        ],
        -1,
    )


def quat_conjugate(q):
    return np.asarray(q, float) * (-1, -1, -1, 1)


def quat_rotate(q, v):
    q, v = np.asarray(q, float), np.asarray(v, float)
    t = 2 * np.cross(q[..., :3], v)
    return v + q[..., 3:] * t + np.cross(q[..., :3], t)


def quat_to_matrix(q):
    q = np.asarray(q, float)
    q = q / np.linalg.norm(q, axis=-1, keepdims=True)
    columns = [quat_rotate(q, np.broadcast_to(a, q.shape[:-1] + (3,))) for a in np.eye(3)]
    return np.stack(columns, -1)


def matrix_to_quat(m):
    m = np.asarray(m, float)
    d = np.stack([m[..., 0, 0], m[..., 1, 1], m[..., 2, 2]], -1)
    trace = d.sum(-1)
    # Pick the largest component, the other three are derived from it
    best = np.argmax(np.concatenate([d, trace[..., None]], -1), -1)
    out = np.empty(m.shape[:-2] + (4,))
    for i in range(3):
        j, k = (i + 1) % 3, (i + 2) % 3
        c = best == i
        out[c, i] = 1 + d[c, i] - d[c, j] - d[c, k]
        out[c, j] = m[c, j, i] + m[c, i, j]
        out[c, k] = m[c, k, i] + m[c, i, k]
        out[c, 3] = m[c, k, j] - m[c, j, k]
    c = best == 3
    out[c, 0] = m[c, 2, 1] - m[c, 1, 2]
    out[c, 1] = m[c, 0, 2] - m[c, 2, 0]
    out[c, 2] = m[c, 1, 0] - m[c, 0, 1]
    out[c, 3] = 1 + trace[c]
    return out / np.linalg.norm(out, axis=-1, keepdims=True)


def continuous(q, reference=None):
    """q and -q are the same rotation, pick the signs that don't flip between frames."""
    q = np.array(q, float)
    if reference is not None:
        q[0] *= np.where((q[0] * reference).sum(-1, keepdims=True) < 0, -1, 1)
    signs = np.where((q[1:] * q[:-1]).sum(-1, keepdims=True) < 0, -1.0, 1.0)
    q[1:] *= np.cumprod(signs, axis=0)
    return q


def rigid(rotation, translation):
    translation = np.asarray(translation, float)
    out = np.zeros(translation.shape[:-1] + (4, 4))
    out[..., :3, :3] = rotation
    out[..., :3, 3] = translation
    out[..., 3, 3] = 1
    return out


def rigid_inverse(m):
    r = np.swapaxes(m[..., :3, :3], -1, -2)
    return rigid(r, -(r @ m[..., :3, 3:])[..., 0])


def axis_rotations():
    """The 24 rotations that only swap and flip axes, starting with no rotation."""
    out = []
    for order in itertools.permutations(range(3)):
        for signs in itertools.product((1, -1), repeat=3):
            m = np.zeros((3, 3))
            m[range(3), order] = signs
            if np.linalg.det(m) > 0:
                out.append(m)
    return out


AXIS_ROTATIONS = axis_rotations()


class Rig:
    """The skeleton from a MRTR"""

    def __init__(self, names, parents, rotations, positions):
        self.names = [
            n.decode("utf-8", "replace") if isinstance(n, bytes) else n for n in names
        ]
        self.parents = list(parents)
        self.rest = rigid(quat_to_matrix(rotations), positions)
        self.order = []
        pending = list(range(len(self.parents)))
        while pending:
            ready = [i for i in pending if self.parents[i] not in pending]
            if not ready:
                raise MjbaError("The MRTR has a bone loop")
            self.order += ready
            pending = [i for i in pending if i not in ready]
        self.rest_global = self.to_global(self.rest[None])[0]

    def to_global(self, local):
        out = np.array(local, float)
        for i in self.order:
            if self.parents[i] >= 0:
                out[:, i] = out[:, self.parents[i]] @ out[:, i]
        return out


def decode_local(mjba):
    """Local transform matrices of all animated bones: [frame, bone, 4, 4]"""
    rotation, position = mjba.rotations, mjba.positions
    if mjba.bind is not None:
        post_rot, pre_rot, pre_pos, post_pos = mjba.bind
        bound_rot = quat_multiply(quat_multiply(pre_rot[None], rotation), post_rot[None])
        moved = position + quat_rotate(rotation, np.broadcast_to(post_pos, position.shape))
        bound_pos = pre_pos + quat_rotate(
            np.broadcast_to(pre_rot, rotation.shape), moved
        )
        use = mjba.uses_bind[None, :, None]
        rotation = np.where(use, bound_rot, rotation)
        position = np.where(use, bound_pos, position)
    return rigid(quat_to_matrix(rotation), position)


def encode_local(mjba, local):
    """Inverse of decode_local, returns the rotations and positions to store"""
    rotation, position = matrix_to_quat(local[..., :3, :3]), local[..., :3, 3]
    if mjba.bind is not None:
        post_rot, pre_rot, pre_pos, post_pos = mjba.bind
        pre_inv = quat_conjugate(np.broadcast_to(pre_rot, rotation.shape))
        free_rot = quat_multiply(
            quat_multiply(pre_inv, rotation), quat_conjugate(post_rot)[None]
        )
        free_pos = quat_rotate(pre_inv, position - pre_pos) - quat_rotate(
            free_rot, np.broadcast_to(post_pos, position.shape)
        )
        use = mjba.uses_bind[None, :, None]
        rotation = np.where(use, free_rot, rotation)
        position = np.where(use, free_pos, position)
    return rotation, position


class ArmatureMap:
    """
    Matches the animated bones with the bones of an armature.

    names, parents (index or -1) and rest (armature space 4x4 matrices) describe the
    armature, with every parent listed before its children.
    """

    def __init__(self, rig, mjba, names, parents, rest, keep_lengths=True):
        if len(rig.names) != mjba.rig_bone_count:
            raise MjbaError(
                "The MJBA was made for a rig with %d bones, but the MRTR has %d"
                % (mjba.rig_bone_count, len(rig.names))
            )
        self.rig, self.mjba = rig, mjba
        self.parents, self.rest = list(parents), np.asarray(rest, float)
        self.keep_lengths = keep_lengths
        self.anim_index = {bone: i for i, bone in enumerate(mjba.bones)}

        by_name = {name.lower(): i for i, name in enumerate(names)}
        self.bone_to_rig = {}
        for i in mjba.bones:
            bone = by_name.get(rig.names[i].lower())
            if bone is not None:
                self.bone_to_rig[bone] = i
        self.rig_to_bone = {i: bone for bone, i in self.bone_to_rig.items()}

        self.helpers = {}
        for bone, name in enumerate(names):
            drivers = helper_drivers(name)
            if bone in self.bone_to_rig or not drivers:
                continue
            drivers = [by_name.get(n) for n in drivers]
            if all(d in self.bone_to_rig for d in drivers):
                self.helpers[bone] = drivers

        # A bone follows its parent when the armature and the rig agree on that parent,
        # the others are placed directly. They can disagree: mesh skeletons have no Bip01,
        # so their pelvis hangs from a bone (like Ground) that isn't its parent in the rig.
        self.follows = []
        for bone, parent in enumerate(self.parents):
            i = self.bone_to_rig.get(bone)
            self.follows.append(
                i is not None
                and parent in self.bone_to_rig
                and self.bone_to_rig[parent] == rig.parents[i]
            )

        self._fit_space()
        self.axes = {}
        self.poor_matches = []
        for bone, i in self.bone_to_rig.items():
            turn = (self.space @ rig.rest_global[i, :3, :3]).T @ self.rest[bone, :3, :3]
            snapped = max(AXIS_ROTATIONS, key=lambda m: (m * turn).sum())
            angle = np.degrees(np.arccos(np.clip(((snapped * turn).sum() - 1) / 2, -1, 1)))
            if angle > 40:
                self.poor_matches.append(names[bone])
            self.axes[bone] = snapped

    def _fit_space(self):
        """Find the units and up axis of the armature"""
        self.space, self.scale = np.eye(3), 0.01  # centimeters to meters
        if len(self.bone_to_rig) < 3:
            return
        bones = list(self.bone_to_rig)
        a = self.rig.rest_global[[self.bone_to_rig[b] for b in bones], :3, 3]
        b = self.rest[bones, :3, 3]
        size_a = np.linalg.norm(a - a.mean(0))
        size_b = np.linalg.norm(b - b.mean(0))
        if size_a < 1e-6 or size_b < 1e-6:
            return
        self.scale = 10.0 ** np.rint(np.log10(size_b / size_a))
        a, b = a - a.mean(0), b - b.mean(0)
        errors = [np.linalg.norm(a @ m.T * self.scale - b) for m in AXIS_ROTATIONS]
        self.space = AXIS_ROTATIONS[int(np.argmin(errors))]

    def _rest_offset(self, rig_bone):
        """The position of a bone, relative to its parent, when it isn't moved"""
        i = self.anim_index[rig_bone]
        if self.mjba.bind is not None and self.mjba.uses_bind[i]:
            return self.mjba.bind[2][i]
        return self.rig.rest[rig_bone, :3, 3]

    def _relative_rest(self, bone):
        return rigid_inverse(self.rest[self.parents[bone]]) @ self.rest[bone]

    def _full_local(self, local):
        full = np.repeat(self.rig.rest[None], len(local), axis=0)
        full[:, self.mjba.bones] = local
        return full

    def to_armature(self, local):
        """
        Rig local transforms to Blender's pose bone transforms (matrix_basis).
        Returns {armature bone: [frame, 4, 4]}
        """
        full = self._full_local(local)
        rig_pose = self.rig.to_global(full)
        pose, basis = [], {}
        for bone, parent in enumerate(self.parents):
            unposed = np.repeat(self.rest[bone][None], len(local), axis=0)
            if parent >= 0:
                unposed = pose[parent] @ self._relative_rest(bone)
            i = self.bone_to_rig.get(bone)
            if i is None:
                pose.append(unposed)
                continue
            if self.keep_lengths and self.follows[bone]:
                offset = (full[:, i, :3, 3] - self._rest_offset(i))[..., None]
                parent_rot = rig_pose[:, self.rig.parents[i], :3, :3]
                head = unposed[:, :3, 3] + self.scale * (
                    self.space @ parent_rot @ offset
                )[..., 0]
            else:
                head = self.scale * rig_pose[:, i, :3, 3] @ self.space.T
            rotation = self.space @ rig_pose[:, i, :3, :3] @ self.axes[bone]
            pose.append(rigid(rotation, head))
            basis[bone] = rigid_inverse(unposed) @ pose[bone]

        # Parents come first, so a chain of helpers is posed from the top
        for bone in sorted(self.helpers):
            parent = self.parents[bone]
            unposed = np.repeat(self.rest[bone][None], len(local), axis=0)
            if parent >= 0:
                unposed = pose[parent] @ self._relative_rest(bone)
            follow = [
                pose[d] @ rigid_inverse(self.rest[d]) @ self.rest[bone]
                for d in self.helpers[bone]
            ]
            u, _, vt = np.linalg.svd(sum(f[:, :3, :3] for f in follow))
            head = sum(f[:, :3, 3] for f in follow) / len(follow)
            pose[bone] = rigid(u @ vt, head)
            basis[bone] = rigid_inverse(unposed) @ pose[bone]
        return basis

    def from_armature(self, pose):
        """
        Armature space bone matrices [frame, armature bone, 4, 4] to rig local
        transforms. Animated bones that the armature doesn't have keep their animation
        from the original MJBA.
        """
        original = self._full_local(decode_local(self.mjba))
        original = original[
            np.rint(np.linspace(0, len(original) - 1, len(pose))).astype(int)
        ]
        # Remove any scale
        u, _, vt = np.linalg.svd(pose[..., :3, :3])
        pose = rigid(u @ vt, pose[..., :3, 3])

        out = [None] * len(self.rig.parents)

        def rotation(bone):
            return self.space.T @ pose[:, bone, :3, :3] @ self.axes[bone].T

        def placed(bone):
            head = pose[:, bone, :3, 3] @ self.space / self.scale
            return rigid(rotation(bone), head)

        # The motion of the body is stored in a bone (Bip01) that mesh skeletons don't
        # have. It can be restored from the pelvis, which is fixed to it.
        for i in reversed(self.rig.order):
            parent = self.rig.parents[i]
            bone = self.rig_to_bone.get(i)
            if bone is not None and not self.follows[bone]:
                out[i] = placed(bone)
            if out[i] is None or parent < 0 or out[parent] is not None:
                continue
            fixed = np.ptp(original[:, i], axis=0).max() < 1e-3
            if parent in self.anim_index and parent not in self.rig_to_bone and fixed:
                out[parent] = out[i] @ rigid_inverse(original[:, i])

        for i in self.rig.order:
            if out[i] is not None:
                continue
            parent, bone = self.rig.parents[i], self.rig_to_bone.get(i)
            if bone is None or parent < 0:
                out[i] = original[:, i] if bone is None else placed(bone)
                if parent >= 0:
                    out[i] = out[parent] @ out[i]
            elif not self.keep_lengths:
                out[i] = placed(bone)
            else:
                unposed = pose[:, self.parents[bone]] @ self._relative_rest(bone)
                moved = (pose[:, bone, :3, 3] - unposed[:, :3, 3])[..., None]
                parent_rot = out[parent][:, :3, :3]
                offset = np.swapaxes(self.space @ parent_rot, -1, -2) @ moved
                local = self._rest_offset(i) + offset[..., 0] / self.scale
                head = out[parent][:, :3, 3] + (parent_rot @ local[..., None])[..., 0]
                out[i] = rigid(rotation(bone), head)

        local = []
        for i in self.mjba.bones:
            parent = self.rig.parents[i]
            local.append(out[i] if parent < 0 else rigid_inverse(out[parent]) @ out[i])
        return np.stack(local, axis=1)

    def origin(self, transform):
        """
        The 3x4 matrix of a MJBA (rows are the axes, the last one the position in
        meters) as a 4x4 matrix in the space of the armature.
        """
        values = np.asarray(transform, float)
        rotation = self.space @ values[:9].reshape(3, 3).T @ self.space.T
        return rigid(rotation, self.scale * 100 * self.space @ values[9:12])

    def trajectory_to_object(self, trajectory, origin=None):
        rotation = self.space @ quat_to_matrix(trajectory[:, :4]) @ self.space.T
        matrices = rigid(rotation, self.scale * trajectory[:, 4:7] @ self.space.T)
        return matrices if origin is None else origin @ matrices

    def object_to_trajectory(self, matrices, origin=None):
        if origin is not None:
            matrices = rigid_inverse(origin) @ matrices
        u, _, vt = np.linalg.svd(matrices[:, :3, :3])
        rotation = self.space.T @ (u @ vt) @ self.space
        out = np.zeros((len(matrices), 8))
        out[:, :4] = continuous(matrix_to_quat(rotation), np.array([0, 0, 0, 1.0]))
        out[:, 4:7] = matrices[:, :3, 3] @ self.space / self.scale
        return out


    def scales_to_armature(self, scales):
        """Bone scale track [frame, animated bone, 3] to {armature bone: [frame, 3]}"""
        out = {}
        for bone, i in self.bone_to_rig.items():
            out[bone] = scales[:, self.anim_index[i]] @ np.abs(self.axes[bone])
        return out

    def scales_from_armature(self, scales):
        """{armature bone: [frame, 3]} to a bone scale track [frame, animated bone, 3]"""
        frames = len(next(iter(scales.values())))
        out = np.ones((frames, len(self.mjba.bones), 3))
        for bone, values in scales.items():
            i = self.bone_to_rig.get(bone)
            if i is not None:
                out[:, self.anim_index[i]] = values @ np.abs(self.axes[bone]).T
        return out


def blank_mjba(rig):
    """
    A one frame MJBA in the rest pose of a rig, to start a new animation from. Every bone
    but the first (CharacterWorldSpaceTM) is animated.
    """
    from .format import SOURCE_HEADER, Mjba

    mjba = Mjba()
    count = len(rig.names)
    mjba.rig_bone_count = count
    mjba.bones = list(range(1, count)) or [0]
    rest = rig.rest[mjba.bones]
    mjba.rotations = matrix_to_quat(rest[:, :3, :3])[None]
    mjba.positions = rest[:, :3, 3][None]
    mjba.uses_bind = np.zeros(len(mjba.bones), bool)
    mjba.trajectory = np.array([[0, 0, 0, 1, 0, 0, 0, 0]], float)
    mjba._header = SOURCE_HEADER
    mjba.update_static()
    return mjba


def build_mjba(
    original,
    armature_map,
    pose,
    object_matrices,
    fps,
    fov=None,
    scales=None,
    face=None,
    origin=None,
):
    """
    Put a new animation in a copy of the original MJBA. object_matrices can be None to
    keep the original root motion, fov (degrees per frame) None to keep the original
    field of view, scales ({armature bone: [frame, 3]}) None to keep the original bone
    scales, face (names, [frame, channel] weights) None to keep the original facial
    animation. origin is the 4x4 matrix that the object matrices start from.
    Changes and returns original.
    """
    from .format import resample

    frames = len(pose)
    local = armature_map.from_armature(pose)
    rotations, positions = encode_local(original, local)
    rotations = continuous(rotations, original.rotations[0])

    if frames == original.frame_count:
        # Keep the exact values of the bones that weren't edited
        same = np.abs(rotations - original.rotations).max(axis=(0, 2)) < 2e-4
        rotations[:, same] = original.rotations[:, same]
        same = np.abs(positions - original.positions).max(axis=(0, 2)) < 2e-2
        positions[:, same] = original.positions[:, same]
    still = np.ptp(rotations, axis=0).max(axis=-1) < 7e-5
    rotations[:, still] = rotations[:1, still]
    still = np.ptp(positions, axis=0).max(axis=-1) < 1e-3
    positions[:, still] = positions[:1, still]

    if object_matrices is None:
        trajectory = resample(original.trajectory, frames)
    else:
        trajectory = armature_map.object_to_trajectory(object_matrices, origin)
        if frames == original.frame_count:
            # Keep the exact values of the frames that weren't moved
            near = (np.abs(trajectory[:, :4] - original.trajectory[:, :4]).max(1) < 2e-6) & (
                np.abs(trajectory[:, 4:7] - original.trajectory[:, 4:7]).max(1) < 1e-3
            )
            trajectory[near] = original.trajectory[near]

    original.rotations, original.positions = rotations, positions
    original.trajectory = np.array(trajectory)
    if fov is None:
        original.curve = resample(original.curve, frames)
    else:
        original.curve = np.array(fov, "<f4")
    if scales is not None:
        new = armature_map.scales_from_armature(scales)
        if original.scales.size or np.abs(new - 1).max() > 1e-4:
            if original.scales.shape == new.shape and np.abs(new - original.scales).max() < 1e-5:
                new = original.scales  # keep the exact values
            original.scales = np.array(new, "<f4")
        else:
            original.scales = np.zeros((0, 0, 3), "<f4")
    else:
        original.scales = resample(original.scales, frames)

    if face is not None:
        names, weights = face
        weights = np.asarray(weights, float).reshape(frames, len(names))
        old = getattr(original, "face", None)
        if (
            old is not None
            and list(old.names) == list(names)
            and old.weights.shape == weights.shape
            and np.abs(old.weights - weights).max() < 1e-5
        ):
            pass  # unchanged, the original bytes are kept
        elif len(names):
            from .face import FaceAnimation

            original.face = FaceAnimation(names, weights)
        else:
            original.face = None
    elif getattr(original, "face", None) is not None and original.face.frame_count != frames:
        from .face import FaceAnimation

        old = original.face
        original.face = FaceAnimation(old.names, resample(old.weights, frames), old.ids)
    original.set_fps(fps)
    original.update_static()
    return original
