import os

import bpy
from bpy.props import BoolProperty, EnumProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup, UIList
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import bl_events
from ..file_atmd.format import AtmdError
from .format import MjbaError

# ------------------------------------------------------------------------
#    Properties
# ------------------------------------------------------------------------


def _shown_path(name, prop, remembered, description):
    """
    The field of a path in the panel. While @p prop is empty it shows the file that is used in its place, which the
    selected armature remembers, without choosing it for other armatures too
    """

    def of_armature():
        obj = active_armature(bpy.context)
        return obj.get(remembered, "") if obj is not None else ""

    def get(self):
        return getattr(self, prop) or of_armature()

    def set(self, value):
        setattr(self, prop, "" if value == of_armature() else value)

    return StringProperty(name=name, description=description, subtype="FILE_PATH", get=get, set=set)


class MjbaSettings(PropertyGroup):
    mrtr_path: StringProperty(
        name="Rig (MRTR)",
        description="The MRTR that the animation was made for. Leave empty to look for it "
        "in the folder of the MJBA, or in a MRTR folder next to that, and else to use the one "
        "of the armature",
        subtype="FILE_PATH",
    )

    original_path: StringProperty(
        name="Original (MJBA)",
        description="The game animation that is replaced, everything that Blender can't "
        "edit is copied from it. Leave empty to use the last imported MJBA",
        subtype="FILE_PATH",
    )

    shown_mrtr: _shown_path(
        "Rig (MRTR)",
        "mrtr_path",
        "glacier_mrtr",
        "The MRTR that the animation was made for. Unless you choose one, the MRTR in the folder of the MJBA is used, "
        "or in a MRTR folder next to that, and else that of the armature, which is shown here",
    )

    shown_mjba: _shown_path(
        "Original (MJBA)",
        "original_path",
        "glacier_mjba",
        "The game animation that is replaced, everything that Blender can't edit is copied from it. Unless you choose "
        "one, the MJBA that was last imported on the armature is used, which is shown here",
    )

    borg_path: StringProperty(
        name="Face Poses (BORG)",
        description="The BORG of the character, it has the face poses that the facial "
        "animation blends. Leave empty to use the BORG the armature was imported with",
        subtype="FILE_PATH",
    )

    edit_rig_skip: StringProperty(
        name="Leave Out",
        description="Bones whose names contain one of these (separated by commas) get no bone in the "
        "edit rig, they keep following their parent",
        default="xtra, attacher, nub, twist, fa_, _target, mus_, slot, face",
    )


def active_armature(context):
    """The selected game armature (also when its mesh, a part of its outfit or its edit rig is selected)"""
    from .bl_edit_rig import game_armature

    obj = context.object
    if obj is not None and obj.type == "EMPTY":
        obj = obj.parent
    if obj is not None and obj.type == "MESH":
        obj = obj.find_armature()
    obj = game_armature(obj)
    return obj if obj is not None and obj.type == "ARMATURE" else None


# ------------------------------------------------------------------------
#    Operators
# ------------------------------------------------------------------------


class ImportMJBA(Operator, ImportHelper):
    """Load an animation from a .mjba file on the selected armature. Without a
    selected armature, one is made from the rig (MRTR), with a camera for camera rigs"""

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

    def execute(self, context):
        from . import bl_animation

        if context.object is not None and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        try:
            _, warnings = bl_animation.import_animation(
                context,
                active_armature(context),
                self.filepath,
                bpy.path.abspath(context.scene.glacier_mjba.mrtr_path),
                self.keep_lengths,
                self.root_motion,
            )
        except (MjbaError, AtmdError, OSError) as error:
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

    action_range: BoolProperty(
        name="Action Frame Range",
        description="Export the frames of the armature's action instead of the scene's "
        "frame range (for an animation of a sequence: select its strip, press Tab)",
        default=False,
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
        if not rig and not original:
            rig = obj.get("glacier_mrtr", "")
        if not original and not rig:
            self.report(
                {"ERROR"},
                "Select the original MJBA in the Glacier tab of the 3D viewport's sidebar, "
                "or for a new animation the rig (MRTR)",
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
                self.action_range,
            )
        except (MjbaError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report(
            {"INFO"}, "Saved %d frames to %s" % (frames, os.path.basename(self.filepath))
        )
        return {"FINISHED"}


def active_action(context):
    obj = active_armature(context)
    if obj is None or obj.animation_data is None:
        return None
    return obj.animation_data.action


class GLACIER_OT_face_preview(Operator):
    """Key the face bones from the facial animation weights, with the face poses of
    the BORG, to see the facial animation. Run it again after editing the weights"""

    bl_idname = "glacier.face_preview"
    bl_label = "Preview Face"
    bl_options = {"UNDO"}

    @classmethod
    def poll(cls, context):
        return active_action(context) is not None

    def execute(self, context):
        from . import bl_face

        try:
            count = bl_face.preview(context, active_armature(context))
        except MjbaError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, "Keyed %d face bones" % count)
        return {"FINISHED"}


def _face_pose_items(self, context):
    from . import bl_face

    obj = active_armature(context)
    names = bl_face.pose_names(context, obj) if obj is not None else []
    _face_pose_items.cache = [(n, n, "") for n in names] or [("", "No face poses", "")]
    return _face_pose_items.cache


class GLACIER_OT_face_add(Operator):
    """Add a weight for a face pose of the BORG to the facial animation"""

    bl_idname = "glacier.face_add"
    bl_label = "Add Face Pose"
    bl_options = {"UNDO"}
    bl_property = "pose"

    pose: EnumProperty(name="Face Pose", items=_face_pose_items)

    @classmethod
    def poll(cls, context):
        return active_armature(context) is not None

    def invoke(self, context, event):
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        from . import bl_face

        if not self.pose:
            self.report({"ERROR"}, "Select the BORG of the character first")
            return {"CANCELLED"}
        bl_face.add_channel(active_armature(context), self.pose)
        return {"FINISHED"}


class GLACIER_OT_edit_rig_add(Operator):
    """Animate with a simple rig: a new armature with only the main bones, each pointing at the next one. \
The game armature follows it, and Export MJBA saves what it shows"""

    bl_idname = "glacier.edit_rig_add"
    bl_label = "Add Edit Rig"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        from .bl_edit_rig import edit_rig_of

        obj = active_armature(context)
        return obj is not None and edit_rig_of(obj) is None

    def execute(self, context):
        from .bl_edit_rig import add_edit_rig

        obj = active_armature(context)
        rig = add_edit_rig(context, obj, context.scene.glacier_mjba.edit_rig_skip)
        self.report({"INFO"}, "Animate %s, %d bones" % (rig.name, len(rig.data.bones) // 2))
        return {"FINISHED"}


class GLACIER_OT_edit_rig_apply(Operator):
    """Key the game armature with the edit rig's animation, then remove the edit rig"""

    bl_idname = "glacier.edit_rig_apply"
    bl_label = "Apply Edit Rig"
    bl_options = {"REGISTER", "UNDO"}

    bake: BoolProperty(
        name="Keep Animation",
        description="Key the game armature with the edit rig's animation. Without it, the edit rig "
        "is removed and the game armature goes back to its own animation",
        default=True,
    )

    @classmethod
    def poll(cls, context):
        from .bl_edit_rig import edit_rig_of

        obj = active_armature(context)
        return obj is not None and edit_rig_of(obj) is not None

    def execute(self, context):
        from .bl_edit_rig import remove_edit_rig

        remove_edit_rig(context, active_armature(context), self.bake)
        return {"FINISHED"}


class ImportATMD(Operator, ImportHelper):
    """Load the events of an animation (.atmd) on the action of the selected armature"""

    bl_idname = "import_anim.atmd"
    bl_label = "Import ATMD Events"
    bl_options = {"UNDO"}
    filename_ext = ".ATMD"
    filter_glob: StringProperty(default="*.atmd", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return active_action(context) is not None

    def execute(self, context):
        action = active_action(context)
        first, last = bl_events.take_frames(action, context.scene)
        try:
            count = bl_events.import_events(action, self.filepath, first, last - first + 1)
        except (AtmdError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, "Loaded %d events" % count)
        return {"FINISHED"}


class ExportATMD(Operator, ExportHelper):
    """Save the events of the selected armature's action to a .atmd file"""

    bl_idname = "export_anim.atmd"
    bl_label = "Export ATMD Events"
    filename_ext = ".ATMD"
    filter_glob: StringProperty(default="*.atmd", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return active_action(context) is not None

    def execute(self, context):
        action = active_action(context)
        # Events are placed in the frames that the MJBA is exported from
        scene = context.scene
        try:
            count = bl_events.export_events(
                action, self.filepath, scene.frame_start,
                scene.frame_end - scene.frame_start + 1,
            )
        except (AtmdError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, "Saved %d events" % count)
        return {"FINISHED"}


class GLACIER_OT_event_add(Operator):
    """Add an event at the current frame"""

    bl_idname = "glacier.event_add"
    bl_label = "Add Event"
    bl_options = {"UNDO"}

    @classmethod
    def poll(cls, context):
        return active_action(context) is not None

    def execute(self, context):
        action = active_action(context)
        current = action.glacier_events[action.glacier_event_index] if (
            0 <= action.glacier_event_index < len(action.glacier_events)
        ) else None
        bl_events.add_event(
            action, context.scene.frame_current, current.track if current else "Control"
        )
        action.glacier_event_index = len(action.glacier_events) - 1
        return {"FINISHED"}


class GLACIER_OT_event_remove(Operator):
    """Remove the selected event"""

    bl_idname = "glacier.event_remove"
    bl_label = "Remove Event"
    bl_options = {"UNDO"}

    @classmethod
    def poll(cls, context):
        action = active_action(context)
        return action is not None and 0 <= action.glacier_event_index < len(
            action.glacier_events
        )

    def execute(self, context):
        action = active_action(context)
        bl_events.remove_event(action, action.glacier_event_index)
        action.glacier_event_index = max(0, action.glacier_event_index - 1)
        return {"FINISHED"}


class GLACIER_UL_events(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_property):
        marker = data.pose_markers.get(item.name)
        frame = marker.frame if marker is not None else round(item.frame)
        row = layout.row()
        row.label(text="%d" % frame)
        row.label(text=item.track)
        row.label(text=str(item.event_id))
        row.label(text=bl_events._short(item.data_type) if item.data_type != "void" else "")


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
        layout.label(text="Rig (MRTR):")
        layout.prop(settings, "shown_mrtr", text="")
        layout.operator(ImportMJBA.bl_idname, text="Import MJBA")
        layout.separator()
        layout.label(text="Original MJBA:")
        layout.prop(settings, "shown_mjba", text="")
        if not settings.shown_mjba:
            layout.label(text="None: a new animation for the rig", icon="INFO")
        layout.operator(ExportMJBA.bl_idname, text="Export MJBA")

        if obj is None:
            return
        from .bl_animation import find_camera

        camera = find_camera(obj)
        if camera is not None:
            box = layout.box()
            box.label(text="Camera", icon="CAMERA_DATA")
            box.label(text=camera.name)
            if "glacier_fov" in camera.keys():
                box.prop(camera, '["glacier_fov"]', text="Field of View (vertical)")


class GLACIER_PT_editRigPanel(Panel):
    bl_idname = "GLACIER_PT_editRigPanel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Glacier"
    bl_label = "Edit Rig"
    bl_parent_id = "GLACIER_PT_animationPanel"

    def draw(self, context):
        from .bl_edit_rig import edit_rig_of

        layout = self.layout
        obj = active_armature(context)
        rig = edit_rig_of(obj) if obj is not None else None
        if rig is None:
            layout.prop(context.scene.glacier_mjba, "edit_rig_skip")
            layout.operator(GLACIER_OT_edit_rig_add.bl_idname, icon="BONE_DATA")
            return
        layout.label(text="Animate " + rig.name, icon="ARMATURE_DATA")
        row = layout.row(align=True)
        row.operator(GLACIER_OT_edit_rig_apply.bl_idname, text="Apply", icon="CHECKMARK").bake = True
        row.operator(GLACIER_OT_edit_rig_apply.bl_idname, text="Discard", icon="X").bake = False


class GLACIER_PT_rigPanel(Panel):
    bl_idname = "GLACIER_PT_rigPanel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Glacier"
    bl_label = "Rig (MRTR, BORG)"
    bl_parent_id = "GLACIER_PT_animationPanel"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        layout.label(text="Animation rig (MRTR):")
        row = layout.row(align=True)
        row.operator("import_armature.glacier_mrtr", text="Import", icon="IMPORT")
        row.operator("export_armature.glacier_mrtr", text="Export", icon="EXPORT")
        layout.label(text="Mesh skeleton (BORG):")
        row = layout.row(align=True)
        row.operator("import_armature.glacier_borg", text="Import", icon="IMPORT")
        row.operator("export_armature.glacier_borg", text="Export", icon="EXPORT")


class GLACIER_PT_facePanel(Panel):
    bl_idname = "GLACIER_PT_facePanel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Glacier"
    bl_label = "Facial Animation"
    bl_parent_id = "GLACIER_PT_animationPanel"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        return active_armature(context) is not None

    def draw(self, context):
        from .bl_animation import FACE, face_channels

        layout = self.layout
        obj = active_armature(context)
        settings = context.scene.glacier_mjba
        layout.label(text="Face Poses (BORG):")
        layout.prop(settings, "borg_path", text="")
        remembered = obj.get("glacier_borg") or obj.data.get("glacier_borg")
        if not settings.borg_path and remembered:
            layout.label(text=os.path.basename(remembered), icon="LINKED")
        row = layout.row(align=True)
        row.operator(GLACIER_OT_face_add.bl_idname, icon="ADD")
        row.operator(GLACIER_OT_face_preview.bl_idname, icon="HIDE_OFF")
        column = layout.column(align=True)
        for name in face_channels(obj):
            column.prop(obj, '["%s%s"]' % (FACE, name), text=name, slider=True)


class GLACIER_PT_eventsPanel(Panel):
    bl_idname = "GLACIER_PT_eventsPanel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Glacier"
    bl_label = "Events (ATMD)"
    bl_parent_id = "GLACIER_PT_animationPanel"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        return active_armature(context) is not None

    def draw(self, context):
        layout = self.layout
        action = active_action(context)
        if action is None:
            layout.label(text="Import or make an animation first", icon="INFO")
            return
        row = layout.row(align=True)
        row.operator(ImportATMD.bl_idname, text="Import", icon="IMPORT")
        row.operator(ExportATMD.bl_idname, text="Export", icon="EXPORT")
        row = layout.row()
        row.template_list(
            "GLACIER_UL_events", "", action, "glacier_events", action, "glacier_event_index"
        )
        column = row.column(align=True)
        column.operator(GLACIER_OT_event_add.bl_idname, text="", icon="ADD")
        column.operator(GLACIER_OT_event_remove.bl_idname, text="", icon="REMOVE")
        index = action.glacier_event_index
        if 0 <= index < len(action.glacier_events):
            bl_events.draw_event(layout.box(), action.glacier_events[index])
        layout.label(text="Move events in the Action Editor", icon="INFO")
        layout.label(text="(View > Show Pose Markers)")


# ------------------------------------------------------------------------
#    Registration
# ------------------------------------------------------------------------

classes = [
    GLACIER_OT_edit_rig_add,
    GLACIER_OT_edit_rig_apply,
    MjbaSettings,
    ImportMJBA,
    ExportMJBA,
    GLACIER_OT_face_preview,
    GLACIER_OT_face_add,
    ImportATMD,
    ExportATMD,
    GLACIER_OT_event_add,
    GLACIER_OT_event_remove,
    GLACIER_UL_events,
    GLACIER_PT_animationPanel,
    GLACIER_PT_editRigPanel,
    GLACIER_PT_rigPanel,
    GLACIER_PT_facePanel,
    GLACIER_PT_eventsPanel,
]


def menu_func_import_mjba(self, context):
    self.layout.operator(ImportMJBA.bl_idname, text="Glacier Animation (.mjba)")
    self.layout.operator(ImportATMD.bl_idname, text="Glacier Animation Events (.atmd)")


def menu_func_export_mjba(self, context):
    self.layout.operator(ExportMJBA.bl_idname, text="Glacier Animation (.mjba)")
    self.layout.operator(ExportATMD.bl_idname, text="Glacier Animation Events (.atmd)")


def register():
    bl_events.register()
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
    bl_events.unregister()


if __name__ == "__main__":
    register()
