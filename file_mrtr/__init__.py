import os

import bpy
from bpy.props import BoolProperty, StringProperty
from bpy.types import Operator
from bpy_extras.io_utils import ExportHelper, ImportHelper

# The rig an armature was made from, and the rig bones that carry the root motion
ORDER = "glacier_mrtr_order"
TRAJECTORY = "glacier_trajectory"
CHARACTER_ROOT = "glacier_character_root"


def armature_arrays(obj):
    """Names, parents (parents first) and armature space rest matrices of an armature"""
    import numpy as np

    bones, pending = [], [b for b in obj.data.bones if b.parent is None]
    while pending:
        bone = pending.pop(0)
        bones.append(bone)
        pending += bone.children
    names = [b.name for b in bones]
    parents = [names.index(b.parent.name) if b.parent else -1 for b in bones]
    rest = np.array([[list(row) for row in b.matrix_local] for b in bones])
    return names, parents, rest


def import_rig(context, filepath):
    from ..file_mjba.bl_animation import build_armature, read_rig
    from .build import rig_from_mrtr

    mrtr = read_rig(filepath)
    rig = rig_from_mrtr(mrtr)
    if context.object is not None and context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    name = os.path.basename(filepath).split(".")[0]
    obj = build_armature(context, rig, name)
    obj["glacier_mrtr"] = os.path.abspath(filepath)
    obj.data[ORDER] = list(rig.names)
    obj.data[TRAJECTORY] = rig.names[mrtr.trajectory_bone_index]
    obj.data[CHARACTER_ROOT] = rig.names[mrtr.character_root_bone_index]
    _add_camera(context, obj, rig)
    return obj


def _add_camera(context, obj, rig):
    """A camera rig gets a Blender camera on its camera bone, to look through and to key the field of view"""
    from types import SimpleNamespace

    from ..file_mjba.bl_animation import attach_camera, camera_bone
    from ..file_mjba.pose import ArmatureMap

    if camera_bone(obj) is None:
        return None
    names, parents, rest = armature_arrays(obj)
    count = len(rig.names)
    everything = SimpleNamespace(rig_bone_count=count, bones=list(range(count)), bind=None)
    return attach_camera(context, obj, ArmatureMap(rig, everything, names, parents, rest, True), names)


def export_rig(obj, filepath, original_path="", use_armature_rest=False):
    """Returns the warnings"""
    from .. import io_binary
    from ..glacier_meta import write_meta
    from ..file_mjba.bl_animation import read_rig
    from .build import build_rig

    names, parents, rest = armature_arrays(obj)
    original = read_rig(original_path) if original_path else None
    mrtr, warnings = build_rig(
        names,
        parents,
        rest,
        original,
        use_armature_rest,
        order=list(obj.data.get(ORDER, [])),
        trajectory=obj.data.get(TRAJECTORY),
        character_root=obj.data.get(CHARACTER_ROOT),
        # Added to an existing rig: only the bones that didn't come from a BORG
        skip=[n for n in names if "glacier_bind" in obj.data.bones[n]] if original else (),
    )
    with open(filepath, "wb") as f:
        mrtr.write(io_binary.BinaryReader(f))
    write_meta(filepath, "MRTR")
    order = [n.decode("utf-8") for n in mrtr.bone_name_map.data]
    obj.data[ORDER] = order
    obj.data[TRAJECTORY] = order[mrtr.trajectory_bone_index]
    obj.data[CHARACTER_ROOT] = order[mrtr.character_root_bone_index]
    obj["glacier_mrtr"] = os.path.abspath(filepath)
    return warnings


def _armature(context):
    obj = context.object
    if obj is not None and obj.type == "MESH":
        obj = obj.find_armature()
    return obj if obj is not None and obj.type == "ARMATURE" else None


class ImportMRTR(Operator, ImportHelper):
    """Make an armature with the bones of a rig (.mrtr)"""

    bl_idname = "import_armature.glacier_mrtr"
    bl_label = "Import MRTR Rig"
    bl_options = {"UNDO"}
    filename_ext = ".MRTR"
    filter_glob: StringProperty(default="*.mrtr", options={"HIDDEN"})

    def execute(self, context):
        from ..file_mjba.format import MjbaError

        try:
            import_rig(context, self.filepath)
        except (MjbaError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class ExportMRTR(Operator, ExportHelper):
    """Save the bones of the selected armature as a rig (.mrtr). Animations (MJBA) are
    made for a rig, and refer to its bones by their order"""

    bl_idname = "export_armature.glacier_mrtr"
    bl_label = "Export MRTR Rig"
    filename_ext = ".MRTR"
    filter_glob: StringProperty(default="*.mrtr", options={"HIDDEN"})

    start_from_rig: BoolProperty(
        name="Start From the Rig",
        description="Keep the bones of the rig the armature was made from (or the one "
        "in the Glacier tab) in their order, and add the armature's other bones after "
        "them, so the game's animations still fit. Off: a new rig from the armature",
        default=True,
    )

    use_armature_rest: BoolProperty(
        name="Use Armature Rest Pose",
        description="Move the rig's bones to where the armature has them. Off: only new "
        "bones come from the armature",
        default=False,
    )

    @classmethod
    def poll(cls, context):
        return _armature(context) is not None

    def original(self, context):
        path = bpy.path.abspath(context.scene.glacier_mjba.mrtr_path)
        return path or _armature(context).get("glacier_mrtr", "")

    def draw(self, context):
        layout = self.layout
        original = self.original(context)
        row = layout.row()
        row.enabled = bool(original)
        row.prop(self, "start_from_rig")
        if original:
            layout.label(text=os.path.basename(original), icon="LINKED")
        row = layout.row()
        row.enabled = bool(original) and self.start_from_rig
        row.prop(self, "use_armature_rest")

    def execute(self, context):
        from ..file_mjba.format import MjbaError

        obj = _armature(context)
        original = self.original(context) if self.start_from_rig else ""
        if original and not os.path.isfile(original):
            original = ""
        if os.path.abspath(original) == os.path.abspath(self.filepath):
            original = ""  # writing over the rig the armature was made from
        try:
            warnings = export_rig(obj, self.filepath, original, self.use_armature_rest)
        except (MjbaError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        for warning in warnings:
            self.report({"WARNING"}, warning)
        return {"FINISHED"}


classes = [ImportMRTR, ExportMRTR]


def menu_func_import(self, context):
    self.layout.operator(ImportMRTR.bl_idname, text="Glacier Rig (.mrtr)")


def menu_func_export(self, context):
    self.layout.operator(ExportMRTR.bl_idname, text="Glacier Rig (.mrtr)")


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file_import.append(menu_func_import)
    bpy.types.TOPBAR_MT_file_export.append(menu_func_export)


def unregister():
    bpy.types.TOPBAR_MT_file_export.remove(menu_func_export)
    bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
