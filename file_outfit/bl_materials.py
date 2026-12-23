"""Makes Blender materials of the materials of an outfit's PRIMs, with what the outfit changes of them."""

import json

import bpy

from . import outfit
from ..glacier_meta import read_references

# The names that the game's character materials have for their textures, and words in the paths of others'
DIFFUSE, NORMAL, SPECULAR = "Texture2D_01", "Texture2DNormal_01", "Texture2D_03"
WORDS = {DIFFUSE: ("diffuse", "basecolor", "albedo"), NORMAL: ("normal",), SPECULAR: ("specular",)}
SATURATION = "Diffuse_Saturation_01_Value"
# The names of the tint of the texture, by a word in the name of the material's class. Others use the last
TINTS = (("hair", "ConstantColorRGB_02_Value"), ("anisotropic", "ConstantColorRGB_02_Value"),
         ("skin", "ConstantColorRGB_01_Value"), ("glass", "Diffuse_Tint_Value"), ("", "Diffuse_Color_01_Value"))
SEE_THROUGH = ("TRANS_LIT", "TRANSALL", "TRANS_EMISSIVE", "TRANSADD_EMISSIVE", "DISCARD", "DECAL", "DECAL_ALL",
               "DECAL_EMISSIVE", "LM_HAIR")


class Look:
    """What is shown of a material: the IDs of its textures, its tint and saturation, and whether its alpha counts"""

    def __init__(self, path):
        with open(path, encoding="utf-8-sig") as file:
            data = json.load(file)
        instance = data["Material"]["Instance"][0]
        binder = (instance.get("Binder") or [{}])[0]
        self.name = instance.get("Name", "").rpartition(".mi")[0] or instance.get("Name", "")
        self.textures, others = {}, {}
        for texture in binder.get("Texture", []):
            name, resource = texture["Name"], texture.get("Texture Id")
            name = name[3:] if name.startswith("map") else name
            if resource and texture.get("Enabled", 1):
                (self.textures if name in WORDS else others)[name] = resource
        for kind, words in WORDS.items():
            for resource in others.values():
                if kind not in self.textures and any(word in resource.lower() for word in words):
                    self.textures[kind] = resource
        self.textures = {name: outfit.runtime_id(resource) for name, resource in self.textures.items()}
        values = {v["Name"]: v.get("Value") for kind in ("Color", "Float Value") for v in binder.get(kind, [])}
        material_class = data.get("MATE", "").lower().rpartition("/materialclasses/")[2]
        self.tint = next(name for word, name in TINTS if word in material_class)
        self.is_glass = "glass" in material_class
        self.color = tuple(values.get(self.tint) or (1, 1, 1))[:3]
        self.saturation = values.get(SATURATION, 1)
        state = (binder.get("Render State") or [{}])[0]
        flags = data.get("Flags", {}).get("Instance", {})
        self.has_alpha = bool(
            state.get("Alpha Test Enabled") or state.get("Blend Enabled") or any(flags.get(f) for f in SEE_THROUGH)
        )

    def change(self, values):
        """Sets what the entity of the material in an outfit sets"""
        def value(name):
            return None if values.get(name + "_enab") is False else values.get(name)

        self.own_textures = dict(self.textures)
        for name in WORDS:
            texture = outfit.runtime_id(value(name))
            if texture:
                self.textures[name] = texture
        color = value(self.tint)
        if isinstance(color, str) and len(color) >= 7:
            self.color = tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
        if isinstance(value(SATURATION), (int, float)):
            self.saturation = value(SATURATION)

    def key(self):
        return self.name, tuple(sorted(self.textures.items())), self.color, self.saturation


def _linear(value):
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def _mix(nodes, color):
    """A node that multiplies a color, as (node, its input, its output)"""
    if bpy.app.version >= (3, 4, 0):
        node = nodes.new("ShaderNodeMix")
        node.data_type = "RGBA"
        first, second, result = node.inputs[6], node.inputs[7], node.outputs[2]
    else:
        node = nodes.new("ShaderNodeMixRGB")
        first, second, result = node.inputs[1], node.inputs[2], node.outputs[0]
    node.blend_type = "MULTIPLY"
    node.inputs[0].default_value = 1
    second.default_value = [_linear(c) for c in color] + [1]
    return node, first, result


def _make(look, textures):
    material = bpy.data.materials.new(look.name)
    if not material.node_tree:
        material.use_nodes = True
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    shader = nodes.new("ShaderNodeBsdfPrincipled")
    output.location, shader.location = (700, 0), (400, 0)
    links.new(shader.outputs["BSDF"], output.inputs["Surface"])

    def image(kind, y):
        path = textures.get(look.textures.get(kind))
        if not path:
            return None
        node = nodes.new("ShaderNodeTexImage")
        node.location = (-500, y)
        node.image = bpy.data.images.load(path, check_existing=True)
        # The alpha of a texture is often not its transparency, so it must not darken the color
        node.image.alpha_mode = "CHANNEL_PACKED"
        if kind != DIFFUSE:
            node.image.colorspace_settings.name = "Non-Color"
        return node

    diffuse = image(DIFFUSE, 350)
    if diffuse:
        color = diffuse.outputs["Color"]
        if look.saturation != 1:
            node = nodes.new("ShaderNodeHueSaturation")
            node.location = (-180, 350)
            node.inputs["Saturation"].default_value = look.saturation
            links.new(color, node.inputs["Color"])
            color = node.outputs["Color"]
        if min(look.color) < 1:
            node, tinted, result = _mix(nodes, look.color)
            node.location = (50, 350)
            links.new(color, tinted)
            color = result
        links.new(color, shader.inputs["Base Color"])
        if look.is_glass:
            # The texture is what the glass lets through, so it is as solid as that is dark
            opacity = nodes.new("ShaderNodeMapRange")
            opacity.location = (220, 200)
            opacity.inputs["To Min"].default_value, opacity.inputs["To Max"].default_value = 1, 0.15
            links.new(color, opacity.inputs["Value"])
            links.new(opacity.outputs["Result"], shader.inputs["Alpha"])
        elif look.has_alpha:
            links.new(diffuse.outputs["Alpha"], shader.inputs["Alpha"])
    else:
        shader.inputs["Base Color"].default_value = [_linear(c) for c in look.color] + [1]

    specular = image(SPECULAR, 0)
    if specular:
        # Its alpha is how glossy the surface is
        invert = nodes.new("ShaderNodeInvert")
        invert.location = (50, 0)
        links.new(specular.outputs["Alpha"], invert.inputs["Color"])
        links.new(invert.outputs["Color"], shader.inputs["Roughness"])
        if bpy.app.version >= (4, 0, 0):
            links.new(specular.outputs["Color"], shader.inputs["Specular Tint"])
        else:
            links.new(specular.outputs["Color"], shader.inputs["Specular"])

    normal = image(NORMAL, -350)
    if normal:
        node = nodes.new("ShaderNodeNormalMap")
        node.location = (50, -350)
        links.new(normal.outputs["Color"], node.inputs["Color"])
        links.new(node.outputs["Normal"], shader.inputs["Normal"])

    if look.has_alpha or look.is_glass:
        # Of the renderer before Blender 4.2. The later one has this as its default
        for name in ("blend_method", "shadow_method"):
            if hasattr(material, name):
                setattr(material, name, "HASHED")
    # Clicking a mesh in Solid mode with texture colors shows the active image
    if diffuse:
        nodes.active = diffuse
    return material


def load(extractor, imported, files):
    """Gives the meshes of (part, meshes) pairs their materials. Returns how many textures could not be had"""
    used = []
    for part, meshes in imported:
        # A mesh has the index of its material among what its PRIM references
        references = [outfit.runtime_id(r) for r in read_references(files[part.prim])]
        for obj in meshes:
            index = obj.data.prim_properties.material_id
            if 0 <= index < len(references):
                used.append((obj, references[index], part.materials.get(references[index], {})))
    jsons = extractor.materials(sorted({material for _, material, _ in used}))
    looks = []
    for obj, material, changes in used:
        if material in jsons:
            look = Look(jsons[material])
            look.change(changes)
            looks.append((obj, look))
    wanted = {texture for _, look in looks for texture in look.textures.values()}
    textures = extractor.textures(sorted(wanted))
    # Some templates of the game name textures that it doesn't have. The material's own are used for those
    lost = [(look, kind) for _, look in looks for kind, texture in look.textures.items() if texture not in textures]
    own = {look.own_textures[kind] for look, kind in lost if kind in look.own_textures}
    textures.update(extractor.textures(sorted(own - textures.keys())))
    for look, kind in lost:
        look.textures[kind] = look.own_textures.get(kind, look.textures[kind])
    missing = {texture for _, look in looks for texture in look.textures.values()} - textures.keys()
    made = {}
    for obj, look in looks:
        if look.key() not in made:
            made[look.key()] = _make(look, textures)
        obj.data.materials.clear()
        obj.data.materials.append(made[look.key()])
    return len(missing)
