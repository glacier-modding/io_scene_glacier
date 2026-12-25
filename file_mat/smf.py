"""
Converts materials to the JSONs of Simple Mod Framework 3 and GlacierKit 2: a .material.json for the material instance
(MATI), and a .material.entity.json for its entity (MATT and MATB), which used to be one file. The names are those of
glacier-formats, and the conversion is the one that the framework upgrades older mods with.
"""

CLASS_FLAGS = {
    "REFLECTION2D": "reflection2D",
    "REFRACTION2D": "refraction2D",
    "LIGHTING": "lighting",
    "EMISSIVE": "emissive",
    "DISCARD": "discard",
    "LM_SKIN": "lmSkin",
    "PRIMCLASS_STANDARD": "primStandard",
    "PRIMCLASS_LINKED": "primLinked",
    "PRIMCLASS_WEIGHTED": "primWeighted",
    "DOFOVERRIDE": "dofOverride",
    "USES_DEFAULT_VS": "usesDefaultVS",
    "USES_SPRITE_SA_VS": "usesSpriteSAVS",
    "USES_SPRITE_AO_VS": "usesSpriteAOVS",
    "ALPHA": "alpha",
    "USES_SIMPLE_SHADER": "usesSimpleShader",
    "DISABLE_INSTANCING": "disableInstancing",
    "LM_HAIR": "lmHair",
    # What these are for became known, and the others got their numbers
    "UNKNOWN_1": "sampleLighting",
    "UNKNOWN_2": "horizonMapping",
    "UNKNOWN_3": "unknown_1",
    "UNKNOWN_4": "unknown_2",
    "UNKNOWN_5": "unknown_3",
}
INSTANCE_FLAGS = {
    "OPAQUE_EMISSIVE": "opaqueEmissive",
    "TRANS_EMISSIVE": "transEmissive",
    "TRANSADD_EMISSIVE": "transAddEmissive",
    "OPAQUE_LIT": "opaqueLit",
    "TRANS_LIT": "transLit",
    "DECAL": "decal",
    "REFRACTIVE": "refractive",
    "LM_SKIN": "lmSkin",
    "LM_HAIR": "lmHair",
    "FORCE_EMISSIVE": "forceEmissive",
    "DISABLE_SHADER_LOD": "disableShaderLod",
    "DISCARD": "discard",
    "DECAL_EMISSIVE": "decalEmissive",
    "WATER_CLIPPING": "waterClipping",
}
BLEND_MODES = {
    "ADD": "Add",
    "TRANS": "Trans",
    "TRANS_PREMULTIPLIED_ALPHA": "TransPremultipliedAlpha",
    "TRANS_ON_OPAQUE": "TransOnOpaque",
    "OPAQUE": "Opaque",
}
SWITCHES = ("Enabled", "Blend Enabled", "Alpha Test Enabled", "Fog Enabled")


def _color(value):
    return "#" + "".join("%02x" % min(255, max(0, int(v * 255 + 0.5))) for v in value)


def _flags(flags, names):
    return {name: True for flag, name in names.items() if flags.get(flag)}


def _render_state(state):
    out = {}
    for key, value in state.items():
        if key == "Name":
            continue
        if key == "Blend Mode":
            value = BLEND_MODES[value]
        elif key in SWITCHES:
            value = bool(value)
        out[key[0].lower() + key[1:].replace(" ", "")] = value
    return out


def material_instance(material):
    """The .material.json of a material that is as those in the materials folder"""
    instance = material["Material"]["Instance"][0]
    binder = instance["Binder"][0]
    properties = {
        value["Name"]: {"enabled": bool(value["Enabled"]), "value": value["Value"]}
        for value in binder.get("Float Value", [])
    }
    for texture in binder.get("Texture", []):
        out = {"enabled": bool(texture["Enabled"]), "value": texture["Texture Id"] or None}
        for key, name in (("Tiling U", "tilingU"), ("Tiling V", "tilingV")):
            if texture.get(key):
                out[name] = texture[key]
        out["type"] = texture["Type"]
        properties[texture["Name"]] = out
    for color in binder.get("Color", []):
        properties[color["Name"]] = {"enabled": bool(color["Enabled"]), "value": _color(color["Value"])}
    out = {"id": material["MATI"], "name": instance["Name"], "type": material["TYPE"]}
    if instance.get("Tags"):
        out["tags"] = instance["Tags"]
    out.update({
        "class": material["MATE"] or None,
        "descriptor": material["ERES"] or None,
        "classFlags": _flags(material["Flags"]["Class"], CLASS_FLAGS),
        "instanceFlags": _flags(material["Flags"]["Instance"], INSTANCE_FLAGS),
        "renderState": _render_state(binder["Render State"][0]),
        "properties": properties,
    })
    return out


def material_entity(material):
    """The .material.entity.json of a material that is as those in the materials folder"""
    overrides = {}
    for key, value in material["Overrides"].items():
        if key == "Texture":
            overrides.update({name: {"type": "texture", "value": path or None} for name, path in value.items()})
        elif key == "Color":
            overrides.update({name: {"type": "color", "value": _color(color)} for name, color in value.items()})
        else:
            overrides[key] = {"type": "vector" if isinstance(value, list) else "float", "value": value}
    return {
        "factory": material["MATT"],
        "blueprint": material["MATB"],
        "material": material["MATI"],
        "overrides": overrides,
    }
