"""Between the matrices of Blender's objects and the transforms of the Editor."""

from mathutils import Euler, Matrix, Vector


def to_matrix(transform, center=None):
    """The matrix of a transform of the Editor. The mesh of an outfit part changes around its @p center."""
    position, rotation, scale = (transform[key] for key in ("position", "rotation", "scale"))
    # The Editor's rotation is in radians: "yaw" is around X, "pitch" around Y and "roll", the first applied, around Z
    matrix = Euler((rotation["yaw"], rotation["pitch"], rotation["roll"]), "ZXY").to_matrix()
    matrix = matrix @ Matrix.Diagonal((scale["x"], scale["y"], scale["z"]))
    translation = Vector((position["x"], position["y"], position["z"]))
    if center is not None:
        center = Vector(center)
        translation += center - matrix @ center
    return Matrix.Translation(translation) @ matrix.to_4x4()


def from_matrix(matrix, center=None):
    """The transform that to_matrix makes @p matrix of."""
    translation, rotation, scale = matrix.decompose()
    if center is not None:
        center = Vector(center)
        translation += matrix.to_3x3() @ center - center
    euler = rotation.to_euler("ZXY")
    return {
        "position": dict(zip("xyz", translation)),
        "rotation": {"yaw": euler.x, "pitch": euler.y, "roll": euler.z},
        "scale": dict(zip("xyz", scale)),
    }


def is_close(a, b):
    """Whether two matrices are the same but for the precision of Blender's numbers."""
    return all(
        abs(x - y) <= 1e-5 * max(1.0, abs(x))
        for row_a, row_b in zip(a, b)
        for x, y in zip(row_a, row_b)
    )
