"""
Reads and writes behavior trees as the JSON of https://github.com/atampy25/hitman-behavior, which version 3 of Simple Mod
Framework takes, without Blender
"""

import json
import struct

from . import enums, format
from .format import ABORT, CONTEXT, DYNAMIC, NOT, SCENE, AibtError

WEAK = 4
VARIABLES = {SCENE: "SceneReference", CONTEXT: "Contextual", DYNAMIC: "Dynamic"}

# What it has before the names of enums. That of a sound is only there for the first
_PREFIXES = {
    "EVENTS": "AIET_",
    "SHARED_EVENTS": "AISET_",
    "GOALS": "AIG_",
    "SITUATIONS": "AIST_",
    "JOIN_REASONS": "AISJR_",
    "TENSIONS": "EGT_",
    "ENTITY_TYPES": "KET_",
    "ACTOR_TYPES": "eAT_",
    "ACTOR_RANKS": "AR_",
    "ACTOR_ROLES": "eActorRole_",
    "MODIFIERS": "AIM_",
    "CONVERSATIONS": "eCI_",
    "ROLES": "eCR_",
    "LEGAL_TYPES": "AILT_",
    "DEATH_CONTEXTS": "eADC_",
    "SCALE_CONTEXTS": "eASC_",
}
# The fields of what has other names there, in the same order
_STEP_FIELDS = {
    "Wait": "duration durationVariance",
    "WaitForStanding": "duration durationVariance",
    "WaitForItemHandled": "situation preferredDistance waitAfterHandledDuration waitAfterHandledDurationVariance",
    "PlayAct": "act target speak aievent duration durationVariance",
    "PlayReaction": "situation target isStandingDown averageDelay delayVariance useDiscreteVariance",
    "SpeakWait": "speak waitTime",
    "ConditionedConfiguredSpeak": "target condition speakTrue speakFalse",
    "ConditionedConfiguredAct": "target condition actTrue actFalse",
    "SpeakCustomOrDefaultDistractionAckSoundDef": "entity defaultSpeak waitTime",
    "SpeakCustomOrDefaultDistractionInvestigationSoundDef": "entity defaultSpeak waitTime",
    "SpeakCustomOrDefaultDistractionStndSoundDef": "entity defaultSpeak waitTime",
    "PlayConversation": "conversationType role target waitTime",
    "MoveToLocation": "location stoppingDistance locationMustBeVisible",
    "MoveToNPC": "npc distance",
    "MoveTo": "target facing useActual preferredDistance",
    "AlertedStand": "target duration durationVariance keepFacing targetMustBeVisible",
    "CuriousIdle": "object",
    "StashItem": "items itemStashes",
    "CautiousSearchPosition": "object",
    "StandAndAim": "entity shouldCrouch",
    "Aim": "target time",
    "MoveToAndPlayCombatPositionAct": "combatPosition precise",
    "MoveToAimingAndPlayCombatPositionAct": "combatPosition aimTarget precise",
    "RenewEvent": "entity eventType comment duration",
    "ExpireEvent": "a0 a1",
    "SetEventHandled": "a0 a1",
    "RenewSharedEvent": "a0 a1 a2",
    "ExpireSharedEvent": "a0 a1",
    "ExpireAllEvents": "a0 a1",
    "RenewGoal": "entity goalType comment",
    "ExpireGoal": "entity goalType comment",
    "RenewGoalOf": "entity entity2 goalType comment",
    "ExpireGoalOf": "entity entity2 goalType comment",
    "TransferKnownObjectPositions": "objects transferee",
    "WitnessAttack": "attackOrigin attackImpact",
    "StartDynamicEnforcer": "eventType",
    "StopDynamicEnforcer": "eventType",
    "StartRangeBasedDynamicEnforcer": "target eventType range",
    "StopRangeBasedDynamicEnforcerForLocation": "target eventType",
    "StopRangeBasedDynamicEnforcer": "eventType",
    "SetDistracted": "value",
    "IgnoreDistractions": "targets",
    "PerceptibleEntityNotifyWillReact": "actor entity",
    "PerceptibleEntityNotifyReacted": "actor entity",
    "PerceptibleEntityNotifyInvestigating": "actor entity",
    "PerceptibleEntityNotifyInvestigated": "actor entity",
    "PerceptibleEntityNotifyTerminate": "actor entity",
    "RequestSuitcaseAssistanceFaceToFace": "npcToRequest",
    "SetDialogSwitch_NPCID": "actor",
    "Log": "a0 drawBox",
}
_CONDITION_FIELDS = {
    "IsCurrent": "entity type andUnhandled",
    "Current": "type andUnhandled",
    "IsExpired": "target type time",
    "HasGoal": "type",
    "HasGoalOnTarget": "target type",
    "HasUnhandledGoal": "type",
    "MinExpired": "entity type time",
    "MaxExpired": "entity type time",
    "MinAge": "entity type age",
    "MaxAge": "entity type age",
    "IsSharedOlder": "entity type stype",
    "HasLongTermMemory": "targets",
    "IsSharedEventCurrent": "entity type",
    "SharedEventCurrent": "type",
    "IsSharedEventExpired": "entity type",
    "MinSharedEventExpired": "entity type time",
    "MaxSharedEventExpired": "entity type time",
    "MinSharedEventAge": "entity type age",
    "MaxSharedEventAge": "entity type age",
    "IsNull": "reference",
    "IsOfType": "entity type",
    "IsOfActorType": "entity type",
    "IsOfActorRank": "entity rank",
    "IsOfActorRole": "entity role",
    "IsActorRoleVIP": "actor",
    "IsActorDeafBlind": "actors",
    "IsActorAlive": "actors",
    "HasSameOutfit": "a0 a1",
    "IsItemLegalOnHitman": "item actor",
    "IsItemIllegalOnHitman": "item actor",
    "AreVisibleWeaponsIllegal": "actor",
    "AreVisibleWeaponsSuspicious": "actor",
    "IllegalWeaponDropped": "actor",
    "SuspiciousWeaponDropped": "actor",
    "IllegalWeaponPickedUp": "actor",
    "SuspiciousWeaponPickedUp": "actor",
    "ThrownBy": "item",
    "GetItemBeingThrownBy": "character",
    "Owner": "item",
    "PreviousOwner": "item",
    "IsOwner": "item character",
    "IsPreviousOwner": "item character",
    "GetItemDroppedBy": "character",
    "BeingPickedUpBy": "item",
    "IsSuitcase": "items",
    "IsNotSuitcase": "items",
    "MinDistance": "a0 a1 a2",
    "MaxDistance": "a0 a1 a2",
    "MinActualDistance": "a0 a1 a2",
    "MaxActualDistance": "a0 a1 distance",
    "ActualInsideSlice": "a0 a1 angle coneWidth",
    "MaxDistanceToKnownPosition": "a maxDistance",
    "IsDistanceFromKnownToActualLessThan": "knownEntity distance",
    "SituationFromTarget": "type targets",
    "MinSituationAge": "situation minAge",
    "IsSituationOlderThanSharedEvent": "situation entity sharedEvent",
    "HasOrder": "situation order",
    "HasPendingOrder": "situation order",
    "CanDistractionEscalateTo": "target newDistraction",
    "CanReactToDistractionType": "distractionType",
    "IsHighestPriorityTypeToInvestigate": "target distractionType",
    "IsHighestPriorityTypeToInvestigateFor": "otherNpc distractionType",
    "IsHighestPriorityTypeToReact": "target distractionType",
    "IsDistractionNewerThanCurrentOne": "distraction",
    "ShouldDistractionDiscardNewOcurrences": "distraction",
    "IsDistractionInterruptableByNewOcurrences": "distraction",
    "IsSameDistractionTypeAsTheCurrentOne": "distraction",
    "PerceptibleEntityEndAfterReact": "entity",
    "PerceptibleEntityEndAfterMoveTo": "entity",
    "IsValidForSuitcaseAssistance": "npc",
    "IsDistractionTargetBeingHandled": "distractionTarget",
    "IsInSniperIsland": "a0",
    "IntRuntimeParamEqualsTo": "paramName value",
    "GetRandomFightTarget": "combatPosition",
    "IsCombatPositionActReady": "combatPosition",
    "CurrentSetpieceVisualDistractions": "entity",
    "CurrentSetpieceSoundDistractions": "entity",
    "IsRealCombatSituation": "combatSituations",
    "RemoveSituationsWithDesiredNumberOfCombatants": "combatSituations",
    "RemoveCombatSituationsStandingDown": "combatSituations",
    "CombatSituationsThatCanDiscardCombatants": "combatSituations",
    "CombatSituationsStandingDown": "combatSituations",
    "HasCombatFightOrder": "combatSituation",
}


def _camel(name):
    first, *others = name.split("_")
    return first + "".join(word.capitalize() for word in others)


def _enum(kind):
    """The names of an enum there by value. A speed is a number"""
    if kind not in _PREFIXES and kind != "SOUNDS":
        return None
    names = {}
    for value, name in getattr(enums, kind).items():
        prefix = _PREFIXES[kind] if kind != "SOUNDS" else "_" if value == 0 else ""
        names[value] = prefix + name
    return names


def _short(value):
    """The number with the fewest digits that is the same in 32 bits"""
    for digits in range(6, 9):
        short = float("%.*g" % (digits, value))
        if struct.pack("<f", short) == struct.pack("<f", value):
            return short
    return value


def _fields(spec, others):
    names = others[spec.name].split() if spec.name in others else [_camel(name) for name, _, _ in spec.fields]
    return [(there, name, kind) for there, (name, kind, _) in zip(names, spec.fields)]


# ----------------------------------------------------------------------------------------------------------------------
#    Writing
# ----------------------------------------------------------------------------------------------------------------------


def _variable(tree, variable):
    kind, index = variable
    if kind not in VARIABLES:
        return {"type": "None"}
    names = {SCENE: tree.references, DYNAMIC: format.DYNAMIC_NAMES}.get(kind)
    return {"type": VARIABLES[kind], "value": names[index] if names else index}


def _data(tree, spec, others, values):
    data = {}
    for there, name, kind in _fields(spec, others):
        value = values[name]
        if kind == "var":
            value = _variable(tree, value)
        elif kind == "float":
            # As few digits as give the same 32 bits
            value = _short(value)
        elif kind == "bool":
            value = int(value)
        elif kind != "str":
            names = _enum(kind)
            if names is not None:
                if value not in names:
                    raise AibtError("%s has a value that the JSON has no name for: %d" % (spec.name, value))
                value = names[value]
        data[there] = value
    return {"type": spec.name, "data": data or None}


def _condition(tree, condition):
    out = {name: True for name, bit in (("not", NOT), ("abort", ABORT), ("weak", WEAK)) if condition.modifiers & bit}
    if condition.assign != format.NO_VARIABLE:
        out["assignTo"] = _variable(tree, condition.assign)
    out.update(_data(tree, format.CONDITIONS[condition.type], _CONDITION_FIELDS, condition.values))
    return out


def _step(tree, step):
    if step.type == format.MATCH:
        return {"type": "Match", "data": step.values["name"]}
    return {"type": "Behavior", "data": _data(tree, format.STEPS[step.type], _STEP_FIELDS, step.values)}


def write(tree):
    format.check(tree)
    root = None
    stack = [(tree.root, None)]
    while stack:
        scope, parent = stack.pop()
        out = {"conditions": [_condition(tree, c) for c in scope.conditions], "behaviors": []}
        if parent is None:
            # The end of the tree, which is always the root in those of the game
            root = {"isEnd": True, **out}
            out = root
        else:
            parent.append({"type": "Scope", "data": out})
        steps = [_step(tree, step) for step in scope.steps]
        out["behaviors"] += steps if len(steps) < 2 else [{"type": "Sequence", "data": steps}]
        stack.extend((child, out["behaviors"]) for child in reversed(scope.scopes))
    return json.dumps({"root": root}, indent="\t", ensure_ascii=False)


# ----------------------------------------------------------------------------------------------------------------------
#    Reading
# ----------------------------------------------------------------------------------------------------------------------


class _Reader:
    def __init__(self):
        self.references = []

    def variable(self, value):
        kind = next((kind for kind, name in VARIABLES.items() if name == value["type"]), None)
        if kind is None:
            if value["type"] != "None":
                raise AibtError("There is no variable of the type %s" % value["type"])
            return format.NO_VARIABLE
        index = value["value"]
        if kind == SCENE:
            if index not in self.references:
                self.references.append(index)
            index = self.references.index(index)
        elif kind == DYNAMIC:
            index = format.DYNAMIC_NAMES.index(index)
        return kind, index

    def values(self, spec, others, data):
        values = {}
        for there, name, kind in _fields(spec, others):
            value = data[there]
            names = _enum(kind) if kind not in format.SIZES else None
            if kind == "var":
                value = self.variable(value)
            elif names is not None:
                value = next((number for number, name in names.items() if name == value), None)
                if value is None:
                    raise AibtError("%s can't have the value %s" % (spec.name, data[there]))
            values[name] = value if kind != "float" else float(value)
        return values

    def item(self, kind, ids, specs, others, item):
        if item["type"] not in ids:
            raise AibtError("%s is not supported" % item["type"])
        type = ids[item["type"]]
        return kind(type, self.values(specs[type], others, item.get("data") or {}))

    def condition(self, item):
        ids = format.CONDITION_IDS
        condition = self.item(format.Condition, ids, format.CONDITIONS, _CONDITION_FIELDS, item)
        condition.modifiers = sum(
            bit for name, bit in (("not", NOT), ("abort", ABORT), ("weak", WEAK)) if item.get(name)
        )
        condition.assign = self.variable(item.get("assignTo") or {"type": "None"})
        return condition

    def step(self, item):
        if item["type"] == "Match":
            return format.Step(format.MATCH, {"name": item["data"]})
        if item["type"] != "Behavior":
            raise AibtError("A sequence can only have behaviors")
        return self.item(format.Step, format.STEP_IDS, format.STEPS, _STEP_FIELDS, item["data"])

    def tree(self, data):
        root = format.Scope()
        stack = [(root, data["root"])]
        while stack:
            scope, item = stack.pop()
            scope.conditions = [self.condition(condition) for condition in item["conditions"]]
            children = []
            for node in item["behaviors"]:
                if node["type"] == "Scope":
                    scope.scopes.append(format.Scope())
                    children.append((scope.scopes[-1], node["data"]))
                elif node["type"] == "Sequence":
                    scope.steps += [self.step(step) for step in node["data"]]
                else:
                    scope.steps.append(self.step(node))
            stack.extend(reversed(children))
        return format.Tree(root, self.references)


def read(text):
    try:
        tree = _Reader().tree(json.loads(text))
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        raise AibtError("This is not the JSON of a behavior tree, or it is damaged") from None
    format.check(tree)
    return tree
