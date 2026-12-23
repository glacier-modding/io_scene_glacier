import json
import os
import uuid
import zlib

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import convert, examples, format, nodes

ADDON = __package__.rpartition(".")[0]

# The trees of HITMAN 3
GAME_TREES = (
    ("[assembly:/ai/behaviortrees/guard.aibt]", "NPCs", "That of all NPCs, which takes a while to open"),
    ("[assembly:/ai/behaviortrees/sniper_challenge.aibt]", "Sniper Challenge", "That of the NPCs of sniper maps"),
    ("[assembly:/ai/behaviortrees/sniper_challenge_dummy.aibt]", "Sniper Challenge Dummy", "One that does little"),
    (
        "[assembly:/ai/behaviortrees/custom/ambientlookathitman.aibt]",
        "Look at Hitman",
        "One that a scene gives to an NPC",
    ),
)
TREE_CLASS = "[modules:/zbehaviortreeentity.class]"
PROMOTER_CLASS = "[modules:/zbehaviorpromoterentity.class]"


def _known_path(resource):
    return next((path for path, _, _ in GAME_TREES if format.resource_id(path + ".pc_aibz") == resource), "")


def show(context, tree):
    """Shows a tree in a node editor, if there is one"""
    areas = [area for window in context.window_manager.windows for area in window.screen.areas]
    area = context.area if context.area in areas and context.area.type == "NODE_EDITOR" else None
    area = area or next((area for area in areas if area.type == "NODE_EDITOR"), None)
    if area is None:
        return False
    area.ui_type = nodes.TREE
    area.spaces.active.node_tree = tree
    return True


def new_node_tree(name, tree):
    target = bpy.data.node_groups.new(name, nodes.TREE)
    try:
        convert.to_nodes(tree, target)
    except format.AibtError:
        bpy.data.node_groups.remove(target)
        raise
    target.use_fake_user = True
    return target


def _finish(operator, context, target):
    if not show(context, target):
        operator.report({"INFO"}, "Open an AI Behavior Tree editor to see %s" % target.name)
    return {"FINISHED"}


def import_file(path):
    with open(path, "rb") as file:
        tree = format.read(file.read())
    resource = os.path.basename(path).split(".")[0].upper()
    ioi_path = _known_path(resource)
    name = ioi_path.rpartition("/")[2].partition(".")[0] or resource
    target = new_node_tree(name, tree)
    target.path, target.resource = ioi_path, resource
    return target


class AIBT_OT_new_tree(bpy.types.Operator):
    """Make a new behavior tree"""

    bl_idname = "aibt.new_tree"
    bl_label = "New Behavior Tree"
    bl_options = {"REGISTER", "UNDO"}

    example: EnumProperty(name="Start with", items=[(k, n, d) for k, (n, d, _) in examples.EXAMPLES.items()])

    def execute(self, context):
        name, _, make = examples.EXAMPLES[self.example]
        target = new_node_tree(name, make())
        target.path = {"EMPTY": "new_tree", "DOG": "dog", "PARTNER": "partner"}[self.example]
        return _finish(self, context, target)


class ImportAIBT(bpy.types.Operator, ImportHelper):
    """Import a behavior tree of HITMAN 3"""

    bl_idname = "import_scene.glacier_aibt"
    bl_label = "Import AIBZ"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".AIBZ"

    filter_glob: StringProperty(default="*.AIBZ", options={"HIDDEN"})

    def execute(self, context):
        try:
            return _finish(self, context, import_file(self.filepath))
        except (format.AibtError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}


class AIBT_OT_import_game(bpy.types.Operator):
    """Import a behavior tree from the game that is set in the preferences of the add-on"""

    bl_idname = "aibt.import_game"
    bl_label = "Import from the Game"
    bl_options = {"REGISTER", "UNDO"}

    tree: EnumProperty(name="Tree", items=GAME_TREES)

    def execute(self, context):
        from ..file_outfit import rpkg
        from ..file_outfit.outfit import OutfitError

        runtime, cli, _ = context.preferences.addons[ADDON].preferences.paths()
        output = bpy.utils.user_resource("DATAFILES", path="io_scene_glacier", create=True)
        resource = format.resource_id(self.tree + ".pc_aibz")
        try:
            path = (
                rpkg.Extractor(cli, runtime, output, os.path.join(output, "")).behavior_trees([resource]).get(resource)
            )
            if path is None:
                self.report({"ERROR"}, "The game has no such behavior tree. Only those of HITMAN 3 are supported")
                return {"CANCELLED"}
            return _finish(self, context, import_file(path))
        except (format.AibtError, OutfitError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}


def _shown(context):
    """The tree to export: the one that is edited, else that of the first node editor with one, else the only one"""
    tree = nodes.edited(context)
    if tree is None and context.window_manager is not None:
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                found = getattr(area.spaces.active, "node_tree", None) if area.type == "NODE_EDITOR" else None
                if found is not None and found.bl_idname == nodes.TREE:
                    return found
    trees = [group for group in bpy.data.node_groups if group.bl_idname == nodes.TREE]
    return tree or (trees[0] if len(trees) == 1 else None)


class ExportAIBT(bpy.types.Operator, ExportHelper):
    """Export the behavior tree of the node editor"""

    bl_idname = "export_scene.glacier_aibt"
    bl_label = "Export AIBZ"
    filename_ext = ".AIBZ"

    filter_glob: StringProperty(default="*.AIBZ", options={"HIDDEN"})

    entity: BoolProperty(
        name="Entity for Scenes",
        description="Also write the entity type (AIBX) and blueprint (AIBB) that a scene uses the tree with. "
        "Needs the tree to have a path",
        default=True,
    )

    @classmethod
    def poll(cls, context):
        return _shown(context) is not None

    def invoke(self, context, event):
        tree = _shown(context)
        path = tree.ioi_path()
        resource = format.resource_id(path + ".pc_aibz") if path else tree.resource
        # Not a tree that replaces one of the game, as that isn't in a scene
        self.entity = bool(path) and (path not in [p for p, _, _ in GAME_TREES] or "/custom/" in path)
        self.filepath = os.path.join(os.path.dirname(self.filepath), (resource or tree.name) + ".AIBZ")
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        from ..glacier_meta import FLAG_INSTALL_DEPENDENCY, resource_hash, write_meta

        source = _shown(context)
        path = source.ioi_path()
        error, count = nodes.check(source)
        if error:
            self.report({"ERROR"}, error)
            return {"CANCELLED"}
        if self.entity and not path:
            self.report({"ERROR"}, "Set the path of the tree in the sidebar, or turn off Entity for Scenes")
            return {"CANCELLED"}
        try:
            tree, _ = convert.from_nodes(source)
            files = [(self.filepath, format.write(tree), "AIBZ", ())]
            if self.entity:
                folder = os.path.dirname(self.filepath)
                compiled = resource_hash(self.filepath) or format.resource_id(path + ".pc_aibz")
                blueprint = format.resource_id(path + ".pc_entityblueprint")
                entity = format.resource_id(path + ".pc_entitytype")
                files += [
                    (
                        os.path.join(folder, blueprint + ".AIBB"),
                        format.write_blueprint(tree.references),
                        "AIBB",
                        (format.resource_id(TREE_CLASS + ".pc_entityblueprint"), compiled),
                    ),
                    (
                        os.path.join(folder, entity + ".AIBX"),
                        b"",
                        "AIBX",
                        (format.resource_id(TREE_CLASS + ".pc_entitytype"), blueprint),
                    ),
                ]
            for file_path, data, kind, references in files:
                with open(file_path, "wb") as file:
                    file.write(data)
                write_meta(file_path, kind, [(r, FLAG_INSTALL_DEPENDENCY) for r in references])
        except (format.AibtError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        if resource_hash(self.filepath) is None:
            self.report({"WARNING"}, "The file is not named by a hash, so it has no .meta.json")
        elif count:
            self.report({"WARNING"}, "Exported, with %d things to look at in the marked nodes" % count)
        else:
            self.report({"INFO"}, "Exported " + ", ".join(os.path.basename(name) for name, _, _, _ in files))
        return {"FINISHED"}


class AIBT_OT_copy_entities(nodes.TreeOperator, bpy.types.Operator):
    """
    Copy the entities that give the tree to an NPC, for the entity JSON of a scene. The tree starts when the Promote pin
    of the promoter is triggered. Set the null values to the IDs of the NPC, and of the entities that the tree uses
    """

    bl_idname = "aibt.copy_entities"
    bl_label = "Copy Entities for a Scene"

    def execute(self, context):
        source = nodes.edited(context)
        path = source.ioi_path()
        if not path:
            self.report({"ERROR"}, "Set the path of the tree in the sidebar first")
            return {"CANCELLED"}
        try:
            tree, _ = convert.from_nodes(source)
        except format.AibtError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        context.window_manager.clipboard = json.dumps(
            entities(path, source.name, source.match, tree.references), indent=2
        )
        self.report({"INFO"}, "Copied the entities of %s" % source.name)
        return {"FINISHED"}


def entities(path, name, match, references):
    def reference(value):
        return {"type": "SEntityTemplateReference", "value": value, "postInit": True}

    behavior, promoter = ("%016x" % (0xABCD << 48 | uuid.uuid4().int & 0xFFFFFFFFFFFF) for _ in range(2))
    # The names of these properties aren't known to QuickEntity, but their hashes work as well
    properties = {str(zlib.crc32(("ref_" + name).encode("utf-8"))): reference(None) for name in references}
    return {
        behavior: {
            "parent": None,
            "name": name + " Behavior",
            "factory": path + ".pc_entitytype",
            "blueprint": path + ".pc_entityblueprint",
            "properties": {
                "m_sMatch": {"type": "ZString", "value": match},
                "m_conditions": {"type": "TArray<SEntityTemplateReference>", "value": []},
                **properties,
            },
        },
        promoter: {
            "parent": None,
            "name": name + " Promoter",
            "factory": PROMOTER_CLASS + ".pc_entitytype",
            "blueprint": PROMOTER_CLASS + ".pc_entityblueprint",
            "properties": {"m_pActor": reference(None), "m_pBehavior": reference(behavior)},
        },
    }


classes = [AIBT_OT_new_tree, ImportAIBT, AIBT_OT_import_game, ExportAIBT, AIBT_OT_copy_entities]


def menu_func_import(self, context):
    self.layout.operator(ImportAIBT.bl_idname, text="Glacier Behavior Tree (.aibz)")


def menu_func_export(self, context):
    self.layout.operator(ExportAIBT.bl_idname, text="Glacier Behavior Tree (.aibz)")


def register():
    nodes.register()
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file_import.append(menu_func_import)
    bpy.types.TOPBAR_MT_file_export.append(menu_func_export)


def unregister():
    bpy.types.TOPBAR_MT_file_export.remove(menu_func_export)
    bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    nodes.unregister()
