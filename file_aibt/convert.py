"""Between behavior trees and the nodes that show them"""

import re

from . import format
from .format import ABORT, CONDITIONS, MATCH, NOT, STEPS, AibtError, Condition, Scope, Step, Tree

START, BRANCH, DO = "AibtStartNode", "AibtBranchNode", "AibtDoNode"

WEAK = 4
# By index, those of format.DYNAMIC_NAMES
DYNAMIC = ("ME", "HITMAN", "IN_SIGHT", "RECENTLY_IN_SIGHT", "SOUNDS")
# The first variable is by convention that for the situation that the actor is in
SITUATION = "situation"

GAP_X, GAP_Y = 50, 30


def variable_name(index, names):
    return names.get(index) or (SITUATION if index == 0 else "v%d" % index)


class Variables:
    """Gives the named variables of nodes their indices"""

    def __init__(self, names):
        self.indices = {}
        waiting = []
        for name in filter(None, names):
            number = re.fullmatch(r"v(\d+)", name)
            if number:
                self.indices[name] = int(number.group(1))
            elif name == SITUATION:
                self.indices[name] = 0
            elif name not in waiting:
                waiting.append(name)
        used = set(self.indices.values()) | {0}
        free = (i for i in range(1, 1000000) if i not in used)
        for name in waiting:
            self.indices[name] = next(free)


# ----------------------------------------------------------------------------------------------------------------------
#    To nodes
# ----------------------------------------------------------------------------------------------------------------------


def _fill(fields, spec, values, tree):
    for name, kind, _ in spec.fields:
        field = fields.add()
        field.name, field.kind = name, kind
        value = values[name]
        if kind == "var":
            type, index = value
            if type == format.CONTEXT:
                field.source, field.text = "VARIABLE", variable_name(index, tree.names)
            elif type == format.SCENE:
                field.source, field.text = "SCENE", tree.references[index]
            elif type == format.DYNAMIC and index < len(DYNAMIC):
                field.source = DYNAMIC[index]
            elif type == -1:
                field.source = "NONE"
            else:
                raise AibtError("A variable of an unknown type %d" % type)
        elif kind == "str":
            field.text = value
        elif kind == "float":
            field.real = value
        elif kind == "bool":
            field.flag = bool(value)
        else:
            field.number = value


def add_step(node, step, tree=None):
    item = node.steps.add()
    item.type = step.type
    if step.type == MATCH:
        field = item.fields.add()
        field.name, field.kind, field.text = "name", "str", step.values["name"]
    else:
        _fill(item.fields, STEPS[step.type], step.values, tree or Tree())
    return item


def add_condition(node, condition, tree=None):
    tree = tree or Tree()
    item = node.conditions.add()
    item.type = condition.type
    item.invert = bool(condition.modifiers & NOT)
    item.interrupt = bool(condition.modifiers & ABORT)
    item.weak = bool(condition.modifiers & WEAK)
    if condition.assign[0] == format.CONTEXT:
        item.assign = variable_name(condition.assign[1], tree.names)
    _fill(item.fields, CONDITIONS[condition.type], condition.values, tree)
    return item


def to_nodes(tree, target):
    """Replaces the nodes of a node tree with those of a tree"""
    if tree.root.conditions:
        raise AibtError("Trees with conditions on their first scope are not supported")
    target.nodes.clear()
    target.scene_entities.clear()
    for name in tree.references:
        target.scene_entities.add().name = name
    count = 0

    def new(kind):
        # Blender goes through the names to find a free one, which takes long when most are the same
        nonlocal count
        count += 1
        node = target.nodes.new(kind)
        node.name = "%s %d" % (node.bl_label, count)
        return node

    start = new(START)
    # Links are made at the end, as Blender goes through all the nodes at each change of one
    links = []
    stack = [(tree.root, start)]
    while stack:
        scope, node = stack.pop()
        for child in scope.scopes:
            branch = new(BRANCH)
            branch.label = child.label
            for condition in child.conditions:
                add_condition(branch, condition, tree)
            links.append((node, branch))
            stack.append((child, branch))
        if scope.steps:
            do = new(DO)
            for step in scope.steps:
                add_step(do, step, tree)
            links.append((node, do))
    arrange(target, links)
    for a, b in links:
        target.links.new(b.inputs[0], a.outputs[0])


# ----------------------------------------------------------------------------------------------------------------------
#    Layout
# ----------------------------------------------------------------------------------------------------------------------


def _height(node):
    """About how high a node is drawn, which Blender only knows once it has drawn it"""
    if node.bl_idname == START:
        return 60
    items = node.steps if node.bl_idname == DO else node.conditions
    extra = 45 if node.bl_idname == DO else 90
    return 115 + sum(30 if not item.show else extra + 22 * len(item.fields) for item in items)


def top(node):
    """How high a node is, with the frames that it is in"""
    y = 0
    while node:
        y += node.location.y
        node = node.parent
    return y


def structure(target, links=None):
    """The nodes that follow each node, by name and from top to bottom"""
    if links is None:
        # A reroute only passes on what it gets
        source = {link.to_node.name: link.from_node for link in target.links}
        links = []
        for link in target.links:
            if link.to_node.type == "REROUTE":
                continue
            node, seen = link.from_node, set()
            while node is not None and node.type == "REROUTE" and node.name not in seen:
                seen.add(node.name)
                node = source.get(node.name)
            if node is not None and node.type != "REROUTE":
                links.append((node, link.to_node))
        heights = {node.name: -top(node) for node in target.nodes}
        links.sort(key=lambda link: heights[link[1].name])
    after = {}
    for a, b in links:
        after.setdefault(a.name, []).append(b)
    return after


def arrange(target, links=None):
    after = structure(target, links)
    start = next((node for node in target.nodes if node.bl_idname == START), None)
    if start is None:
        return
    order, stack, seen = [], [start], {start.name}
    while stack:
        node = stack.pop()
        order.append(node)
        for child in after.get(node.name, ()):
            if child.name not in seen:
                seen.add(child.name)
                stack.append(child)
    # What follows a node needs the room of all of it, or that of the node itself if that is higher
    room = {}
    for node in reversed(order):
        children = after.get(node.name, ())
        below = sum(room[child.name] for child in children) + GAP_Y * max(len(children) - 1, 0)
        room[node.name] = max(_height(node), below)
    places = {start.name: (0.0, 0.0)}
    for node in target.nodes:
        if node.name in room:
            node.parent = None
    for node in order:
        x, y = places[node.name]
        x += node.width + GAP_X
        for child in after.get(node.name, ()):
            places[child.name] = x, y
            y -= room[child.name] + GAP_Y
    # At once, as Blender goes through all the nodes after each change of one
    locations = [0.0] * (2 * len(target.nodes))
    target.nodes.foreach_get("location", locations)
    for i, node in enumerate(target.nodes):
        if node.name in places:
            locations[2 * i : 2 * i + 2] = places[node.name]
    target.nodes.foreach_set("location", locations)


# ----------------------------------------------------------------------------------------------------------------------
#    From nodes
# ----------------------------------------------------------------------------------------------------------------------


class NodeError(AibtError):
    def __init__(self, node, message):
        super().__init__(message)
        self.node = node


def _names(node):
    """The names of the variables that a node uses"""
    items = {BRANCH: "conditions", DO: "steps"}.get(node.bl_idname)
    for item in getattr(node, items) if items else ():
        yield from (f.text.strip() for f in item.fields if f.kind == "var" and f.source == "VARIABLE")
        if node.bl_idname == BRANCH:
            yield item.assign.strip()


def _read(node, fields, variables, references):
    values = {}
    for field in fields:
        if field.kind == "var":
            name = field.text.strip()
            if field.source == "NONE":
                value = format.NO_VARIABLE
            elif field.source in DYNAMIC:
                value = (format.DYNAMIC, DYNAMIC.index(field.source))
            elif not name:
                raise NodeError(node, "The name of a variable or an entity of the scene is missing")
            elif field.source == "VARIABLE":
                value = (format.CONTEXT, variables.indices[name])
            else:
                if name not in references:
                    references.append(name)
                value = (format.SCENE, references.index(name))
        elif field.kind == "str":
            value = field.text
        elif field.kind == "float":
            value = field.real
        elif field.kind == "bool":
            value = int(field.flag)
        else:
            value = field.number
        values[field.name] = value
    return values


def from_nodes(source):
    """The tree that nodes show, and the node of each of its scopes by the ID of the scope"""
    starts = [node for node in source.nodes if node.bl_idname == START]
    if len(starts) != 1:
        raise AibtError("A tree needs one Start node" if not starts else "A tree can have only one Start node")
    after = structure(source)
    references = [entity.name for entity in source.scene_entities if entity.name]
    # In the order of the tree, for a tree to always get the same file
    order, stack = [], [starts[0]]
    while stack:
        node = stack.pop()
        order.append(node)
        stack.extend(reversed(after.get(node.name, ())))
    variables = Variables(name for node in order for name in _names(node))

    root = Scope()
    nodes = {id(root): starts[0]}
    stack = [(root, starts[0])]
    while stack:
        scope, node = stack.pop()
        following = after.get(node.name, ())
        if any(child.bl_idname == DO for child in following) and len(following) > 1:
            raise NodeError(node, "A branch can go on with either one Do or with more branches")
        for child in following:
            if child.bl_idname == BRANCH:
                conditions = []
                for c in child.conditions:
                    name = c.assign.strip()
                    conditions.append(
                        Condition(
                            c.type,
                            _read(child, c.fields, variables, references),
                            NOT * c.invert | ABORT * c.interrupt | WEAK * c.weak,
                            (format.CONTEXT, variables.indices[name]) if name else format.NO_VARIABLE,
                        )
                    )
                scope.scopes.append(Scope(conditions, label=child.label))
                nodes[id(scope.scopes[-1])] = child
                stack.append((scope.scopes[-1], child))
                continue
            for step in child.steps:
                scope.steps.append(Step(step.type, _read(child, step.fields, variables, references)))
            if len(child.steps) > 1 and any(step.type == MATCH for step in child.steps):
                raise NodeError(child, "A match has to be the only step")
    if len(variables.indices) and max(variables.indices.values()) >= format.VARIABLES:
        raise AibtError("A tree can have at most %d variables" % format.VARIABLES)
    names = {index: name for name, index in variables.indices.items()}
    tree = Tree(root, references, names)
    format.check(tree)
    return tree, nodes


# ----------------------------------------------------------------------------------------------------------------------
#    Checks
# ----------------------------------------------------------------------------------------------------------------------


def _variables(spec, values):
    return [values[name] for name, kind, _ in spec.fields if kind == "var"]


def warnings(tree):
    """What is likely a mistake, as pairs of a scope and a message"""
    found = []
    stack = [(tree.root, frozenset())]
    while stack:
        scope, known = stack.pop()
        for condition in scope.conditions:
            used = _variables(CONDITIONS[condition.type], condition.values)
            missing = {i for t, i in used if t == format.CONTEXT and i not in known}
            for index in sorted(missing):
                name = variable_name(index, tree.names)
                found.append((scope, "%s is used, but no condition before it saves to it" % name))
            if condition.assign[0] == format.CONTEXT:
                known |= {condition.assign[1]}
        for step in scope.steps:
            if step.type == MATCH:
                continue
            for index in sorted({i for t, i in _variables(STEPS[step.type], step.values) if t == format.CONTEXT}):
                if index not in known:
                    name = variable_name(index, tree.names)
                    found.append((scope, "%s is used, but no condition before it saves to it" % name))
        for i, child in enumerate(scope.scopes):
            if not child.conditions and child.steps and child.steps[0].type != MATCH and i + 1 < len(scope.scopes):
                found.append((child, "Has no conditions, so nothing below it is ever done"))
                break
        if not scope.scopes and not scope.steps:
            found.append((scope, "Nothing is done in this branch"))
        stack.extend((child, known) for child in scope.scopes)
    return found
