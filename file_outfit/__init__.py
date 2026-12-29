import os

import bpy
from bpy.props import BoolProperty, EnumProperty, IntProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

ADDON = __package__.rpartition(".")[0]
# Metres between the outfits of a kit
OUTFIT_SPACING = 1.5
DOWNLOADS = {
    "rpkg-cli": "https://github.com/glacier-modding/RPKG-Tool/releases/latest",
    "HMTextureTools": "https://github.com/AnthonyFuller/TonyTools/releases/latest",
}


class GlacierPreferences(bpy.types.AddonPreferences):
    bl_idname = ADDON

    runtime: StringProperty(
        name="Runtime Folder",
        description="The Runtime folder of the HITMAN game to import outfits and behavior trees from. "
        "Leave empty to use the game that is installed with Steam",
        subtype="DIR_PATH",
    )
    rpkg_cli: StringProperty(
        name="rpkg-cli",
        description="Path to rpkg-cli.exe, the command line version of RPKG Tool. "
        "Leave empty to use the one in the folder of the game or in a folder in that",
        subtype="FILE_PATH",
    )

    texture_tool: StringProperty(
        name="HMTextureTools",
        description="Path to HMTextureTools.exe, for the textures of outfits. "
        "Leave empty to use the one beside rpkg-cli, in the folder of the game or in a folder in that",
        subtype="FILE_PATH",
    )

    def paths(self):
        """The Runtime folder, rpkg-cli and HMTextureTools to use, "" for what isn't found"""
        from . import rpkg

        runtime = bpy.path.abspath(self.runtime) if self.runtime else rpkg.find_runtime()
        cli = bpy.path.abspath(self.rpkg_cli) if self.rpkg_cli else rpkg.find_tool(runtime, rpkg.CLI)
        tool = bpy.path.abspath(self.texture_tool) if self.texture_tool else ""
        return runtime, cli, tool or rpkg.find_tool(runtime, rpkg.TEXTURE_TOOL, cli)

    def draw(self, context):
        layout = self.layout
        layout.label(text="To import outfits:")
        layout.prop(self, "runtime")
        layout.prop(self, "rpkg_cli")
        layout.prop(self, "texture_tool")
        for label, path in zip(("Runtime folder", "rpkg-cli", "HMTextureTools"), self.paths()):
            exists = os.path.exists(path)
            layout.label(text="Using " + path if exists else label + " not found", icon="CHECKMARK" if exists else "ERROR")
            if not exists and label in DOWNLOADS:
                layout.operator("wm.url_open", text="Download " + label, icon="URL").url = DOWNLOADS[label]


def extractor(context, path):
    """What gets files of the game for the entity JSON at path, as the preferences of the add-on say"""
    from . import rpkg

    addon = context.preferences.addons.get(ADDON)
    if addon is not None:
        runtime, cli, texture_tool = addon.preferences.paths()
    else:
        runtime = rpkg.find_runtime()
        cli = rpkg.find_tool(runtime, rpkg.CLI)
        texture_tool = rpkg.find_tool(runtime, rpkg.TEXTURE_TOOL, cli)
    output = bpy.utils.user_resource("DATAFILES", path="io_scene_glacier", create=True)
    return rpkg.Extractor(cli, runtime, output, path, texture_tool)


class ImportOutfit(bpy.types.Operator, ImportHelper):
    """Import all the meshes of an outfit, from its entity JSON"""

    bl_idname = "import_scene.glacier_outfit"
    bl_label = "Import Outfit"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".json"

    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    character: EnumProperty(
        name="Character",
        description="Whose outfit to import, of an outfit kit or a wardrobe (CHARSET). An outfit itself has only one",
        items=[
            ("AUTO", "Automatic", "That of NPCs, or of Agent 47 when there is none"),
            ("ACTOR", "NPC", "The outfit as NPCs wear it"),
            ("HERO", "Agent 47", "The outfit as Agent 47 wears it"),
            ("NUDE", "Without Clothes", "What an NPC is left in when 47 takes the outfit"),
        ],
        default="AUTO",
    )
    variation: IntProperty(
        name="Variation", description="Which variation to import, of an outfit kit or a wardrobe", default=0, min=0
    )
    textures: BoolProperty(
        name="Textures",
        description="Give the meshes materials with the game's textures, and the colors that the outfit gives them",
        default=True,
    )
    only_high: BoolProperty(
        name="Show Only High Detail",
        description="Hide the meshes of the lower levels of detail, and the cages of cloth",
        default=True,
    )

    def execute(self, context):
        from . import bl_import_outfit, bl_materials, outfit

        failed, imported, count = [], [], 0
        context.window_manager.progress_begin(0, 4)
        try:
            game = extractor(context, self.filepath)
            outfits = bl_import_outfit.read(game, self.filepath, self.character, self.variation)
            context.window_manager.progress_update(1)
            if not any(parts for _, parts, _ in outfits):
                raise outfit.OutfitError("No meshes of an outfit were found in " + os.path.basename(self.filepath))
            ids = {part.prim for _, parts, _ in outfits for part in parts} | {rig for _, _, rig in outfits if rig}
            files = game.resources(sorted(ids | {outfit.BIPED_RIG}))
            context.window_manager.progress_update(2)
            for i, (name, parts, rig) in enumerate(outfits):
                missing, meshes = bl_import_outfit.import_outfit(
                    self, context, name, parts, rig, files, self.only_high, i * OUTFIT_SPACING
                )
                failed += missing
                imported += meshes
                count += len(parts)
            context.window_manager.progress_update(3)
            if self.textures and not os.path.isfile(game.texture_tool):
                failed.append("the textures, as HMTextureTools.exe is not set in the preferences of the add-on")
            elif self.textures:
                missing = bl_materials.load(game, imported, files)
                if missing:
                    failed.append("%d textures" % missing)
        except (outfit.OutfitError, OSError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        finally:
            context.window_manager.progress_end()
        if failed:
            self.report({"WARNING"}, "Could not import " + ", ".join(failed))
        else:
            self.report({"INFO"}, "Imported %d parts" % count)
        return {"FINISHED"}


classes = [GlacierPreferences, ImportOutfit]


def menu_func_import(self, context):
    self.layout.operator(ImportOutfit.bl_idname, text="Glacier Outfit (.entity.json)")


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file_import.append(menu_func_import)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
