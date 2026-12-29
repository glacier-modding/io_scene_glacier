import json
import os

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import Operator, Panel, PropertyGroup, UIList
from bpy_extras.io_utils import ExportHelper, ImportHelper

from ..file_mjba.format import MjbaError

ALL = "ALL"
_items_cache = {}


def _sequence_items(self, context):
    from . import bl_sequence

    path = self.filepath
    if path not in _items_cache and os.path.isfile(path):
        _items_cache.clear()
        found = [(key, name, key) for key, name in bl_sequence.list_sequences(path)]
        if found:
            found.insert(
                0, (ALL, "All (%d)" % len(found), "Load every sequence of the file")
            )
        _items_cache[path] = found
    return _items_cache.get(path) or [("", "No sequences in this file", "")]


class SequenceMarker(PropertyGroup):
    """A timeline marker of a sequence that isn't shown"""

    frame: IntProperty()
    camera: PointerProperty(type=bpy.types.Object)


class SequenceState(PropertyGroup):
    """A sequence of the scene, with its timeline"""

    info: StringProperty()  # JSON: where it is from, and its timing when it was imported
    collection: PointerProperty(type=bpy.types.Collection)
    has_collection: BoolProperty()
    frame_end: IntProperty()
    markers: CollectionProperty(type=SequenceMarker)


def _index_changed(scene, context):
    from . import bl_sequence

    if scene.glacier_sequence_index != scene.glacier_sequence_shown and context.scene == scene:
        bl_sequence.show_sequence(context, scene.glacier_sequence_index)


class GLACIER_UL_sequences(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_property, index=0, flt_flag=0):
        layout.label(text=item.name, icon="SEQUENCE")


class ImportSequence(Operator, ImportHelper):
    """Load the sequences (ZSequenceEntity) of a QuickEntity .entity.json: their actors,
    cameras and camera cuts"""

    bl_idname = "import_scene.glacier_sequence"
    bl_label = "Import Glacier Sequence"
    bl_options = {"UNDO"}
    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    sequence: EnumProperty(
        name="Sequence",
        items=_sequence_items,
        description="The sequences of the file to load",
        options={"SKIP_SAVE"},
    )
    resources: StringProperty(
        name="Resources",
        description="Folder with the extracted animations (MJBA), their rigs (MRTR) and "
        "events (ATMD), named by hash. Searched with its subfolders. What isn't there is extracted from the game with "
        "the tools of the add-on's preferences",
        subtype="DIR_PATH",
    )
    keep_lengths: BoolProperty(
        name="Keep Bone Lengths",
        description="Keep the proportions of the armatures",
        default=True,
    )

    npcs: BoolProperty(
        name="NPCs and Moving Objects",
        description="Load the meshes of what the sequence moves, such as vehicles, and of the NPCs of a scene that "
        "NavKit extracted: with their bones, and the animations and places that the sequence gives them. The scene's "
        "own, which don't move, are hidden while the sequence is shown",
        default=True,
    )

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "sequence")
        layout.prop(self, "npcs")
        layout.label(text="Resources (MJBA, MRTR), optional:")
        layout.prop(self, "resources", text="")
        layout.prop(self, "keep_lengths")

    def execute(self, context):
        from . import bl_sequence

        try:
            names, warnings = bl_sequence.import_sequences(
                context,
                self.filepath,
                None if self.sequence in ("", ALL) else [self.sequence],
                bpy.path.abspath(self.resources),
                self.keep_lengths,
                self.npcs,
                self,
            )
        except (bl_sequence.SequenceError, MjbaError, OSError, ValueError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        for warning in warnings[:20]:
            self.report({"WARNING"}, warning)
        if len(warnings) > 20:
            print("\n".join(warnings))
            self.report(
                {"WARNING"},
                "%d more warnings, listed in the system console" % (len(warnings) - 20),
            )
        self.report({"INFO"}, "Imported %s" % ", ".join(names))
        return {"FINISHED"}


class ExportSequence(Operator, ExportHelper):
    """Write the timing, curves and camera cuts of the imported sequences back to a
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


class ExportNewSequence(Operator, ExportHelper):
    """Make a new sequence from the cameras, actors and camera markers of the active
    collection, and add it to a .entity.json (a new file, or a brick of your mod).
    Exporting again with the same name replaces it"""

    bl_idname = "export_scene.glacier_new_sequence"
    bl_label = "Export New Sequence"
    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    sequence_name: StringProperty(
        name="Name",
        description="The name of the sequence entity",
        default="SEQ_New",
    )
    letterbox_fade: FloatProperty(
        name="Letterbox Fade Out",
        description="Seconds the black bars take to fade out at the end of the sequence. The "
        "game's intros use 1.5; 0 removes them at once",
        default=1.5,
        min=0.0,
        soft_max=5.0,
    )

    def invoke(self, context, event):
        if self.sequence_name == "SEQ_New" and context.collection is not None:
            if context.collection.name.startswith("SEQ_"):
                self.sequence_name = context.collection.name
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "sequence_name")
        layout.prop(self, "letterbox_fade")
        layout.label(text="From collection: %s" % context.collection.name)

    def execute(self, context):
        from . import bl_sequence

        try:
            _, warnings = bl_sequence.new_sequence(
                context,
                self.filepath,
                self.sequence_name.strip() or "SEQ_New",
                letterbox_fade=self.letterbox_fade,
            )
        except (bl_sequence.SequenceError, OSError, ValueError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        for warning in warnings[:20]:
            self.report({"WARNING"}, warning)
        self.report({"INFO"}, "Saved %s in %s" % (self.sequence_name, os.path.basename(self.filepath)))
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


class GLACIER_OT_actor_target(Operator):
    """Make the active armature an actor of new sequences: it plays its animation on the
    entity whose ID you set (like Agent47_Default in the brick that has 47)"""

    bl_idname = "glacier.actor_target"
    bl_label = "Make Actor"
    bl_options = {"UNDO"}

    def execute(self, context):
        context.object["glacier_actor_target"] = ""
        context.object["glacier_actor_return"] = False
        return {"FINISHED"}


class GLACIER_OT_camera_fov(Operator):
    """Give the active camera the game's field of view (vertical, in degrees), which you can
    key, and which drives its focal length"""

    bl_idname = "glacier.camera_fov"
    bl_label = "Add Field of View"
    bl_options = {"UNDO"}

    def execute(self, context):
        import math

        from ..file_mjba.bl_animation import setup_fov

        camera = context.object
        setup_fov(camera, math.degrees(camera.data.angle_y))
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
        layout.operator(ExportNewSequence.bl_idname, text="Export New Sequence", icon="ADD")
        obj = context.object
        if obj is not None and obj.type == "ARMATURE":
            if "glacier_actor_target" in obj.keys():
                layout.prop(obj, '["glacier_actor_target"]', text="Actor Entity")
                if "glacier_actor_return" in obj.keys():
                    layout.prop(obj, '["glacier_actor_return"]', text="Return Afterwards")
            else:
                layout.operator(GLACIER_OT_actor_target.bl_idname, icon="LINKED")
        if obj is not None and obj.type == "CAMERA":
            if "glacier_fov" in obj.keys():
                layout.prop(obj, '["glacier_fov"]', text="Field of View (vertical)")
            else:
                layout.operator(GLACIER_OT_camera_fov.bl_idname, icon="CAMERA_DATA")
        layout.operator(GLACIER_OT_dress_actor.bl_idname, icon="MOD_ARMATURE")
        if "glacier_sequence" not in scene.keys():
            return
        info = json.loads(scene["glacier_sequence"])
        if len(scene.glacier_sequences) > 1:
            layout.label(text="Sequence in the timeline:")
            layout.template_list(
                "GLACIER_UL_sequences",
                "",
                scene,
                "glacier_sequences",
                scene,
                "glacier_sequence_index",
                rows=3,
            )
        layout.label(text=os.path.basename(info["path"]), icon="FILE")
        layout.label(text="%.2f fps, %d camera cuts" % (info["fps"], len(info["cuts"])))
        layout.operator(ExportSequence.bl_idname, text="Export Sequence", icon="EXPORT")
        layout.label(text="Camera cuts are markers with a camera", icon="INFO")
        layout.label(text="(Timeline: Marker > Bind Camera to Markers)")
        layout.label(text="Dress Actor: select a character, then an actor", icon="INFO")


classes = [
    SequenceMarker,
    SequenceState,
    GLACIER_UL_sequences,
    ImportSequence,
    ExportSequence,
    ExportNewSequence,
    GLACIER_OT_dress_actor,
    GLACIER_OT_actor_target,
    GLACIER_OT_camera_fov,
    GLACIER_PT_sequencePanel,
]


def menu_import(self, context):
    self.layout.operator(ImportSequence.bl_idname, text="Glacier Sequence (.entity.json)")


def menu_export(self, context):
    self.layout.operator(ExportSequence.bl_idname, text="Glacier Sequence (.entity.json)")
    self.layout.operator(ExportNewSequence.bl_idname, text="Glacier New Sequence (.entity.json)")


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.glacier_sequences = CollectionProperty(type=SequenceState)
    bpy.types.Scene.glacier_sequence_index = IntProperty(
        name="Sequence",
        description="The sequence in the timeline. The objects of the others are hidden",
        update=_index_changed,
        options=set(),
    )
    bpy.types.Scene.glacier_sequence_shown = IntProperty(default=-1)
    bpy.types.TOPBAR_MT_file_import.append(menu_import)
    bpy.types.TOPBAR_MT_file_export.append(menu_export)


def unregister():
    bpy.types.TOPBAR_MT_file_export.remove(menu_export)
    bpy.types.TOPBAR_MT_file_import.remove(menu_import)
    del bpy.types.Scene.glacier_sequence_shown
    del bpy.types.Scene.glacier_sequence_index
    del bpy.types.Scene.glacier_sequences
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
