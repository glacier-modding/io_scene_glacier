"""Makes Blender materials of the materials of an outfit's PRIMs, with what the outfit changes of them."""

import json

import bpy

from . import outfit
from ..glacier_meta import read_references

# The names that the game's character materials have for their textures, and words in the paths of others'
DIFFUSE, NORMAL, SPECULAR = "Texture2D_01", "Texture2DNormal_01", "Texture2D_03"
WORDS = {DIFFUSE: ("diffuse", "basecolor", "albedo"), NORMAL: ("normal",), SPECULAR: ("specular",)}
# The paint of a vehicle: a texture says what is painted, chrome, plastic and chassis, in its red, green, blue and alpha.
# Another has stripes of other paints. Each has a color and how bright that is
PARTS, STRIPES = "Texture2D_03", {"car": "Texture2D_04", "aircraft": "Texture2D_05"}
COATS = {
    "car": (("01", "05"), ("20", None), ("19", None), ("18", None), ("02", None), ("03", None), ("04", None)),
    "aircraft": (("15", "23"), ("01", "05"), ("13", "21"), ("14", "22"), ("02", "26"), ("03", "25"), ("04", "24")),
    "vehicle": (("01", "05"), ("10", "27"), None, None, ("02", None), ("03", None), ("04", None)),
}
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
        self.values, self.coats = values, None
        self.vehicle = None
        if {"LOD_SpecColor", "ConstantColorRGB_18_Value", "ConstantColorRGB_25_Value"} <= values.keys():
            self.vehicle = "car"
        elif {"BoxMap_01_Scale", "ConstantColorRGB_11_Value", "ConstantVector1D_20_Value"} <= values.keys():
            self.vehicle = "aircraft" if "ConstantColorRGB_15_Value" in values else "vehicle"
        if self.vehicle:
            named = {t["Name"][3:]: t.get("Texture Id") for t in binder.get("Texture", []) if t.get("Texture Id")}
            self.textures = {
                kind: outfit.runtime_id(named[name]) for kind, name in
                ((PARTS, PARTS), (NORMAL, NORMAL), ("stripes", STRIPES.get(self.vehicle))) if name in named
            }
            if PARTS not in self.textures:
                self.vehicle = None
        elif "vehicle_interior" in material_class:
            # Its textures are only normal maps and masks
            self.textures = {}
            self.tint = "ConstantColorRGB_01_Value"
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
        if self.vehicle:
            changed = {name: value(name) for name in values if value(name) is not None}
            self.coats = [self._coat({**self.values, **changed}, coat) for coat in COATS[self.vehicle]]
            return
        for name in WORDS:
            texture = outfit.runtime_id(value(name))
            if texture:
                self.textures[name] = texture
        self.color = _rgb(value(self.tint)) or self.color
        if isinstance(value(SATURATION), (int, float)):
            self.saturation = value(SATURATION)

    @staticmethod
    def _coat(values, coat):
        """The linear color of a coat of COATS, or None when the material doesn't have it"""
        color = _rgb(values.get("ConstantColorRGB_%s_Value" % coat[0])) if coat else None
        if color is None:
            return None
        brightness = values.get("ConstantVector1D_%s_Value" % coat[1], 1) if coat[1] else 1
        return tuple(_linear(c) * brightness for c in color)

    def key(self):
        coats = tuple(self.coats) if self.coats else None
        return self.name, tuple(sorted(self.textures.items())), self.color, self.saturation, coats


def _rgb(color):
    """The color of a property of an entity ("#ffffff") or of a material, or None"""
    if isinstance(color, str) and len(color) >= 7:
        return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return tuple(color)[:3] if isinstance(color, (list, tuple)) and len(color) >= 3 else None


def _linear(value):
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def _encoded(value):
    """The sRGB of a linear value"""
    return value * 12.92 if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055


def _mix_node(nodes, blend_type):
    """A node that mixes two colors, as (node, its first input, its second input, its output)"""
    if bpy.app.version >= (3, 4, 0):
        node = nodes.new("ShaderNodeMix")
        node.data_type = "RGBA"
        first, second, result = node.inputs[6], node.inputs[7], node.outputs[2]
    else:
        node = nodes.new("ShaderNodeMixRGB")
        first, second, result = node.inputs[1], node.inputs[2], node.outputs[0]
    node.blend_type = blend_type
    return node, first, second, result


def _mix(nodes, color):
    """A node that multiplies a color, as (node, its input, its output)"""
    node, first, second, result = _mix_node(nodes, "MULTIPLY")
    node.inputs[0].default_value = 1
    second.default_value = [_linear(c) for c in color] + [1]
    return node, first, result


def _paint(nodes, links, look, parts, stripes):
    """The color of the paint of a vehicle, where parts and stripes are its image nodes. Its dirt and wear aren't shown"""
    def split(image):
        if bpy.app.version >= (3, 3, 0):
            node = nodes.new("ShaderNodeSeparateColor")
        else:
            node = nodes.new("ShaderNodeSeparateRGB")
        node.location = (-220, image.location.y)
        links.new(image.outputs["Color"], node.inputs[0])
        return list(node.outputs)

    color = None
    x = 0

    def cover(coat, share):
        nonlocal color, x
        if coat is None:
            return
        node, first, second, result = _mix_node(nodes, "MIX")
        node.location = (x, 600)
        x += 180
        if color is None:
            first.default_value = (*look.coats[0], 1)
        else:
            links.new(color, first)
        second.default_value = (*coat, 1)
        links.new(share, node.inputs[0])
        color = result

    masks = split(parts) + [parts.outputs["Alpha"]]
    if look.vehicle == "vehicle":
        # What is painted less than half has the second paint
        less = nodes.new("ShaderNodeMath")
        less.operation = "LESS_THAN"
        less.inputs[1].default_value = 0.5
        less.location = (-20, 800)
        links.new(masks[0], less.inputs[0])
        cover(look.coats[1], less.outputs[0])
    elif stripes:
        for coat, share in zip(look.coats[1:4], split(stripes)):
            cover(coat, share)
    for coat, share in zip(look.coats[4:], masks[1:]):
        cover(coat, share)
    return color


def _make(look, textures):
    material = bpy.data.materials.new(look.name)
    if not material.node_tree:
        material.use_nodes = True
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    shader = nodes.new("ShaderNodeBsdfPrincipled")
    output.location, shader.location = (700, 0), (400, 0)
    if look.vehicle:
        output.location, shader.location = (1500, 0), (1200, 0)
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
        if kind in (NORMAL, SPECULAR) and not (look.vehicle and kind == PARTS):
            node.image.colorspace_settings.name = "Non-Color"
        return node

    diffuse = image(DIFFUSE, 350)
    parts = image(PARTS, 600) if look.vehicle else None
    if parts:
        color = _paint(nodes, links, look, parts, image("stripes", 900))
        if color:
            links.new(color, shader.inputs["Base Color"])
        shader.inputs["Roughness"].default_value = 0.35
        # Solid mode with texture colors shows the active image, which would be the mask, so it gets one of the paint
        solid = nodes.new("ShaderNodeTexImage")
        solid.label = "Color in Solid mode"
        solid.location = (-500, 1200)
        solid.image = bpy.data.images.new(look.name + " paint", 4, 4)
        color = [min(c, 1) for c in look.coats[0] or (1, 1, 1)]
        solid.image.generated_color = [_encoded(c) for c in color] + [1]
        material.diffuse_color = color + [1]
        nodes.active = solid
    elif diffuse:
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

    specular = None if look.vehicle else image(SPECULAR, 0)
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
