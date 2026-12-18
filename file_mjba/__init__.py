import os

import bpy
from bpy.props import BoolProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup
from bpy_extras.io_utils import ExportHelper, ImportHelper

from .format import MjbaError

# ------------------------------------------------------------------------
#    Properties
# ------------------------------------------------------------------------


class MjbaSettings(PropertyGroup):
    mrtr_path: StringProperty(
        name="Rig (MRTR)",
        description="The MRTR that the animation was made for. Leave empty to look for it "
        "in the folder of the MJBA, or in a MRTR folder next to that",
        subtype="FILE_PATH",
    )

    original_path: StringProperty(
        name="Original (MJBA)",
        description="The game animation that is replaced, everything that Blender can't "
        "edit is copied from it. Leave empty to use the last imported MJBA",
        subtype="FILE_PATH",
    )


def active_armature(context):
    obj = context.object
    if obj is not None and obj.type == "MESH":
        obj = obj.find_armature()
    return obj if obj is not None and obj.type == "ARMATURE" else None


# ------------------------------------------------------------------------
#    Operators
# ------------------------------------------------------------------------


class ImportMJBA(Operator, ImportHelper):
    """Load an animation from a .mjba file on the selected armature"""

    bl_idname = "import_anim.mjba"
    bl_label = "Import MJBA Animation"
    bl_options = {"UNDO"}
    filename_ext = ".MJBA"
    filter_glob: StringProperty(default="*.mjba", options={"HIDDEN"})

    keep_lengths: BoolProperty(
        name="Keep Bone Lengths",
        description="Keep the proportions of the armature, instead of using those of the "
        "animation's rig",
        default=True,
    )

    root_motion: BoolProperty(
        name="Root Motion",
        description="Move the armature object along the path of the animation",
        default=True,
    )

    @classmethod
    def poll(cls, context):
        return active_armature(context) is not None

    def execute(self, context):
        from . import bl_animation

        try:
            warnings = bl_animation.import_animation(
                context,
                active_armature(context),
                self.filepath,
                bpy.path.abspath(context.scene.glacier_mjba.mrtr_path),
                self.keep_lengths,
                self.root_motion,
            )
        except (MjbaError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        for warning in warnings:
            self.report({"WARNING"}, warning)
        return {"FINISHED"}


class ExportMJBA(Operator, ExportHelper):
    """Save the animation of the selected armature to a .mjba file"""

    bl_idname = "export_anim.mjba"
    bl_label = "Export MJBA Animation"
    filename_ext = ".MJBA"
    filter_glob: StringProperty(default="*.mjba", options={"HIDDEN"})

    keep_lengths: BoolProperty(
        name="Keep Bone Lengths",
        description="Use the same setting as when the animation was imported",
        default=True,
    )

    root_motion: BoolProperty(
        name="Root Motion",
        description="Save the movement of the armature object as the path of the "
        "animation. If disabled, the path of the original MJBA is used",
        default=True,
    )

    @classmethod
    def poll(cls, context):
        return active_armature(context) is not None

    def invoke(self, context, event):
        obj = active_armature(context)
        self.keep_lengths = bool(obj.get("glacier_keep_lengths", True))
        self.root_motion = bool(obj.get("glacier_root_motion", False))
        return super().invoke(context, event)

    def execute(self, context):
        from . import bl_animation

        obj = active_armature(context)
        settings = context.scene.glacier_mjba
        original = bpy.path.abspath(settings.original_path) or obj.get("glacier_mjba", "")
        rig = bpy.path.abspath(settings.mrtr_path)
        if not rig and original == obj.get("glacier_mjba"):
            rig = obj.get("glacier_mrtr", "")
        if not original:
            self.report(
                {"ERROR"},
                "Select the original MJBA in the Glacier tab of the 3D viewport's sidebar",
            )
            return {"CANCELLED"}
        try:
            frames = bl_animation.export_animation(
                context,
                obj,
                self.filepath,
                original,
                rig,
                self.keep_lengths,
                self.root_motion,
            )
        except (MjbaError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report(
            {"INFO"}, "Saved %d frames to %s" % (frames, os.path.basename(self.filepath))
        )
        return {"FINISHED"}


# ------------------------------------------------------------------------
#    Panels
# ------------------------------------------------------------------------


class GLACIER_PT_animationPanel(Panel):
    bl_idname = "GLACIER_PT_animationPanel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Glacier"
    bl_label = "Animation"

    def draw(self, context):
        layout = self.layout
        settings = context.scene.glacier_mjba
        obj = active_armature(context)

        if obj is None:
            layout.label(text="Select an armature", icon="INFO")
        else:
            layout.label(text=obj.name, icon="ARMATURE_DATA")
        def path_field(prop, label, remembered):
            # The fields are optional, show what is used when they are empty
            layout.label(text=label)
            layout.prop(settings, prop, text="")
            if not getattr(settings, prop) and obj is not None and obj.get(remembered):
                layout.label(text=os.path.basename(obj[remembered]), icon="LINKED")

        path_field("mrtr_path", "Rig (MRTR):", "glacier_mrtr")
        layout.operator(ImportMJBA.bl_idname, text="Import MJBA")
        layout.separator()
        path_field("original_path", "Original MJBA:", "glacier_mjba")
        layout.operator(ExportMJBA.bl_idname, text="Export MJBA")


# ------------------------------------------------------------------------
#    Registration
# ------------------------------------------------------------------------

classes = [
    MjbaSettings,
    ImportMJBA,
    ExportMJBA,
    GLACIER_PT_animationPanel,
]


def menu_func_import_mjba(self, context):
    self.layout.operator(ImportMJBA.bl_idname, text="Glacier Animation (.mjba)")


def menu_func_export_mjba(self, context):
    self.layout.operator(ExportMJBA.bl_idname, text="Glacier Animation (.mjba)")


def register():
    for cls in classes:
        bpy.utils.register_class(cls)

    bpy.types.TOPBAR_MT_file_import.append(menu_func_import_mjba)
    bpy.types.TOPBAR_MT_file_export.append(menu_func_export_mjba)
    bpy.types.Scene.glacier_mjba = PointerProperty(type=MjbaSettings)


def unregister():
    del bpy.types.Scene.glacier_mjba
    bpy.types.TOPBAR_MT_file_export.remove(menu_func_export_mjba)
    bpy.types.TOPBAR_MT_file_import.remove(menu_func_import_mjba)

    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
