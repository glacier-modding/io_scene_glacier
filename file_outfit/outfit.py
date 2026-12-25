"""
Finds the meshes of an outfit in its QuickEntity JSON, the format that GlacierKit saves entities in. Both that of
GlacierKit 2 (QuickEntity 3.2) and that of GlacierKit 1 and rpkg-cli (3.1) are read.

An outfit is a template whose root names the bone rig (m_pBonesAndCollisionResource) and the parts it wears
(m_aBodyParts). A part is an entity with a weighted PRIM (m_pMeshResource), or an instance of another template with such
entities, whose properties the instance can set through the aliases of the template's root. Things such as glasses and
watches are PRIMs without weights (m_ResourceID), placed on a bone by an entity with an m_BoneName.

A wardrobe entity (CHARSET_...) or an outfit kit has no parts, but names the outfits of each kind of character.
"""

import hashlib
import json
import re
from collections import namedtuple

HASH = re.compile(r"[0-9A-Fa-f]{16}")
PRIM_IN_FACTORY = re.compile(r"\[(assembly:/[^\[\]]*\.prim)\]", re.IGNORECASE)

MATERIAL_FACTORY = re.compile(r"(\[assembly:/.*\.mi\])\.(pc_)?entitytype", re.IGNORECASE)

# The rig (MRTR) that the animations of all people are made for, 47's too: [assembly:/geometry/characters/_export_rigs/
# biped~~.xml].pc_rtr. Outfits don't name it. Only crowds have another
BIPED_RIG = "00E71E841B0C2B05"

# prim: runtime ID. placement: from the outfit's root, a list of ("BONE", name) and ("TRANSFORM", SMatrix43 value).
# materials: what the outfit changes of the PRIM's materials, as {ID of the material: {property: value}}
Part = namedtuple("Part", "name prim is_weighted placement materials")
# An outfit that a wardrobe names: of the character (Actor, HeroA, Nude...), with the number of its variation
Variation = namedtuple("Variation", "wardrobe character number resource")


class OutfitError(Exception):
    pass


def _resource(value):
    """The path or ID of a resource, which is an "id" since QuickEntity 3.2 and was a "resource" before when it has flags"""
    return value.get("id") or value.get("resource") if isinstance(value, dict) else value


def runtime_id(resource):
    """The ID of a resource, which QuickEntity gives as a path or an ID, or as either with a flag"""
    resource = _resource(resource)
    if not resource:
        return ""
    if HASH.fullmatch(resource):
        return resource.upper()
    return "00" + hashlib.md5(resource.lower().encode("utf-8")).hexdigest()[2:16].upper()


def _path(resource):
    return (_resource(resource) or "").lower()


def _ref(value):
    """The ID of the entity that a reference is to, or None for one in another scene"""
    if isinstance(value, dict):
        return None if value.get("externalScene") else value.get("ref")
    return value


class Template:
    def __init__(self, data):
        # QuickEntity 3.2 renamed "entities"
        entities = data.get("subEntities", data.get("entities")) if isinstance(data, dict) else None
        if entities is None or "rootEntity" not in data:
            raise OutfitError("This is not an entity JSON of QuickEntity, which GlacierKit saves entities as")
        self.root = data["rootEntity"]
        self.entities = entities

    @staticmethod
    def load(path):
        try:
            with open(path, encoding="utf-8-sig") as file:
                return Template(json.load(file))
        except ValueError as error:
            raise OutfitError("%s is not valid JSON: %s" % (path, error)) from error

    def name(self):
        return self.entities.get(self.root, {}).get("name", "Outfit")

    def aliases(self, entity, name):
        """The (entity, property) pairs that a property of an entity stands for"""
        aliases = self.entities[entity].get("propertyAliases") or {}
        targets = aliases.get(name) or []
        targets = [targets] if isinstance(targets, dict) else targets
        pairs = [(_ref(t.get("originalEntity")), t.get("originalProperty")) for t in targets]
        return [pair for pair in pairs if pair[0] in self.entities and pair != (entity, name)]

    def body_part(self, entity):
        """The entity that is the body part when @p entity is worn: a group can have it in it, and expose it as its own"""
        seen = set()
        while entity in self.entities and entity not in seen:
            seen.add(entity)
            entity = _ref((self.entities[entity].get("exposedInterfaces") or {}).get("ZBodyPartEntity")) or entity
        return entity

    def properties(self, overrides):
        """The values of the properties by entity, once @p overrides are set on the root"""
        values = {
            entity: {k: v.get("value") for k, v in (data.get("properties") or {}).items()}
            for entity, data in self.entities.items()
        }

        def assign(entity, name, value, seen):
            targets = self.aliases(entity, name)
            if not targets:
                values[entity][name] = value
                return
            values[entity].pop(name, None)
            for target in targets:
                if target not in seen:
                    assign(*target, value, seen | {target})

        for entity in self.entities:
            for name, value in list(values[entity].items()):
                if self.aliases(entity, name):
                    assign(entity, name, value, {(entity, name)})
        for name, value in overrides.items():
            assign(self.root, name, value, {(self.root, name)})
        return values


def _material_id(factory):
    """The ID of the material that an entity changes, or "" for other entities"""
    match = MATERIAL_FACTORY.fullmatch(_path(factory))
    return runtime_id(match.group(1) + ".pc_mi") if match else ""


def _is_part_template(factory):
    """
    Whether the factory of an entity is a template that may have parts. An outfit also has instances of templates of
    sounds, effects and gameplay, some with meshes that are not worn
    """
    path = _path(factory)
    if HASH.fullmatch(path):
        return True
    return ".entitytemplate]" in path and "/characters/" in path and "/cloth_templates/" not in path


class Reader:
    """Reads outfits. @p templates has the templates that are known, by ID, with None for those that don't exist"""

    def __init__(self, templates):
        self.templates = templates
        self.missing = set()

    def _template(self, factory):
        template_id = runtime_id(factory)
        if template_id not in self.templates:
            self.missing.add(template_id)
        return self.templates.get(template_id)

    def variations(self, template, depth=0):
        """The outfits that a wardrobe or outfit kit names. Empty for an outfit itself"""
        found = []
        for data in template.entities.values():
            factory = _path(data.get("factory"))
            if "zoutfitvariation.class" in factory:
                resource = ((data.get("properties") or {}).get("m_Outfit") or {}).get("value")
                character = template.entities.get(_ref(data.get("parent")), {})
                if resource:
                    number = sum(1 for v in found if v.character == character.get("name", ""))
                    found.append(Variation(template.name(), character.get("name", ""), number, resource))
            elif depth < 4 and ("?/charset_" in factory or data.get("name", "").lower().startswith("charset_")):
                inner = self._template(data["factory"]) if _is_part_template(data["factory"]) else None
                if inner:
                    found += self.variations(inner, depth + 1)
        # The order of the variations is that of m_aVariations, as is their number
        return self._numbered(template, found)

    @staticmethod
    def _numbered(template, found):
        order = {}
        for character in template.entities.values():
            variations = ((character.get("properties") or {}).get("m_aVariations") or {}).get("value") or []
            for number, variation in enumerate(variations):
                data = template.entities.get(_ref(variation), {})
                resource = ((data.get("properties") or {}).get("m_Outfit") or {}).get("value")
                order[character.get("name", ""), runtime_id(resource)] = number
        return [
            v._replace(number=order.get((v.character, runtime_id(v.resource)), v.number))
            if v.wardrobe == template.name() else v
            for v in found
        ]

    def parts(self, template):
        """The parts of an outfit, and the ID of its bone rig ("" when it has none)"""
        parts, rigs = [], []
        self._read(template, {}, [], {}, parts, rigs, ())
        return parts, next((rig for rig in rigs if rig), "")

    def _read(self, template, overrides, placement, materials, parts, rigs, path):
        values = template.properties(overrides)
        # A template has the entities of the materials it changes beside its meshes. The nearest to a mesh count
        materials = dict(materials)
        for entity, data in template.entities.items():
            material = _material_id(data.get("factory"))
            if material:
                materials[material] = values[entity]
        # An instance that sets the parts names entities beside itself, so that none of the template's own are worn
        worn = values[template.root].get("m_aBodyParts") or None
        if worn:
            worn = {template.body_part(_ref(part)) for part in worn}

        def place(entity, seen=()):
            if entity == template.root or entity not in values or entity in seen:
                return placement
            own = values[entity]
            parent = _ref(own.get("m_eidParent")) or _ref(template.entities[entity].get("parent"))
            steps = list(place(parent, seen + (entity,)))
            if own.get("m_BoneName"):
                steps.append(("BONE", own["m_BoneName"]))
            if own.get("m_mTransform"):
                steps.append(("TRANSFORM", own["m_mTransform"]))
            return steps

        for entity, data in template.entities.items():
            own = values[entity]
            factory = data.get("factory")
            rigs.append(runtime_id(own.get("m_pBonesAndCollisionResource")))
            if own.get("m_bVisible") is False:
                continue
            name = data.get("name") or entity
            if path and entity in (template.root,) or name.lower() == "mesh":
                group = _ref(data.get("parent"))
                if path:
                    name = path[-1][1]
                elif group != template.root:
                    name = template.entities.get(group, {}).get("name") or name

            if _is_part_template(factory):
                if worn and entity not in worn and self._is_weighted(factory, own, path):
                    continue
                inner = self._template(factory)
                template_id = runtime_id(factory)
                if inner and template_id not in [p[0] for p in path]:
                    self._read(inner, own, place(entity), materials, parts, rigs, path + ((template_id, name),))
                    continue
            if own.get("m_pMeshResource"):
                if not worn or entity in worn:
                    parts.append(Part(name, runtime_id(own["m_pMeshResource"]), True, [], materials))
                continue
            # The outfit itself has a placeholder mesh here
            if "m_pBonesAndCollisionResource" in own:
                continue
            prim = own.get("m_ResourceID")
            if not prim:
                in_factory = PRIM_IN_FACTORY.search(_path(factory))
                prim = "[%s].pc_prim" % in_factory.group(1) if in_factory else None
            if prim:
                parts.append(Part(name, runtime_id(prim), False, list(place(entity)), materials))

    def _is_weighted(self, factory, overrides, path):
        """Whether an instance of a template is a body part, which is only worn when the outfit's root lists it"""
        inner = self._template(factory)
        template_id = runtime_id(factory)
        if not inner or template_id in [p[0] for p in path]:
            return False
        parts = []
        self._read(inner, overrides, [], {}, parts, [], path + ((template_id, ""),))
        return bool(parts) and all(part.is_weighted for part in parts)


CHARACTERS = {"ACTOR": ("actor",), "HERO": ("hero",), "NUDE": ("nude",)}


def choose(variations, character, number):
    """The outfit to import of each wardrobe: of @p character (AUTO for an NPC, else 47), and variation @p number"""
    chosen = []
    for wardrobe in dict.fromkeys(v.wardrobe for v in variations):
        for kind in ("ACTOR", "HERO", "NUDE") if character == "AUTO" else (character,):
            of_kind = [
                v for v in variations
                if v.wardrobe == wardrobe and v.character.lower().startswith(CHARACTERS[kind])
            ]
            if of_kind:
                exact = [v for v in of_kind if v.number == number]
                chosen.append((exact or sorted(of_kind, key=lambda v: v.number))[0])
                break
    return chosen
