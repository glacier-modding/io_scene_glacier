"""Imports the meshes of an outfit onto one armature."""

import math
import os

import bpy
from mathutils import Matrix, Quaternion

from . import outfit
from ..file_borg import bl_import_borg
from ..file_prim import bl_import_prim, bl_utils_prim
from ..file_prim.bl_export_prim import PART_ORIGIN
from ..file_sequence.bl_sequence import smatrix

# The axes of a bone in the game, from those of bl_import_borg's bind matrices
GAME_BONE = Matrix.Rotation(math.radians(90), 4, "X")


def read(extractor, path, character, number):
    """The outfits of an entity JSON, as (name, parts, ID of the bone rig)"""
    templates = {}
    start = outfit.Template.load(path)

    def complete(result):
        """Runs @p result with a reader until all the templates it needs are known"""
        while True:
            reader = outfit.Reader(templates)
            value = result(reader)
            if not reader.missing:
                return value
            files = extractor.templates(sorted(reader.missing))
            for template_id in reader.missing:
                templates[template_id] = outfit.Template.load(files[template_id]) if template_id in files else None

    variations = complete(lambda reader: reader.variations(start))
    if not variations:
        outfits = [start]
    else:
        chosen = outfit.choose(variations, character, number)
        if not chosen:
            raise outfit.OutfitError(
                "It has no outfit for that character, only for: %s" % ", ".join(sorted({v.character for v in variations}))
            )
        ids = [outfit.runtime_id(v.resource) for v in chosen]
        files = extractor.templates([i for i in ids if i not in templates])
        for template_id, file in files.items():
            templates[template_id] = outfit.Template.load(file)
        outfits = [templates[i] for i in ids if templates.get(i)]
    return [(o.name(), *complete(lambda reader, o=o: reader.parts(o))) for o in outfits]


def _placement(steps, armature):
    """The last bone that steps go through, and the matrix they place a part at"""
    # The case of the names in outfits differs from that in bone rigs
    bones = {bone.name.lower(): bone for bone in armature.data.bones} if armature else {}
    bone_name, matrix = "", Matrix()
    for kind, value in steps:
        if kind == "TRANSFORM":
            scale = value.get("scale") or {}
            matrix = matrix @ smatrix(value) @ Matrix.Diagonal([scale.get(axis, 1) for axis in "xyz"]).to_4x4()
            continue
        bone = bones.get(value.lower())
        if bone is None:
            continue
        # A bone attachment is placed from the bone, not from the parent
        bind = Quaternion(bone["glacier_bind"]).to_matrix().to_4x4()
        bone_name, matrix = bone.name, bone.matrix_local @ bind @ GAME_BONE
    return bone_name, matrix


def _import_part(operator, context, part, path, armature, rig_path, is_only_high):
    # Collections are exported to files of their name
    collection = bpy.data.collections.new(os.path.basename(path).split(".")[0].upper())
    is_rigged = armature is not None and bl_utils_prim.is_weighted(path)
    meshes = bl_import_prim.load_prim(operator, context, collection, path, is_rigged, rig_path)

    origin = bpy.data.objects.new(part.name, None)
    origin.empty_display_size = 0.05
    origin[PART_ORIGIN] = True
    collection.objects.link(origin)
    for obj in meshes:
        obj.data.polygons.foreach_set("use_smooth", [True] * len(obj.data.polygons))
        obj.parent = origin
        collection.objects.link(obj)
        if is_rigged:
            obj.modifiers.new(name="Glacier Bonerig", type="ARMATURE").object = armature
    return collection, origin, meshes, [
        obj for obj in meshes
        if is_only_high and (not obj.data.prim_properties.lod[0] or obj.data.prim_properties.imported_cloth_particles)
    ]


def import_outfit(operator, context, name, parts, rig_id, files, is_only_high, offset=0):
    """
    Imports an outfit @p offset metres to the side, to have several beside each other. Returns the names of what could
    not be imported, and the (part, meshes) pairs of what was
    """
    failed, imported = [], []
    top = bpy.data.collections.new(name)
    context.scene.collection.children.link(top)
    armature, rig_path = None, files.get(rig_id, "")
    if rig_path:
        data = bl_import_borg.load_borg(operator, context, rig_path)
        armature = bpy.data.objects.new(name, data)
        armature.location.x = offset
        top.objects.link(armature)
        if outfit.BIPED_RIG in files:
            armature["glacier_mrtr"] = os.path.abspath(files[outfit.BIPED_RIG])
    else:
        failed.append("the bone rig")

    for part in parts:
        if part.prim not in files:
            failed.append("%s (%s)" % (part.name, part.prim))
            continue
        try:
            collection, origin, meshes, hidden = _import_part(
                operator, context, part, files[part.prim], armature, rig_path, is_only_high
            )
        except Exception as error:  # one broken file should not keep the other parts from being imported
            print("Could not import %s: %r" % (files[part.prim], error))
            failed.append("%s (%s)" % (part.name, part.prim))
            continue
        top.children.link(collection)
        imported.append((part, meshes))
        bone, matrix = _placement(part.placement, armature)
        if armature:
            origin.parent = armature
            if bone:
                origin.parent_type, origin.parent_bone = "BONE", bone
        context.view_layer.update()
        origin.matrix_world = Matrix.Translation((offset, 0, 0)) @ matrix
        for obj in hidden:
            obj.hide_set(True)
    context.view_layer.update()
    if armature:
        # The panels in the sidebar are about the active armature
        for obj in list(context.selected_objects):
            obj.select_set(False)
        armature.select_set(True)
        context.view_layer.objects.active = armature
    return failed, imported
