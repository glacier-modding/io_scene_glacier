import os

import bpy
from bpy.props import BoolProperty, StringProperty
from bpy.types import Operator
from bpy_extras.io_utils import ExportHelper, ImportHelper


def _armature(context):
    obj = context.object
    if obj is not None and obj.type == "MESH":
        obj = obj.find_armature()
    return obj if obj is not None and obj.type == "ARMATURE" else None


class ImportBORG(Operator, ImportHelper):
    """Make an armature with the bones of a bone rig (.borg), the skeleton that
    weighted meshes are skinned to"""

    bl_idname = "import_armature.glacier_borg"
    bl_label = "Import BORG Bone Rig"
    bl_options = {"UNDO"}
    filename_ext = ".BORG"
    filter_glob: StringProperty(default="*.borg", options={"HIDDEN"})

    def execute(self, context):
        from . import bl_import_borg

        if context.object is not None and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        try:
            data = bl_import_borg.load_borg(self, context, self.filepath)
        except (OSError, ValueError, IndexError) as error:
            self.report({"ERROR"}, "Couldn't read the BORG: %s" % error)
            return {"CANCELLED"}
        obj = bpy.data.objects.new(data.name, data)
        context.view_layer.active_layer_collection.collection.objects.link(obj)
        for other in context.view_layer.objects:
            other.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        return {"FINISHED"}


class ExportBORG(Operator, ExportHelper):
    """Save the bones of the selected armature as a bone rig (.borg). Weighted meshes
    (PRIM) are skinned to it, and refer to its bones by their order"""

    bl_idname = "export_armature.glacier_borg"
    bl_label = "Export BORG Bone Rig"
    filename_ext = ".BORG"
    filter_glob: StringProperty(default="*.borg", options={"HIDDEN"})

    start_from_borg: BoolProperty(
        name="Start From the BORG",
        description="Keep the bones, face poses and constraints of the BORG the armature "
        "was imported with, in their order, and add the armature's other bones, so "
        "the game's meshes still fit. Off: a new BORG from the armature",
        default=True,
    )

    @classmethod
    def poll(cls, context):
        return _armature(context) is not None

    def draw(self, context):
        original = _armature(context).data.get("glacier_borg", "")
        row = self.layout.row()
        row.enabled = bool(original)
        row.prop(self, "start_from_borg")
        if original:
            self.layout.label(text=os.path.basename(original), icon="LINKED")

    def execute(self, context):
        from . import bl_export_borg

        obj = _armature(context)
        original = obj.data.get("glacier_borg", "") if self.start_from_borg else ""
        if original and not os.path.isfile(original):
            original = ""
        try:
            warnings = bl_export_borg.export_borg(obj, self.filepath, original)
        except (OSError, ValueError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        for warning in warnings:
            self.report({"WARNING"}, warning)
        return {"FINISHED"}


classes = [ImportBORG, ExportBORG]


def menu_func_import(self, context):
    self.layout.operator(ImportBORG.bl_idname, text="Glacier Bone Rig (.borg)")


def menu_func_export(self, context):
    self.layout.operator(ExportBORG.bl_idname, text="Glacier Bone Rig (.borg)")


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
