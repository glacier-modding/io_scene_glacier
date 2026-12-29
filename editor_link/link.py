"""Keeps Blender's objects and the game's entities that are linked to them in the same place, and outfit parts in shape."""

import queue

import bpy
import numpy as np

from . import client, shapes, transforms

INTERVAL = 0.1
SELECTION_REQUEST = 1  # the message id of the request for what is selected already

_client = None
_synced = {}  # the matrix of each linked entity that both sides have, by key_of
_shapes = {}  # the vertices of each mesh of a linked outfit part that the game has, by key_of and the mesh's number
_pulls = set()  # the entities to take the transform of when the Editor tells about them

selected = None  # the details of the entity that is selected in the game
error = ""


def is_connected():
    return _client is not None and _client.is_connected


def is_connecting():
    return _client is not None and not _client.is_connected


def connect():
    global _client, error
    disconnect()
    error = ""
    _client = client.EditorClient()
    bpy.app.timers.register(_update, first_interval=INTERVAL, persistent=True)


def disconnect():
    global _client, selected
    if _client is not None:
        _client.close()
    _client = None
    selected = None
    _synced.clear()
    _shapes.clear()
    _pulls.clear()
    if bpy.app.timers.is_registered(_update):
        bpy.app.timers.unregister(_update)
    _redraw()


def key_of(settings):
    return settings.entity_id, settings.tblu


def selector_of(key):
    entity_id, tblu = key
    if tblu:
        return {"id": entity_id, "source": "game", "tblu": tblu}
    return {"id": entity_id, "source": "editor"}


def link(obj, details):
    """Links @p obj to the entity that @p details are of, and moves it to where that is."""
    settings = obj.glacier_link
    settings.entity_id = details["id"]
    settings.tblu = details.get("tblu", "")
    settings.name = details.get("name") or details["id"]
    part = details.get("outfitPart")
    settings.is_outfit_part = part is not None
    settings.mesh = part["mesh"] if part else ""
    settings.center = [part["center"][axis] for axis in "xyz"] if part else (0, 0, 0)
    _apply(obj, details)
    push_shape(obj, is_forced=True)


def unlink(obj):
    _synced.pop(key_of(obj.glacier_link), None)
    _forget_shape(key_of(obj.glacier_link))
    obj.property_unset("glacier_link")


def select(obj):
    """Selects the entity of @p obj in the game."""
    _send(type="selectEntity", entity=selector_of(key_of(obj.glacier_link)))


def pull(obj):
    """Moves @p obj to where its entity is, once the Editor has told."""
    key = key_of(obj.glacier_link)
    _pulls.add(key)
    _send(type="getEntityDetails", entity=selector_of(key))


def push(obj):
    """Moves the entity of @p obj to where the object is."""
    settings = obj.glacier_link
    matrix = obj.matrix_world.copy()
    _synced[key_of(settings)] = matrix
    _send(
        type="setEntityTransform",
        entity=selector_of(key_of(settings)),
        transform=transforms.from_matrix(matrix, _center_of(settings)),
        relative=_is_relative(settings),
    )


def push_shape(obj, is_forced=False):
    """
    Gives the outfit part of @p obj the shape its meshes have in Blender, if that changed since the last time.
    Unless @p is_forced, meshes that are seen for the first time are only remembered
    """
    settings = obj.glacier_link
    if not settings.is_outfit_part:
        return
    to_part = obj.matrix_world.inverted_safe()
    for number, mesh_obj in shapes.meshes_of(obj).items():
        if not shapes.is_from(mesh_obj, settings.mesh):
            continue
        matrix = to_part @ mesh_obj.matrix_world
        key = key_of(settings), number
        positions = shapes.positions_of(mesh_obj)
        old = _shapes.get(key)
        if old is not None and not is_forced:
            old_positions, old_matrix = old
            if np.array_equal(positions, old_positions) and transforms.is_close(matrix, old_matrix):
                continue
        _shapes[key] = positions, matrix
        if old is None and not is_forced:
            continue
        _send(
            type="setOutfitPartVertices",
            entity=selector_of(key_of(settings)),
            primitive=number,
            vertices=shapes.edited_vertices(mesh_obj, matrix),
        )


def _forget_shape(entity):
    for key in [key for key in _shapes if key[0] == entity]:
        del _shapes[key]


def _is_relative(settings):
    return settings.is_outfit_part or settings.space == "PARENT"


def _center_of(settings):
    return settings.center if settings.is_outfit_part else None


def _send(**message):
    global error
    if not is_connected():
        return
    try:
        _client.send(**message)
    except OSError as reason:
        error = str(reason)


def _linked_objects():
    """The linked objects by their entities. Of an object and its copies, only the first by name moves the entity."""
    objects = {}
    for obj in bpy.data.objects:
        if obj.glacier_link.entity_id:
            objects.setdefault(key_of(obj.glacier_link), obj)
    return objects


def _apply(obj, details):
    settings = obj.glacier_link
    transform = details.get("relativeTransform" if _is_relative(settings) else "transform")
    if transform is None:
        return
    obj.matrix_world = transforms.to_matrix(transform, _center_of(settings))
    bpy.context.view_layer.update()  # for the matrices of the meshes under it
    _synced[key_of(settings)] = obj.matrix_world.copy()


def _receive(message, objects):
    global error, selected
    kind = message.get("type")
    details = message.get("entity")
    if kind == "welcome":
        _send(type="getSelectedEntity", msgId=SELECTION_REQUEST)
    elif kind == "error" and message.get("msgId") == SELECTION_REQUEST:
        pass  # an Editor from before this request, which only tells about later selections
    elif kind == "error":
        error = message.get("message", "")
        _pulls.clear()
    elif kind == "entitySelected":
        selected = details
        error = ""
    elif kind in ("entityDeselected", "sceneClearing"):
        selected = None
    if not isinstance(details, dict) or "id" not in details:
        return

    key = details["id"], details.get("tblu", "")
    obj = objects.get(key)
    if selected is not None and key == (selected["id"], selected.get("tblu", "")) and "properties" in details:
        selected = details
    if obj is None:
        return
    if kind == "entityTransformUpdated" or (kind == "entityDetails" and key in _pulls):
        _pulls.discard(key)
        _apply(obj, details)
    elif kind == "entityPropertyChanged" and message.get("property") in ("m_mTransform", "m_PrimitiveScale"):
        pull(obj)


def _update():
    """Runs every INTERVAL on Blender's main thread while there is a connection."""
    global _client, error
    if _client is None:
        return None

    objects = _linked_objects()
    was_changed = False
    while True:
        try:
            message = _client.messages.get_nowait()
        except queue.Empty:
            break
        was_changed = True
        if message.get("type") == "disconnected":
            disconnect()
            error = "No connection to the Editor: %s" % message["message"]
            return None
        _receive(message, objects)

    if is_connected():
        for key, obj in objects.items():
            matrix = obj.matrix_world
            if key not in _synced:
                # Moving it from here on moves the entity. Until then, the two may be in different places.
                _synced[key] = matrix.copy()
            elif not transforms.is_close(matrix, _synced[key]):
                push(obj)
            push_shape(obj)
    if was_changed:
        _redraw()
    return INTERVAL


def _redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()
