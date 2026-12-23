import bpy
from bpy.props import (
    BoolProperty,
    EnumProperty,
    FloatVectorProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import Operator, Panel, PropertyGroup

from . import link, shapes


def _is_linked(context):
    return context.object is not None and context.object.glacier_link.entity_id != ""


class GlacierLink(PropertyGroup):
    """The entity in the game that an object is linked to"""

    def space_update(self, context):
        if self.entity_id:
            link.pull(self.id_data)

    entity_id: StringProperty(name="Entity ID")
    tblu: StringProperty(name="Blueprint")
    name: StringProperty(name="Entity")
    is_outfit_part: BoolProperty(name="Is Outfit Part")
    mesh: StringProperty(name="Mesh", description="The hash of the PRIM of the outfit part")
    center: FloatVectorProperty(name="Center", size=3)
    space: EnumProperty(
        name="Space",
        description="What the location of the object in Blender is relative to in the game",
        items=[
            ("WORLD", "World", "The origin of the scene, for things that stand in it"),
            ("PARENT", "Parent", "The entity's parent, for things that move with it, such as "
                                 "the bone of a character that a hat or a radio is attached to"),
        ],
        update=space_update,
    )


class ConnectEditor(Operator):
    """Connect to ZHMModSDK's Editor mod in the running game"""

    bl_idname = "glacier.editor_connect"
    bl_label = "Connect"

    def execute(self, context):
        link.connect()
        return {"FINISHED"}


class DisconnectEditor(Operator):
    """Close the connection to the Editor mod"""

    bl_idname = "glacier.editor_disconnect"
    bl_label = "Disconnect"

    def execute(self, context):
        link.disconnect()
        return {"FINISHED"}


class LinkEntity(Operator):
    """Link the selected objects to the entity that is selected in the game, and move them to where it is.
    Several objects, such as those of one PRIM, get an empty as their parent, which is linked"""

    bl_idname = "glacier.editor_link"
    bl_label = "Link to Selected Entity"
    bl_options = {"UNDO"}

    @classmethod
    def poll(cls, context):
        return link.selected is not None and len(context.selected_objects) > 0

    def execute(self, context):
        details = link.selected
        selection = set(context.selected_objects)
        roots = [obj for obj in context.selected_objects if obj.parent not in selection]
        root = roots[0]
        if len(roots) > 1:
            root = bpy.data.objects.new(details.get("name") or details["id"], None)
            roots[0].users_collection[0].objects.link(root)
            for obj in roots:
                matrix = obj.matrix_world.copy()
                obj.parent = root
                obj.matrix_world = matrix
            for obj in context.selected_objects:
                obj.select_set(False)
            root.select_set(True)
        context.view_layer.objects.active = root

        entity = details["id"], details.get("tblu", "")
        for obj in bpy.data.objects:
            if obj != root and link.key_of(obj.glacier_link) == entity:
                link.unlink(obj)
        link.link(root, details)
        return {"FINISHED"}


class LinkedOperator:
    bl_options = {"UNDO"}

    @classmethod
    def poll(cls, context):
        return _is_linked(context)


class UnlinkEntity(LinkedOperator, Operator):
    """Stop moving the active object with its entity in the game"""

    bl_idname = "glacier.editor_unlink"
    bl_label = "Unlink"

    def execute(self, context):
        link.unlink(context.object)
        return {"FINISHED"}


class ConnectedOperator(LinkedOperator):
    @classmethod
    def poll(cls, context):
        return _is_linked(context) and link.is_connected()


class SelectEntity(ConnectedOperator, Operator):
    """Select the entity of the active object in the game"""

    bl_idname = "glacier.editor_select"
    bl_label = "Select in Game"

    def execute(self, context):
        link.select(context.object)
        return {"FINISHED"}


class PushTransform(ConnectedOperator, Operator):
    """Move the entity in the game to where the active object is, and give an outfit part the shape of its meshes,
    such as after the game was restarted"""

    bl_idname = "glacier.editor_push"
    bl_label = "Send to Game"

    def execute(self, context):
        link.push(context.object)
        link.push_shape(context.object, is_forced=True)
        return {"FINISHED"}


class PullTransform(ConnectedOperator, Operator):
    """Move the active object to where its entity is in the game"""

    bl_idname = "glacier.editor_pull"
    bl_label = "Get from Game"

    def execute(self, context):
        link.pull(context.object)
        return {"FINISHED"}


class CopyMeshHash(Operator):
    """Copy the hash of the outfit part's PRIM, to find it in GlacierKit or RPKG Tool"""

    bl_idname = "glacier.editor_copy_mesh"
    bl_label = "Copy PRIM Hash"

    mesh: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        context.window_manager.clipboard = self.mesh
        self.report({"INFO"}, "Copied %s" % self.mesh)
        return {"FINISHED"}


class GLACIER_PT_editorPanel(Panel):
    bl_idname = "GLACIER_PT_editorPanel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Glacier"
    bl_label = "Editor Connection"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        if link.is_connected():
            layout.operator(DisconnectEditor.bl_idname, icon="UNLINKED")
        elif link.is_connecting():
            layout.label(text="Connecting...")
        else:
            layout.operator(ConnectEditor.bl_idname, icon="LINKED")
        if link.error:
            layout.label(text=link.error, icon="ERROR")

        if link.is_connected():
            self.draw_selected(layout.box(), link.selected)
        if _is_linked(context):
            self.draw_linked(layout.box(), context.object.glacier_link)

    def draw_selected(self, layout, details):
        if details is None:
            layout.label(text="Select an entity in the game", icon="INFO")
            return
        layout.label(text="In game: %s" % (details.get("name") or details["id"]))
        if "outfitPart" in details:
            self.draw_mesh(layout, details["outfitPart"]["mesh"])
        layout.operator(LinkEntity.bl_idname)

    def draw_linked(self, layout, settings):
        layout.label(text="Linked to: %s" % settings.name, icon="LINKED")
        if settings.is_outfit_part:
            self.draw_mesh(layout, settings.mesh)
            if not any(shapes.is_from(obj, settings.mesh) for obj in shapes.meshes_of(context.object).values()):
                layout.label(text="Import this PRIM to reshape it", icon="INFO")
            layout.label(text="Export the PRIM to keep the change", icon="INFO")
        else:
            layout.row().prop(settings, "space", expand=True)
        row = layout.row(align=True)
        row.operator(PullTransform.bl_idname)
        row.operator(PushTransform.bl_idname)
        row = layout.row(align=True)
        row.operator(SelectEntity.bl_idname)
        row.operator(UnlinkEntity.bl_idname)

    def draw_mesh(self, layout, mesh):
        row = layout.row()
        row.label(text="PRIM: %s" % mesh)
        row.operator(CopyMeshHash.bl_idname, text="", icon="COPYDOWN").mesh = mesh


classes = [
    GlacierLink,
    ConnectEditor,
    DisconnectEditor,
    LinkEntity,
    UnlinkEntity,
    SelectEntity,
    PushTransform,
    PullTransform,
    CopyMeshHash,
    GLACIER_PT_editorPanel,
]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.glacier_link = PointerProperty(type=GlacierLink)


def unregister():
    link.disconnect()
    del bpy.types.Object.glacier_link
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
