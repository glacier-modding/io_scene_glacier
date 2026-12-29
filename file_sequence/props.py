"""
Finds the meshes of what a sequence moves, such as a vehicle, in the entity JSONs of its scene and its templates. It is
an entity with a PRIM, or an instance of a template with such entities, and what else in the scene is attached to it.
"""

import re
from collections import namedtuple

from ..file_outfit import outfit

PRIMS = re.compile(r"\[(assembly:/[^\[\]]*\.(?:linked|weighted)?prim)\]", re.IGNORECASE)
TEMPLATES = re.compile(r"\[assembly:/[^\[\]]*\.entitytemplate\]", re.IGNORECASE)
# Templates in these don't have meshes that are seen, or are of characters, which are read as outfits
WITHOUT_MESHES = ("/effects/", "/fx", "sound", "/logic/", "/_viewers/", "light", "/physics/", "aspect", "/ai2/",
                  "/hero/", "npcactor", "camera", "/characters/")

# ids: of the entity with the PRIM, and of the instance when it is the root of a template. steps: like an outfit's
# Part.placement, from the entity that the sequence moves. materials: like Part.materials
Piece = namedtuple("Piece", "ids name prim steps materials")


def _is_own(value):
    """Whether a property names another entity of the same scene, not one outside of it"""
    if isinstance(value, dict) and value.get("externalScene"):
        return None
    ref = outfit._ref(value)
    return ref if ref and not str(ref).startswith("ffffffff") else None


def _own_steps(values):
    steps = []
    if values.get("m_BoneName"):
        steps.append(("BONE", values["m_BoneName"]))
    if values.get("m_mTransform"):
        steps.append(("TRANSFORM", values["m_mTransform"]))
    return steps


class Scene:
    """The entities of a brick, and which are attached to which"""

    def __init__(self, document):
        self.template = outfit.Template(document)
        self.children = {}
        for entity, data in self.template.entities.items():
            parent = _is_own(self._value(data, "m_eidParent"))
            if parent:
                self.children.setdefault(parent, []).append(entity)

    @staticmethod
    def _value(data, name):
        return ((data.get("properties") or {}).get(name) or {}).get("value")

    def world(self, entity):
        """
        Where an entity is, as the steps from the origin of the scene or from what it is attached to in another one, and
        the reference to that
        """
        steps, seen, outside = [], set(), None
        while entity in self.template.entities and entity not in seen:
            seen.add(entity)
            data = self.template.entities[entity]
            transform = self._value(data, "m_mTransform")
            if transform:
                steps.insert(0, ("TRANSFORM", transform))
            parent = self._value(data, "m_eidParent")
            outside = parent if isinstance(parent, dict) and parent.get("externalScene") else None
            entity = _is_own(parent)
        return steps, outside

    def attached(self, entity, others):
        """
        The (ID, steps) pairs of an entity and what is attached to it, but not of the @p others, which move by
        themselves
        """
        pairs, seen = [(entity, [])], {entity}
        for parent, steps in pairs:
            for child in self.children.get(parent, ()):
                if child in seen or child in others:
                    continue
                seen.add(child)
                values = {k: v.get("value") for k, v in
                          (self.template.entities[child].get("properties") or {}).items()}
                pairs.append((child, steps + _own_steps(values)))
        return pairs


class Reader(outfit.Reader):
    def __init__(self, templates, aspects):
        super().__init__(templates)
        self.aspects = aspects  # the templates of what is in templates as None since it isn't one

    def pieces(self, scene, entity, others=()):
        """The meshes of an entity of a scene, and of what is attached to it"""
        found = []
        for child, steps in scene.attached(entity, others):
            data = scene.template.entities[child]
            values = {k: v.get("value") for k, v in (data.get("properties") or {}).items()}
            # A sequence often shows what it moves only while it does
            if child == entity or values.get("m_bVisible") is not False:
                self._add(data, values, (child,), steps, {}, found, ())
        return found

    def outfit(self, scene, entity):
        """The parts and the bone rig of an entity that is an outfit, or None"""
        for factory in self._inner(scene.template.entities[entity].get("factory"), characters=True):
            template = self._template(factory)
            if template and any("/characters/" in outfit._path(e.get("factory")) for e in template.entities.values()):
                parts, rig = self.parts(template)
                if rig and parts:
                    return parts, rig
        return None

    def _inner(self, factory, characters=False):
        """The templates of a factory, which can also have aspects"""
        path = outfit._path(factory)
        if outfit.HASH.fullmatch(path):
            aspect = outfit.runtime_id(path)
            if self._template(path) is None and aspect in self.aspects:
                return self.aspects[aspect]
            return [] if characters else [path]
        found = [t + ".pc_entitytype" for t in TEMPLATES.findall(path)]
        if characters:
            return [t for t in found if "/characters/" in t and "/animals/" not in t]
        return [t for t in found if not any(word in t for word in WITHOUT_MESHES) or "/animals/" in t]

    def _add(self, data, values, ids, steps, materials, found, path):
        """Adds the meshes of an entity to found"""
        name = data.get("name") or ids[-1]
        factory = outfit._path(data.get("factory"))
        prim = values.get("m_ResourceID") or values.get("m_pMeshResource")
        if not prim:
            in_factory = PRIMS.search(factory)
            if in_factory:
                kind = in_factory.group(1).rpartition(".")[2]
                prim = "[%s].pc_%s" % (in_factory.group(1), kind)
        if prim:
            found.append(Piece(ids, name, outfit.runtime_id(prim), steps, materials))
            return
        for inner in self._inner(data.get("factory")):
            template_id = outfit.runtime_id(inner)
            template = self._template(inner) if template_id not in path else None
            if template:
                self._walk(template, values, ids, steps, materials, found, path + (template_id,))

    def _walk(self, template, overrides, ids, steps, materials, found, path):
        values = template.properties(overrides)
        materials = dict(materials)
        for entity, data in template.entities.items():
            material = outfit._material_id(data.get("factory"))
            if material:
                materials[material] = values[entity]

        def place(entity, seen=()):
            """The steps to an entity, or None when something it is attached to is hidden"""
            if entity == template.root or entity not in values or entity in seen:
                return steps
            own = values[entity]
            if own.get("m_bVisible") is False:
                return None
            parent = own.get("m_eidParent")
            parent = _is_own(parent) if parent else outfit._ref(template.entities[entity].get("parent"))
            before = place(parent, seen + (entity,))
            return None if before is None else before + _own_steps(own)

        for entity, data in template.entities.items():
            own = place(entity)
            if own is not None and not outfit._material_id(data.get("factory")):
                self._add(data, values[entity], (ids if entity == template.root else ()) + (entity,), own,
                          materials, found, path)
