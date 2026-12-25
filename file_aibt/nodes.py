"""The node editor for behavior trees"""

import re

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    StringProperty,
)

from . import convert, enums, format

TREE = "AibtNodeTree"
SOCKET = "AibtSocket"
CUSTOM_PATH = "[assembly:/ai/behaviortrees/custom/%s.aibt]"

# Where the behaviors of a scene go in the tree of the game's NPCs, from first to last
MATCHES = (
    ("BT_OVERRIDE_ALL", "Before Everything", "Even before combat"),
    ("BT_OVERRIDE", "Before Combat", "Before all but close combat"),
    ("BT_OVERRIDE_CAUTIOUS", "After Combat", "After combat, and before searching"),
    ("BT_OVERRIDE_CURIOUS", "Before Distractions", "After searching, and before distractions"),
    ("BT_OVERRIDE_STANDING", "After Distractions", "After most reactions"),
    ("BT_AMBIENCE", "Ambience", "Only when there is nothing to react to"),
)

SOURCES = (
    ("NONE", "None", "Nothing"),
    ("VARIABLE", "Variable", "What a condition has saved to a variable"),
    ("ME", "Me", "The actor who has the tree"),
    ("HITMAN", "Hitman", "Agent 47"),
    ("IN_SIGHT", "In Sight", "All that the actor sees"),
    ("RECENTLY_IN_SIGHT", "Recently in Sight", "All that the actor has seen a short while ago"),
    ("SOUNDS", "Sounds", "All that the actor hears"),
    ("SCENE", "Scene Entity", "An entity of the scene, which the entity of the tree has as a property"),
)

COMMON_STEPS = (
    "AlertedStand",
    "Wait",
    "MoveToTargetActualPosition",
    "FollowTargetKnownPosition",
    "MoveToLocation",
    "MoveTo",
    "PlayAnimation",
    "PlayAct",
    "Speak",
    "RenewEvent",
    "SetEventHandled",
    "SetTension",
    "Aim",
    "Shoot",
    "Match",
)
COMMON_CONDITIONS = (
    "IsCurrent", "Current", "IsExpired", "IsSharedEventCurrent", "MinActualDistance", "MaxActualDistance", "IsOfType",
    "IsOfActorType", "IsEqual", "HasTension", "HasGoal", "InSituation",
)  # fmt: skip


def words(name):
    """AlertedStand as Alerted Stand"""
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name).replace("_", " ")
    return name[:1].upper() + name[1:]


def step_name(type):
    return words(enums.BEHAVIORS.get(type, str(type)))


def condition_name(type):
    return words(enums.CONDITIONS.get(type, str(type)))


def _spec(owner):
    return (format.CONDITIONS if isinstance(owner, AibtCondition) else format.STEPS).get(owner.type)


# ----------------------------------------------------------------------------------------------------------------------
#    Values
# ----------------------------------------------------------------------------------------------------------------------


class AibtField(bpy.types.PropertyGroup):
    # name is that in format.py
    kind: StringProperty()
    number: IntProperty(name="Value")
    real: FloatProperty(name="Value", precision=2, step=10)
    flag: BoolProperty(name="Value")
    text: StringProperty(name="Value", description="The name of a variable or of an entity, or a text")
    source: EnumProperty(name="Of", items=SOURCES)

    def summary(self):
        if self.kind == "var":
            if self.source in ("VARIABLE", "SCENE"):
                return self.text or "?"
            return next(name for value, name, _ in SOURCES if value == self.source)
        if self.kind == "str":
            return '"%s"' % self.text
        if self.kind == "float":
            return "%g" % round(self.real, 3)
        if self.kind == "bool":
            return "Yes" if self.flag else "No"
        if self.kind.isupper():
            return words(getattr(enums, self.kind).get(self.number, str(self.number)))
        return str(self.number)


class AibtCondition(bpy.types.PropertyGroup):
    type: IntProperty()
    show: BoolProperty(name="Edit", description="Show the values of the condition", default=False)
    invert: BoolProperty(name="Not", description="Hold when the condition is not true")
    interrupt: BoolProperty(
        name="Interrupt",
        description="Stop what the actor does in this branch as soon as this no longer holds. "
        "Without it a step that has begun may go on until it is done",
    )
    weak: BoolProperty(name="Weak", description="No tree of the game has this", default=False)
    assign: StringProperty(
        name="Save to",
        description="The variable that gets who or what the condition was true for, for what comes after it",
    )
    fields: CollectionProperty(type=AibtField)

    def summary(self):
        values = ", ".join(field.summary() for field in self.fields)
        text = ("Not " if self.invert else "") + condition_name(self.type) + (": " + values if values else "")
        return text + ("  \u2192 " + self.assign if self.assign else "")


class AibtStep(bpy.types.PropertyGroup):
    type: IntProperty()
    show: BoolProperty(name="Edit", description="Show the values of the step", default=False)
    fields: CollectionProperty(type=AibtField)

    def summary(self):
        values = ", ".join(field.summary() for field in self.fields)
        return step_name(self.type) + (": " + values if values else "")

    def icon(self):
        if self.type == format.MATCH:
            return "LINKED"
        return "SETTINGS" if self.type >= format.FIRST_COMMAND else "PLAY"


class AibtSceneEntity(bpy.types.PropertyGroup):
    name: StringProperty(name="Name", description="The name of the property that the entity of the tree has for it")


def _draw_field(layout, field, spec, item, index):
    label = words(field.name)
    split = layout.split(factor=0.36, align=True)
    split.label(text=label)
    row = split.row(align=True)
    if field.kind == "var":
        row.prop(field, "source", text="")
        if field.source in ("VARIABLE", "SCENE"):
            row.prop(field, "text", text="")
    elif field.kind == "str":
        row.prop(field, "text", text="")
        if spec is None:
            row.context_pointer_set("aibt_field", field)
            row.menu("AIBT_MT_match", text="", icon="DOWNARROW_HLT")
    elif field.kind == "float":
        row.prop(field, "real", text="")
    elif field.kind == "bool":
        row.prop(field, "flag", text="Yes" if field.flag else "No", toggle=True)
    elif field.kind.isupper():
        choose = row.operator("aibt.choose_value", text=field.summary(), icon="VIEWZOOM")
        choose.kind, choose.item, choose.field = field.kind, item, index
    else:
        row.prop(field, "number", text="")


def _draw_item(layout, item, index, icon):
    """The line of a condition or a step, and its values when it is open. Returns where to put more, or None"""
    box = layout.box().column(align=True)
    row = box.row(align=True)
    row.prop(item, "show", text="", icon="TRIA_DOWN" if item.show else "TRIA_RIGHT", emboss=False)
    row.label(text=item.summary(), icon=icon)
    if not item.show:
        return None
    for icon, action in (("TRIA_UP", "UP"), ("TRIA_DOWN", "DOWN"), ("X", "REMOVE")):
        button = row.operator("aibt.edit_item", text="", icon=icon, emboss=False)
        button.index, button.action = index, action
    spec = _spec(item)
    for i, field in enumerate(item.fields):
        _draw_field(box, field, spec, index, i)
    return box


# ----------------------------------------------------------------------------------------------------------------------
#    Nodes
# ----------------------------------------------------------------------------------------------------------------------


class AibtNodeTree(bpy.types.NodeTree):
    """Decide what NPCs do"""

    bl_idname = TREE
    bl_label = "AI Behavior Tree"
    bl_icon = "OUTLINER_OB_ARMATURE"

    path: StringProperty(
        name="Path",
        description="The IOI path of the tree, which the game finds it by. A name is that of a custom tree",
    )
    resource: StringProperty(name="Resource", description="The hash of the file that the tree was imported from")
    match: EnumProperty(
        name="When",
        description="What the behavior tree of the game's NPCs still does before this one, for a tree in a scene",
        items=MATCHES,
        default="BT_OVERRIDE",
    )
    scene_entities: CollectionProperty(type=AibtSceneEntity)

    def ioi_path(self):
        path = self.path.strip()
        return CUSTOM_PATH % path.lower() if path and not path.startswith("[") else path


class AibtSocket(bpy.types.NodeSocket):
    bl_idname = SOCKET
    bl_label = "Behavior"
    color = (0.8, 0.8, 0.8, 1.0)

    def draw(self, context, layout, node, text):
        layout.label(text=text)

    # Before Blender 4.0
    def draw_color(self, context, node):
        return self.color

    @classmethod
    def draw_color_simple(cls):
        return cls.color


class AibtNode:
    problem: StringProperty()

    @classmethod
    def poll(cls, tree):
        return tree.bl_idname == TREE

    def _color(self, color):
        self.use_custom_color = True
        self.color = color

    def _draw_problem(self, layout):
        if self.problem:
            layout.label(text=self.problem, icon="ERROR")


class AibtStartNode(AibtNode, bpy.types.Node):
    """Where the tree begins"""

    bl_idname = convert.START
    bl_label = "Start"

    problem: StringProperty()

    def init(self, context):
        self.outputs.new(SOCKET, "Branches")
        self._color((0.25, 0.25, 0.25))

    def draw_buttons(self, context, layout):
        self._draw_problem(layout)


class AibtBranchNode(AibtNode, bpy.types.Node):
    """
    Goes on with what is linked to it when all its conditions hold. Of several branches the actor takes the highest that
    has something to do
    """

    bl_idname = convert.BRANCH
    bl_label = "Branch"
    bl_width_max = 1000

    problem: StringProperty()
    conditions: CollectionProperty(type=AibtCondition)

    def init(self, context):
        self.inputs.new(SOCKET, "In")
        self.outputs.new(SOCKET, "Then")
        self.width = 330
        self._color((0.16, 0.27, 0.42))

    def draw_label(self):
        return "Branch" if self.conditions else "Otherwise"

    def draw_buttons(self, context, layout):
        self._draw_problem(layout)
        for i, condition in enumerate(self.conditions):
            box = _draw_item(layout, condition, i, "CANCEL" if condition.interrupt else "NONE")
            if box is None:
                continue
            split = box.split(factor=0.36, align=True)
            split.label(text="Save to")
            split.prop(condition, "assign", text="")
            row = box.row(align=True)
            row.prop(condition, "invert", toggle=True)
            row.prop(condition, "interrupt", toggle=True)
        layout.menu("AIBT_MT_add_condition", icon="ADD")


class AibtDoNode(AibtNode, bpy.types.Node):
    """What the actor does, one step after the other"""

    bl_idname = convert.DO
    bl_label = "Do"
    bl_width_max = 1000

    problem: StringProperty()
    steps: CollectionProperty(type=AibtStep)

    def init(self, context):
        self.inputs.new(SOCKET, "In")
        self.width = 380
        self._color((0.17, 0.35, 0.2))

    def draw_buttons(self, context, layout):
        self._draw_problem(layout)
        for i, step in enumerate(self.steps):
            _draw_item(layout, step, i, step.icon())
        layout.menu("AIBT_MT_add_step", icon="ADD")


# ----------------------------------------------------------------------------------------------------------------------
#    Editing
# ----------------------------------------------------------------------------------------------------------------------


def edited(context):
    """The behavior tree in the node editor that is used, or None"""
    space = context.space_data
    tree = getattr(space, "edit_tree", None) if space and space.type == "NODE_EDITOR" else None
    return tree if tree is not None and tree.bl_idname == TREE else None


class TreeOperator:
    @classmethod
    def poll(cls, context):
        return edited(context) is not None


def _node(context):
    """The node that a button is in"""
    return getattr(context, "node", None) or context.active_node


def _node_items(node):
    return node.steps if node.bl_idname == convert.DO else node.conditions


# Blender needs the texts of the items of an enum to be kept
_items = {}


def _enum_items(kind):
    if kind not in _items:
        names = getattr(enums, kind, {})
        _items[kind] = [(str(v), words(n), n, v) for v, n in sorted(names.items(), key=lambda i: i[1].lower())]
    return _items[kind] or [("0", "0", "", 0)]


class AIBT_OT_choose_value(TreeOperator, bpy.types.Operator):
    """Search for a value"""

    bl_idname = "aibt.choose_value"
    bl_label = "Choose Value"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}
    bl_property = "value"

    node: StringProperty()
    kind: StringProperty()
    item: IntProperty()
    field: IntProperty()
    value: EnumProperty(items=lambda self, context: _enum_items(self.kind))

    def invoke(self, context, event):
        self.node = _node(context).name
        context.window_manager.invoke_search_popup(self)
        return {"FINISHED"}

    def execute(self, context):
        _node_items(edited(context).nodes[self.node])[self.item].fields[self.field].number = int(self.value)
        context.area.tag_redraw()
        return {"FINISHED"}


def _type_items(specs, name, extra=()):
    def items(self, context):
        if name not in _items:
            found = sorted((words(spec.name), value, spec.name) for value, spec in specs.items())
            _items[name] = [(str(v), text, tip, v) for text, v, tip in found] + list(extra)
        return _items[name]

    return items


class AIBT_OT_add_condition(TreeOperator, bpy.types.Operator):
    """Add a condition to the branch"""

    bl_idname = "aibt.add_condition"
    bl_label = "Add Condition"
    bl_options = {"REGISTER", "UNDO"}
    bl_property = "type"

    node: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    search: BoolProperty(options={"HIDDEN", "SKIP_SAVE"})
    type: EnumProperty(name="Condition", items=_type_items(format.CONDITIONS, "conditions"))

    def invoke(self, context, event):
        node = _node(context)
        if node is None or node.bl_idname != convert.BRANCH:
            self.report({"ERROR"}, "Select a branch to add the condition to")
            return {"CANCELLED"}
        self.node = node.name
        if self.search:
            context.window_manager.invoke_search_popup(self)
            return {"FINISHED"}
        return self.execute(context)

    def execute(self, context):
        node = edited(context).nodes.get(self.node) or _node(context)
        if node is None or node.bl_idname != convert.BRANCH:
            return {"CANCELLED"}
        convert.add_condition(node, format.Condition(int(self.type))).show = True
        context.area.tag_redraw()
        return {"FINISHED"}


class AIBT_OT_add_step(TreeOperator, bpy.types.Operator):
    """Add a step to the Do node"""

    bl_idname = "aibt.add_step"
    bl_label = "Add Step"
    bl_options = {"REGISTER", "UNDO"}
    bl_property = "type"

    node: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    search: BoolProperty(options={"HIDDEN", "SKIP_SAVE"})
    type: EnumProperty(
        name="Step",
        items=_type_items(format.STEPS, "steps", [(str(format.MATCH), "Match", "Match", format.MATCH)]),
    )

    def invoke(self, context, event):
        node = _node(context)
        if node is None or node.bl_idname != convert.DO:
            self.report({"ERROR"}, "Select a Do node to add the step to")
            return {"CANCELLED"}
        self.node = node.name
        if self.search:
            context.window_manager.invoke_search_popup(self)
            return {"FINISHED"}
        return self.execute(context)

    def execute(self, context):
        node = edited(context).nodes.get(self.node) or _node(context)
        if node is None or node.bl_idname != convert.DO:
            return {"CANCELLED"}
        type = int(self.type)
        values = {"name": "BT_AMBIENCE"} if type == format.MATCH else None
        convert.add_step(node, format.Step(type, values)).show = True
        context.area.tag_redraw()
        return {"FINISHED"}


class AIBT_OT_edit_item(TreeOperator, bpy.types.Operator):
    """Move or remove the condition or step. They go from top to bottom"""

    bl_idname = "aibt.edit_item"
    bl_label = "Edit"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    index: IntProperty()
    action: EnumProperty(items=[(a, a.title(), "") for a in ("UP", "DOWN", "REMOVE")])

    def execute(self, context):
        items = _node_items(_node(context))
        if self.action == "REMOVE":
            items.remove(self.index)
        else:
            to = self.index + (1 if self.action == "DOWN" else -1)
            if 0 <= to < len(items):
                items.move(self.index, to)
        return {"FINISHED"}


class AIBT_OT_add_node(TreeOperator, bpy.types.Operator):
    """Add a node. It is linked to the active node, if it can go on with it"""

    bl_idname = "aibt.add_node"
    bl_label = "Add Node"
    bl_options = {"REGISTER", "UNDO"}

    kind: EnumProperty(
        items=[(convert.START, "Start", ""), (convert.BRANCH, "Branch", ""), (convert.DO, "Do", "")],
        options={"HIDDEN", "SKIP_SAVE"},
    )
    location: FloatVectorProperty(size=2, options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, event):
        space = context.space_data
        if context.region.type == "WINDOW":
            space.cursor_location_from_region(event.mouse_region_x, event.mouse_region_y)
        self.location = space.cursor_location
        return self.execute(context)

    def execute(self, context):
        tree = edited(context)
        before = tree.nodes.active
        node = tree.nodes.new(self.kind)
        node.location = self.location
        if before is not None and before.select and before.outputs and node.inputs:
            linked = {link.to_node.bl_idname for link in tree.links if link.from_node == before}
            if not linked or linked == {convert.BRANCH} == {self.kind}:
                tree.links.new(node.inputs[0], before.outputs[0])
        for other in tree.nodes:
            other.select = other == node
        tree.nodes.active = node
        context.area.tag_redraw()
        return {"FINISHED"}


class AIBT_OT_set_match(TreeOperator, bpy.types.Operator):
    """Use this name"""

    bl_idname = "aibt.set_match"
    bl_label = "Set Match"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    name: StringProperty()

    def execute(self, context):
        context.aibt_field.text = self.name
        return {"FINISHED"}


class AIBT_OT_edit_scene_entity(TreeOperator, bpy.types.Operator):
    """Add or remove an entity of the scene that the tree can use"""

    bl_idname = "aibt.edit_scene_entity"
    bl_label = "Edit Scene Entity"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    index: IntProperty(default=-1)

    def execute(self, context):
        entities = edited(context).scene_entities
        if self.index < 0:
            entities.add().name = "Entity%d" % (len(entities) + 1)
        else:
            entities.remove(self.index)
        return {"FINISHED"}


class AIBT_OT_arrange(TreeOperator, bpy.types.Operator):
    """Lay out the nodes. The branches keep their order"""

    bl_idname = "aibt.arrange"
    bl_label = "Arrange"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        convert.arrange(edited(context))
        return {"FINISHED"}


def check(tree):
    """Marks the nodes that have a problem. Returns the first error, or None, and the number of warnings"""
    for node in tree.nodes:
        if node.bl_idname in (convert.START, convert.BRANCH, convert.DO) and node.problem:
            node.problem = ""
    try:
        result, nodes = convert.from_nodes(tree)
    except format.AibtError as error:
        if isinstance(error, convert.NodeError):
            error.node.problem = str(error)
        return str(error), 0
    found = convert.warnings(result)
    for scope, message in found:
        nodes[id(scope)].problem = message
    return None, len(found)


class AIBT_OT_check(TreeOperator, bpy.types.Operator):
    """Look for mistakes in the tree, and mark the nodes that have them"""

    bl_idname = "aibt.check"
    bl_label = "Check"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        tree = edited(context)
        error, count = check(tree)
        if error:
            self.report({"ERROR"}, error)
            return {"FINISHED"}
        marked = [node for node in tree.nodes if getattr(node, "problem", "")]
        for node in tree.nodes:
            node.select = node in marked
        if marked:
            tree.nodes.active = marked[0]
            self.report({"WARNING"}, "%d things to look at, in the selected nodes" % count)
        else:
            self.report({"INFO"}, "No mistakes were found")
        return {"FINISHED"}


# ----------------------------------------------------------------------------------------------------------------------
#    Menus and panels
# ----------------------------------------------------------------------------------------------------------------------


class AIBT_MT_match(bpy.types.Menu):
    bl_label = "Name"

    def draw(self, context):
        for value, name, _ in MATCHES:
            self.layout.operator("aibt.set_match", text="%s (%s)" % (value, name)).name = value


class AIBT_MT_add_condition(bpy.types.Menu):
    bl_label = "Add Condition"

    def draw(self, context):
        layout = self.layout
        layout.operator_context = "INVOKE_DEFAULT"
        layout.operator("aibt.add_condition", text="Search...", icon="VIEWZOOM").search = True
        layout.separator()
        for name in COMMON_CONDITIONS:
            layout.operator("aibt.add_condition", text=words(name)).type = str(format.CONDITION_IDS[name])


class AIBT_MT_add_step(bpy.types.Menu):
    bl_label = "Add Step"

    def draw(self, context):
        layout = self.layout
        layout.operator_context = "INVOKE_DEFAULT"
        layout.operator("aibt.add_step", text="Search...", icon="VIEWZOOM").search = True
        layout.separator()
        for name in COMMON_STEPS:
            layout.operator("aibt.add_step", text=words(name)).type = str(format.STEP_IDS[name])


class AIBT_MT_tree(bpy.types.Menu):
    bl_label = "Behavior Tree"

    def draw(self, context):
        layout = self.layout
        layout.operator_context = "INVOKE_DEFAULT"
        layout.operator_menu_enum("aibt.new_tree", "example", text="New", icon="ADD")
        layout.separator()
        layout.operator("import_scene.glacier_aibt", text="Import...", icon="IMPORT")
        layout.operator_menu_enum("aibt.import_game", "tree", text="Import from the Game")
        layout.operator("export_scene.glacier_aibt", text="Export...", icon="EXPORT")
        layout.operator("export_scene.glacier_aibt_text", text="Export Text...", icon="EXPORT")
        layout.separator()
        layout.operator("aibt.check", icon="CHECKMARK")
        layout.operator("aibt.arrange", icon="NODETREE")
        layout.operator("aibt.copy_entities", icon="COPYDOWN")


def _draw_header(self, context):
    if getattr(context.space_data, "tree_type", "") == TREE:
        self.layout.menu("AIBT_MT_tree")


def _draw_add(self, context):
    if edited(context) is None:
        return
    layout = self.layout
    layout.operator_context = "INVOKE_DEFAULT"
    layout.operator("aibt.add_node", text="Branch").kind = convert.BRANCH
    layout.operator("aibt.add_node", text="Do").kind = convert.DO
    layout.operator("aibt.add_node", text="Start").kind = convert.START


class AIBT_PT_tree(bpy.types.Panel):
    bl_label = "Behavior Tree"
    bl_space_type = "NODE_EDITOR"
    bl_region_type = "UI"
    bl_category = "Glacier"

    @classmethod
    def poll(cls, context):
        return edited(context) is not None

    def draw(self, context):
        tree = edited(context)
        layout = self.layout
        layout.prop(tree, "path")
        if tree.ioi_path():
            layout.label(text=format.resource_id(tree.ioi_path() + ".pc_aibz") + ".AIBZ")
        layout.prop(tree, "match")
        layout.label(text="Entities of the Scene:")
        for i, entity in enumerate(tree.scene_entities):
            row = layout.row(align=True)
            row.prop(entity, "name", text="")
            row.operator("aibt.edit_scene_entity", text="", icon="X").index = i
        layout.operator("aibt.edit_scene_entity", text="Add Entity", icon="ADD").index = -1
        row = layout.row(align=True)
        row.operator("aibt.check", icon="CHECKMARK")
        row.operator("aibt.arrange", icon="NODETREE")
        layout.operator("export_scene.glacier_aibt", text="Export...", icon="EXPORT")
        layout.operator("export_scene.glacier_aibt_text", text="Export Text...", icon="EXPORT")
        layout.operator("aibt.copy_entities", icon="COPYDOWN")


classes = [
    AibtField,
    AibtCondition,
    AibtStep,
    AibtSceneEntity,
    AibtNodeTree,
    AibtSocket,
    AibtStartNode,
    AibtBranchNode,
    AibtDoNode,
    AIBT_OT_choose_value,
    AIBT_OT_add_condition,
    AIBT_OT_add_step,
    AIBT_OT_edit_item,
    AIBT_OT_add_node,
    AIBT_OT_set_match,
    AIBT_OT_edit_scene_entity,
    AIBT_OT_arrange,
    AIBT_OT_check,
    AIBT_MT_match,
    AIBT_MT_add_condition,
    AIBT_MT_add_step,
    AIBT_MT_tree,
    AIBT_PT_tree,
]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.NODE_MT_editor_menus.append(_draw_header)
    bpy.types.NODE_MT_add.append(_draw_add)


def unregister():
    bpy.types.NODE_MT_add.remove(_draw_add)
    bpy.types.NODE_MT_editor_menus.remove(_draw_header)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
