import json
import os

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy.types import Operator, Panel
from bpy_extras.io_utils import ExportHelper, ImportHelper

from ..file_mjba.format import MjbaError

_items_cache = {}


def _sequence_items(self, context):
    from . import bl_sequence

    path = self.filepath
    if path not in _items_cache and os.path.isfile(path):
        _items_cache.clear()
        _items_cache[path] = [
            (key, name, key) for key, name in bl_sequence.list_sequences(path)
        ]
    return _items_cache.get(path) or [("", "No sequences in this file", "")]


class ImportSequence(Operator, ImportHelper):
    """Load a sequence (ZSequenceEntity) of a QuickEntity .entity.json: its actors,
    cameras and camera cuts"""

    bl_idname = "import_scene.glacier_sequence"
    bl_label = "Import Glacier Sequence"
    bl_options = {"UNDO"}
    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    sequence: EnumProperty(
        name="Sequence",
        items=_sequence_items,
        description="The sequence of the file to load",
    )
    resources: StringProperty(
        name="Resources",
        description="Folder with the extracted animations (MJBA), their rigs (MRTR) and "
        "events (ATMD), named by hash. Searched with its subfolders",
        subtype="DIR_PATH",
    )
    keep_lengths: BoolProperty(
        name="Keep Bone Lengths",
        description="Keep the proportions of the armatures",
        default=True,
    )

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "sequence")
        layout.label(text="Resources (MJBA, MRTR):")
        layout.prop(self, "resources", text="")
        layout.prop(self, "keep_lengths")

    def execute(self, context):
        from . import bl_sequence

        try:
            warnings = bl_sequence.import_sequence(
                context,
                self.filepath,
                self.sequence,
                bpy.path.abspath(self.resources),
                self.keep_lengths,
            )
        except (bl_sequence.SequenceError, MjbaError, OSError, ValueError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        for warning in warnings[:20]:
            self.report({"WARNING"}, warning)
        return {"FINISHED"}


class ExportSequence(Operator, ExportHelper):
    """Write the timing, curves and camera cuts of the imported sequence back to a
    .entity.json file (everything else is copied from the imported file)"""

    bl_idname = "export_scene.glacier_sequence"
    bl_label = "Export Glacier Sequence"
    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return "glacier_sequence" in context.scene.keys()

    def invoke(self, context, event):
        info = json.loads(context.scene["glacier_sequence"])
        self.filepath = info["path"]
        return super().invoke(context, event)

    def execute(self, context):
        from . import bl_sequence

        try:
            changed = bl_sequence.export_sequence(context, self.filepath)
        except (bl_sequence.SequenceError, OSError, ValueError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report(
            {"INFO"}, "Saved %s (%d changes)" % (os.path.basename(self.filepath), changed)
        )
        return {"FINISHED"}


class GLACIER_OT_dress_actor(Operator):
    """Make the selected character armatures (a PRIM imported with its BORG) follow the
    active armature (an actor of the sequence) bone by bone, to see the actor with a mesh"""

    bl_idname = "glacier.dress_actor"
    bl_label = "Dress Actor"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        actor = context.active_object
        return (
            actor is not None
            and actor.type == "ARMATURE"
            and any(
                o.type == "ARMATURE" and o != actor for o in context.selected_objects
            )
        )

    def execute(self, context):
        from . import bl_sequence

        actor = context.active_object
        followed = 0
        for character in context.selected_objects:
            if character.type == "ARMATURE" and character != actor:
                followed += bl_sequence.dress_actor(actor, character)
        if not followed:
            self.report({"ERROR"}, "The armatures have no bones with the same names")
            return {"CANCELLED"}
        self.report({"INFO"}, "%d bones follow %s" % (followed, actor.name))
        return {"FINISHED"}


class GLACIER_PT_sequencePanel(Panel):
    bl_idname = "GLACIER_PT_sequencePanel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Glacier"
    bl_label = "Sequence"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        layout.operator(ImportSequence.bl_idname, text="Import Sequence", icon="IMPORT")
        if "glacier_sequence" not in scene.keys():
            return
        info = json.loads(scene["glacier_sequence"])
        layout.label(text=os.path.basename(info["path"]), icon="FILE")
        layout.label(text="%.2f fps, %d camera cuts" % (info["fps"], len(info["cuts"])))
        layout.operator(ExportSequence.bl_idname, text="Export Sequence", icon="EXPORT")
        layout.label(text="Camera cuts are markers with a camera", icon="INFO")
        layout.label(text="(Timeline: Marker > Bind Camera to Markers)")
        layout.separator()
        layout.operator(GLACIER_OT_dress_actor.bl_idname, icon="MOD_ARMATURE")
        layout.label(text="Select a character, then an actor", icon="INFO")


classes = [ImportSequence, ExportSequence, GLACIER_OT_dress_actor, GLACIER_PT_sequencePanel]


def menu_import(self, context):
    self.layout.operator(ImportSequence.bl_idname, text="Glacier Sequence (.entity.json)")


def menu_export(self, context):
    self.layout.operator(ExportSequence.bl_idname, text="Glacier Sequence (.entity.json)")


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file_import.append(menu_import)
    bpy.types.TOPBAR_MT_file_export.append(menu_export)


def unregister():
    bpy.types.TOPBAR_MT_file_export.remove(menu_export)
    bpy.types.TOPBAR_MT_file_import.remove(menu_import)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
