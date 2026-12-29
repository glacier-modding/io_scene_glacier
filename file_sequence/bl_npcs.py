"""
The NPCs of a scene that NavKit extracted, as actors of a sequence. NavKit adds the level's people without their bones,
each in a collection with an empty that has the ID of their entity, which is what a sequence names its actors by. The
meshes are named by their PRIM, so the game's files have the rest: the bone rig, the weights, and the animations.
"""

import json
import os
import re
from collections import namedtuple

import bpy
from mathutils import Matrix, Quaternion, Vector

from ..file_borg import bl_import_borg
from ..file_borg import format as borg_format
from ..file_outfit import bl_materials, outfit, rpkg
from ..file_outfit.bl_import_outfit import GAME_BONE, _placement
from ..file_prim import bl_import_prim, format as prim_format
from ..glacier_meta import read_references, resource_id
from .. import io_binary
from . import format as seq
from . import props

NPC_ID = "navkit_actor_id"
ACTOR = "glacier_npc"  # on an actor: the ID of the NPC whose static meshes it takes the place of
HIDDEN = "glacier_npc_hidden"  # on the collection of static meshes: that an actor takes their place
STATICS = "glacier_statics"  # on another actor: the IDs and places of the static meshes that it takes the place of
ENTITY_IDS = "navkit_entity_ids"
OBJECT_NAME = re.compile(r"[0-9A-F]{16}_([0-9A-F]{16})(?:\.\d+)?", re.IGNORECASE)
SAME_PLACE = 0.05  # metres
HIDDEN_POINTS = "glacier_hidden"  # on objects of NavKit: what it hides, as {index of the point: its scale}
NAVKIT_NAME = "NavKitActor_"
MESH_NAME = re.compile(r"([0-9A-F]{16})_(\d+)(?:\.\d+)?", re.IGNORECASE)

# What things that are worn or carried without weights of their own can be on
BODY = ("pelvis", "spine", "spine1", "spine2", "neck", "head", "l_upperarm", "r_upperarm", "l_forearm", "r_forearm",
        "l_hand", "r_hand", "l_thigh", "r_thigh", "l_calf", "r_calf", "l_foot", "r_foot")
HAND = "r_hand_attacher"


class Npc:
    def __init__(self, collection, marker):
        self.collection = collection
        self.name = collection.name.split(".")[0]
        self.id = str(marker[NPC_ID]).lower()
        # That of an object which isn't in the view layer is only up to date without its parents, and NavKit gives none
        self.matrix = marker.matrix_basis.copy()
        # {ID of the PRIM: {index of the mesh in it: the static object}}
        self.prims = {}
        for obj in collection.objects:
            match = MESH_NAME.fullmatch(obj.data.name) if obj.type == "MESH" else None
            if match:
                self.prims.setdefault(match.group(1).upper(), {})[int(match.group(2))] = obj


def _collections(parent):
    for child in parent.children:
        yield child
        yield from _collections(child)


def _static(scene):
    """The (collection, marker) pairs of the NPCs that NavKit put in the scene"""
    for collection in _collections(scene.collection):
        for obj in collection.objects:
            if obj.type == "EMPTY" and NPC_ID in obj.keys():
                yield collection, obj
                break


def find(scene):
    """The NPCs of the scene by the ID of their entity"""
    npcs = [Npc(*pair) for pair in _static(scene)]
    return {npc.id: npc for npc in npcs if npc.prims}


def target_id(target):
    """The ID of the entity a sequence animates, or None when that is something the entity exposes, like 47's camera"""
    if isinstance(target, dict):
        target = None if target.get("exposedEntity") else target.get("ref")
    return target.lower() if isinstance(target, str) else None


def show_static(context, collection, find_layer):
    """Hides the static meshes of the NPCs that are actors in collection, and shows those that were hidden for others"""
    actors = {o[ACTOR] for o in collection.all_objects if ACTOR in o.keys()} if collection else set()
    for static, marker in list(_static(context.scene)):
        layer = find_layer(context.view_layer.layer_collection, static)
        is_actor = str(marker[NPC_ID]).lower() in actors
        if layer is None:
            continue
        if is_actor and not layer.exclude:
            layer.exclude = True
            static[HIDDEN] = True
        elif not is_actor and HIDDEN in static.keys():
            layer.exclude = False
            del static[HIDDEN]
    _show_points(context.scene, collection)


def _show_points(scene, collection):
    """
    As show_static, for the level's meshes. NavKit has an object for each PRIM in a room, with a point for each entity
    that has it, so one entity is hidden by the scale of its point. Older scenes have an object for each entity
    """
    wanted = {}
    for obj in collection.all_objects if collection else ():
        for ids, place in json.loads(obj.get(STATICS, "[]")):
            for entity in ids:
                wanted.setdefault(entity.lower(), []).append(Vector(place))

    def is_wanted(entity, place):
        return any((place - other).length < SAME_PLACE for other in wanted.get(entity, ()))

    for obj in scene.objects:
        if obj.type != "MESH":
            continue
        hidden = json.loads(obj.get(HIDDEN_POINTS, "{}"))
        if ENTITY_IDS in obj.keys():
            if not wanted and not hidden:
                continue
            entities = str(obj[ENTITY_IDS]).lower().split(",")
            if not hidden and wanted.keys().isdisjoint(entities):
                continue
            scales = obj.data.attributes.get("scale")
            if scales is None or len(entities) != len(obj.data.vertices):
                continue
            hide = {
                str(i) for i, entity in enumerate(entities)
                if entity in wanted and is_wanted(entity, obj.matrix_basis @ obj.data.vertices[i].co)
            }
            if hide == hidden.keys():
                continue
            for i in hidden.keys() - hide:
                scales.data[int(i)].vector = hidden.pop(i)
            for i in hide - hidden.keys():
                hidden[i] = list(scales.data[int(i)].vector)
                scales.data[int(i)].vector = (0, 0, 0)
            obj.data.update()
        else:
            entity = OBJECT_NAME.fullmatch(obj.name)
            if not entity:
                continue
            hide = is_wanted(entity.group(1).lower(), obj.matrix_basis.translation)
            if hide == bool(hidden):
                continue
            hidden = {"0": [1, 1, 1]} if hide else {}
            obj.hide_viewport = obj.hide_render = hide
        if hidden:
            obj[HIDDEN_POINTS] = json.dumps(hidden)
        else:
            del obj[HIDDEN_POINTS]


class GameFiles:
    """
    Files of the game by ID: those of a folder when it has them, else extracted with rpkg-cli. Without that, only the
    folder's, and @p problem says why
    """

    def __init__(self, context, path, folder):
        from ..file_outfit import extractor

        self.folder = folder
        self.files = {}
        self.problem = ""
        self.extractor = None
        try:
            self.extractor = extractor(context, path)
        except (outfit.OutfitError, OSError) as error:
            self.problem = str(error)

    def load(self, ids):
        """Gets the files of ids, all in one run of rpkg-cli as each run takes seconds"""
        wanted = sorted({i for i in ids if i} - self.files.keys())
        for resource in wanted:
            self.files[resource] = self.folder.any(resource)
        missing = [i for i in wanted if self.files[i] is None]
        if missing and self.extractor is not None:
            try:
                self.files.update(self.extractor.resources(missing))
            except (outfit.OutfitError, OSError) as error:
                self.problem, self.extractor = str(error), None

    def templates(self, ids, aspects=False):
        """The paths of the entity JSONs of templates and bricks, or the templates of aspects, by ID"""
        if not ids or self.extractor is None:
            return {}
        try:
            return self.extractor.aspects(ids) if aspects else self.extractor.templates(ids)
        except (outfit.OutfitError, OSError) as error:
            self.problem, self.extractor = str(error), None
            return {}

    def find(self, resource, kind):
        """The path of a file, or None"""
        if not resource:
            return None
        resource = resource_id(resource)
        path = self.folder.find(resource, kind)
        if path:
            return path
        self.load([resource])
        path = self.files.get(resource)
        return path if path and path.upper().endswith("." + kind) else None

    def referenced(self, path, kind):
        """The path of the first file of a kind that the file at path refers to, or None"""
        ids = [resource_id(r) for r in read_references(path)]
        self.load(ids)
        return next((p for p in (self.find(i, kind) for i in ids) if p), None)


def _is_complete(material):
    """Whether there is a material, and the files of its textures. NavKit leaves empty files of those it can't make"""
    if material is None or not material.use_nodes:
        return False
    images = [node.image for node in material.node_tree.nodes if node.type == "TEX_IMAGE" and node.image]
    paths = [bpy.path.abspath(i.filepath) for i in images if i.source == "FILE" and i.packed_file is None]
    return bool(images) and all(os.path.isfile(path) and os.path.getsize(path) for path in paths)


def _bone_rig(path):
    """The ID of the bone rig of a PRIM, or None"""
    with open(path, "rb") as file:
        index = prim_format.readHeader(io_binary.BinaryReader(file)).bone_rig_resource_index
    references = read_references(path)
    return resource_id(references[index]) if index < len(references) else None


def _bones(path):
    rig = borg_format.BoneRig()
    with open(path, "rb") as file:
        rig.read(io_binary.BinaryReader(file))
    return {bytes(bone.name).split(b"\0")[0].decode("utf-8").lower() for bone in rig.bone_definitions}


def _attach(obj, armature, matrix):
    """Puts something without weights on a bone. matrix is where it is on the armature in its rest pose"""
    bones = {bone.name.lower(): bone for bone in armature.data.bones}
    centre = matrix @ (sum((Vector(c) for c in obj.bound_box), Vector()) / 8)
    near = [bones[name] for name in BODY if name in bones]
    up = matrix.to_3x3().normalized().col[2]
    if up.z > 0.97 and near:
        # On the belt, the back or the head: NavKit has it as high as it is worn
        bone = min(near, key=lambda b: ((b.head_local + b.tail_local) / 2 - centre).length)
    elif HAND in bones:
        # Held, in a pose that NavKit doesn't know the bones of
        bone = bones[HAND]
        matrix = bone.matrix_local @ Quaternion(bone["glacier_bind"]).to_matrix().to_4x4() @ GAME_BONE
    else:
        bone = None
    _parent(obj, armature, bone.name if bone else "", matrix)


def _parent(obj, holder, bone, matrix):
    """Puts obj on a holder or on a bone of it. matrix is where it is on the holder in its rest pose"""
    obj.parent = holder
    if bone:
        obj.parent_type, obj.parent_bone = "BONE", bone
        # Children of a bone are placed from its tail
        bone = holder.data.bones[bone]
        obj.matrix_parent_inverse = (bone.matrix_local @ Matrix.Translation((0, bone.length, 0))).inverted()
    obj.matrix_basis = matrix


class Actor:
    """Something that a sequence moves: an NPC of NavKit's scene, or an entity with meshes of its own"""

    def __init__(self, name, matrix, npc=None):
        self.name = name
        self.matrix = matrix  # where it is in the scene
        self.npc = npc
        self.pieces = []  # props.Piece, of an entity
        self.outfit = None  # (parts, bone rig), of an entity that is an outfit
        self.riders = []  # the NPCs that are attached to it


# What Wardrobe makes objects of. statics: the static objects of an NPC by the index of their mesh. matrix: where it is
# on the armature, or None for the steps to it
Part = namedtuple("Part", "prim name steps materials statics matrix")


class Wardrobe:
    """Makes the actors of sequences, with their meshes. What several sequences have shares its meshes"""

    def __init__(self, operator, context, files, document, enabled=True):
        self.operator, self.context, self.files, self.document = operator, context, files, document
        self.enabled = enabled
        self.npcs = find(context.scene) if enabled else {}
        self.actors = {}  # by the target's reference
        self.moving = set()  # the IDs of what the sequence that is being made moves
        self.meshes = {}
        self.rigs = {}
        self.known = None

    def prepare(self, targets, animations):
        """Finds the actors of the targets, and gets all the files that they need"""
        if self.enabled:
            self._find_actors(targets)
        self.files.load([resource_id(a) for a in animations if a] + [
            prim for actor in self.actors.values() for prim in self._prims(actor)
        ])
        rigs = [actor.outfit[1] for actor in self.actors.values() if actor.outfit]
        for actor in self.actors.values():
            rigs += [_bone_rig(p) for p in (self.files.find(i, "PRIM") for i in self._prims(actor)) if p]
        for animation in filter(None, animations):
            path = self.files.find(animation, "MJBA")
            rigs += [resource_id(r) for r in read_references(path)] if path else []
        if any(actor.npc or actor.outfit for actor in self.actors.values()):
            rigs.append(outfit.BIPED_RIG)
        self.files.load(rigs)

    @staticmethod
    def _prims(actor):
        npcs = ([actor.npc] if actor.npc else []) + actor.riders
        parts = actor.outfit[0] if actor.outfit else []
        return [p for npc in npcs for p in npc.prims] + [p.prim for p in actor.pieces] + [p.prim for p in parts]

    def _find_actors(self, targets):
        entities = {}  # reference: (ID of the brick or "", ID of the entity)
        ids = {target_id(target) for target in targets}
        for target in targets:
            entity = target_id(target)
            if entity is None:
                continue
            if entity in self.npcs:
                npc = self.npcs[entity]
                self.actors[seq.ref_key(target)] = Actor(npc.name, npc.matrix, npc)
            else:
                brick = target.get("externalScene") if isinstance(target, dict) else None
                entities[seq.ref_key(target)] = outfit.runtime_id(brick) if brick else "", entity
        scenes = self._scenes(entities.values())

        # Templates can have others in them, so what is missing is only known once they are read
        templates, aspects = {}, {}
        while True:
            reader = props.Reader(templates, aspects)
            found = {}
            for key, (brick, entity) in entities.items():
                if brick in scenes and entity in scenes[brick].template.entities:
                    scene = scenes[brick]
                    worn = reader.outfit(scene, entity)
                    found[key] = worn, [] if worn else reader.pieces(scene, entity, ids - {entity})
            if not reader.missing:
                break
            files = self.files.templates(sorted(reader.missing))
            for template in reader.missing:
                try:
                    templates[template] = outfit.Template.load(files[template]) if template in files else None
                except outfit.OutfitError:
                    templates[template] = None
            aspects.update(self.files.templates([t for t in reader.missing if templates[t] is None], aspects=True))
        for key, (worn, pieces) in found.items():
            brick, entity = entities[key]
            scene = scenes[brick]
            attached = {child for child, _ in scene.attached(entity, ids - {entity})}
            riders = [npc for npc in self.npcs.values() if npc.id in attached]
            if not worn and not pieces and not riders:
                continue
            name = scene.template.entities[entity].get("name") or entity
            actor = Actor(name, self._world(scenes, brick, entity))
            actor.outfit, actor.pieces, actor.riders = worn, pieces, riders
            self.actors[key] = actor

    def _scenes(self, entities):
        """The bricks of (brick, entity) pairs, and those of what they are attached to, by ID. "" is the document"""
        scenes, pending = {}, set(entities)
        while pending:
            wanted = {brick for brick, _ in pending} - scenes.keys()
            paths = self.files.templates(sorted(wanted - {""}))
            for brick in wanted:
                scenes[brick] = None
                try:
                    if not brick:
                        scenes[brick] = props.Scene(self.document)
                    elif brick in paths:
                        with open(paths[brick], encoding="utf-8-sig") as file:
                            scenes[brick] = props.Scene(json.load(file))
                except (outfit.OutfitError, OSError, ValueError) as error:
                    print("Could not read the brick %s: %s" % (brick, error))
            parents = [scenes[brick].world(entity)[1] for brick, entity in pending if scenes[brick]]
            pending = {(outfit.runtime_id(p["externalScene"]), p.get("ref")) for p in parents if p}
            pending = {(brick, entity) for brick, entity in pending if brick not in scenes or scenes[brick]}
            pending -= set(entities)
            entities = set(entities) | pending
        return {brick: scene for brick, scene in scenes.items() if scene}

    @staticmethod
    def _world(scenes, brick, entity):
        """Where an entity of a brick is in the world"""
        matrix = Matrix()
        for _ in range(20):
            if brick not in scenes:
                break
            steps, outside = scenes[brick].world(entity)
            matrix = _placement(steps, None)[1] @ matrix
            if not outside:
                break
            brick, entity = outfit.runtime_id(outside["externalScene"]), outside.get("ref")
        return matrix

    def get(self, target):
        return self.actors.get(seq.ref_key(target))

    def _names(self, rig):
        """The bones of the bone rig at a path"""
        if rig not in self.rigs:
            self.rigs[rig] = _bones(rig)
        return self.rigs[rig]

    def fits(self, holder, mrtr_path):
        """Whether an animation for a rig can be on what dress made"""
        from ..file_mjba.bl_animation import load_rig

        if holder.type != "ARMATURE":
            return False
        ours = {bone.name.lower() for bone in holder.data.bones}
        theirs = {name.lower() for name in load_rig(mrtr_path).names}
        return len(ours & theirs) * 2 > min(len(ours), len(theirs))

    @staticmethod
    def has_face(actor):
        return actor is not None and bool(actor.npc or actor.outfit)

    def _rig(self, parts, required=()):
        """The bone rig that most of the parts are for: that of a body, or the one with the bones that are required"""
        rigs = [self.files.find(_bone_rig(p), "BORG") for p in (self.files.find(q.prim, "PRIM") for q in parts) if p]
        required = {name.lower() for name in required}
        rigs = [r for r in dict.fromkeys(rigs) if r and required & self._names(r)]
        return max(rigs, key=lambda r: (len(required & self._names(r)), len(self._names(r))), default=None)

    def dress(self, actor, collection):
        """
        An armature, or an empty when it has no bones, with the meshes of an actor, in a collection of its own in that
        of a sequence. Returns it, or None when it can't be made, and the warnings
        """
        warnings = []
        if actor.npc:
            holder = self._dress_npc(actor.npc, collection, warnings)
        elif actor.outfit:
            parts = [Part(p.prim, p.name, p.placement, p.materials, None, None) for p in actor.outfit[0]]
            rig = self.files.find(actor.outfit[1], "BORG") or self._rig(parts, ("pelvis",))
            holder = self._make(actor.name, collection, parts, rig, warnings)
        else:
            parts = [Part(p.prim, p.name, p.steps, p.materials, None, None) for p in actor.pieces]
            attachers = [value for p in parts for kind, value in p.steps if kind == "BONE"]
            weighted = self._rig(parts, attachers) if attachers else self._largest_rig(parts)
            holder = self._make(actor.name, collection, parts, weighted, warnings)
        if holder is None:
            return None, warnings
        statics = []
        for piece in actor.pieces:
            _, matrix = _placement(piece.steps, holder if holder.type == "ARMATURE" else None)
            statics.append([list(piece.ids), list((actor.matrix @ matrix).translation)])
        if statics:
            holder[STATICS] = json.dumps(statics)
        for npc in actor.riders:
            rider = self._dress_npc(npc, collection, warnings)
            if rider is not None:
                rider.parent = holder
                rider.matrix_basis = actor.matrix.inverted() @ npc.matrix
        if (actor.npc or actor.outfit) and holder.type == "ARMATURE":
            rig = self.files.find(outfit.BIPED_RIG, "MRTR")
            if rig:
                holder["glacier_mrtr"] = os.path.abspath(rig)
        return holder, warnings

    def _largest_rig(self, parts):
        rigs = [self.files.find(_bone_rig(p), "BORG") for p in (self.files.find(q.prim, "PRIM") for q in parts) if p]
        return max((r for r in rigs if r), key=lambda r: len(self._names(r)), default=None)

    def _dress_npc(self, npc, collection, warnings):
        parts = [
            Part(prim, npc.name, [], {}, statics, npc.matrix.inverted() @ next(iter(statics.values())).matrix_basis)
            for prim, statics in npc.prims.items()
        ]
        # Weapons have a bone rig as well, of their own bones
        rig = self._rig(parts, ("pelvis",))
        if rig is None:
            warnings.append("%s: no bone rig for its meshes%s" % (npc.name, self.reason()))
            return None
        holder = self._make(npc.name, collection, parts, rig, warnings)
        holder[ACTOR] = npc.id
        return holder

    def _make(self, name, collection, parts, rig, warnings):
        """The holder of the parts, an armature when there is a bone rig, with their meshes"""
        own = bpy.data.collections.new(name)
        collection.children.link(own)
        if rig:
            holder = bpy.data.objects.new(name, bl_import_borg.load_borg(self.operator, self.context, rig))
            holder.show_in_front = True
            holder.data.display_type = "STICK"
        else:
            holder = bpy.data.objects.new(name, None)
            holder.empty_display_type = "ARROWS"
        own.objects.link(holder)
        self.context.view_layer.update()  # an armature only has a pose after this

        without = []
        for part in parts:
            path = self.files.find(part.prim, "PRIM")
            if path is None:
                warnings.append("%s: no %s.PRIM%s" % (name, part.prim, self.reason()))
                continue
            own_rig = self.files.find(_bone_rig(path), "BORG") if rig else None
            weighted = bool(own_rig) and len(self._names(own_rig) & self._names(rig)) * 2 > len(self._names(own_rig))
            try:
                meshes = self._meshes(part, path, own_rig if weighted else "", without)
            except Exception as error:  # one broken file should not keep the others from being imported
                print("Could not import %s: %r" % (path, error))
                warnings.append("%s: could not import %s.PRIM" % (name, part.prim))
                continue
            for mesh in meshes:
                # NavKit leaves objects with such names out of the level
                obj = bpy.data.objects.new("%s%s %s" % (NAVKIT_NAME, name, mesh.name), mesh)
                own.objects.link(obj)
                if weighted:
                    obj.parent = holder
                    obj.modifiers.new(name="Glacier Bonerig", type="ARMATURE").object = holder
                elif part.matrix is not None:
                    _attach(obj, holder, part.matrix)
                else:
                    _parent(obj, holder, *_placement(part.steps, holder if rig else None))
        if without and self.files.extractor is not None and os.path.isfile(self.files.extractor.texture_tool):
            paths = {part.prim: self.files.find(part.prim, "PRIM") for part in parts}
            bl_materials.load(self.files.extractor, without, paths)
        return holder

    def _meshes(self, part, path, rig, without):
        """
        The meshes of a PRIM, of the highest level of detail and with the materials that NavKit's scene has for them.
        Those that it has none for are added to without
        """
        if self.known is None:
            self.known = {}
            for mesh in bpy.data.meshes:
                match = MESH_NAME.fullmatch(mesh.name)
                if match and mesh.materials and _is_complete(mesh.materials[0]):
                    self.known.setdefault((match.group(1).upper(), int(match.group(2))), mesh.materials[0])
        statics = part.statics
        if statics is None:
            materials = {}
            key = part.prim, rig, json.dumps(part.materials, sort_keys=True)
        else:
            materials = {i: o.material_slots[0].material if o.material_slots else None for i, o in statics.items()}
            key = part.prim, rig, json.dumps({i: m.name if m else "" for i, m in materials.items()}, sort_keys=True)
        if key in self.meshes:
            return self.meshes[key]
        temporary = bpy.data.collections.new("Glacier Actor")
        try:
            objects = bl_import_prim.load_prim(self.operator, self.context, temporary, path, bool(rig), rig)
        finally:
            bpy.data.collections.remove(temporary)
        kept, plain = [], []
        for i, obj in enumerate(objects):
            mesh = obj.data
            is_used = mesh.prim_properties.lod[0] if statics is None else i in statics
            if not is_used or mesh.prim_properties.imported_cloth_particles:
                bpy.data.objects.remove(obj)
                bpy.data.meshes.remove(mesh)
                continue
            mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
            material = materials.get(i) or self.known.get((part.prim, i))
            if _is_complete(material):
                mesh.materials.clear()
                mesh.materials.append(material)
            else:
                plain.append(obj)
            kept.append(mesh)
        if plain:
            without.append((outfit.Part(part.name, part.prim, bool(rig), [], part.materials), plain))
        self.meshes[key] = kept
        return kept

    def reason(self):
        return " (%s)" % self.files.problem if self.files.problem else ""
