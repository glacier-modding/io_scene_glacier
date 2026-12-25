"""
Reads and writes behavior trees as the text of https://github.com/atampy25/hitman-behavior, without Blender. Version 3 of
Simple Mod Framework takes it as a behavior.txt file, and GlacierKit extracts it: the path or hash of the tree, a line with
---, and a line for every scope and step.
"""

import math
import re
import struct

from . import enums, format
from .format import ABORT, CONTEXT, DYNAMIC, NOT, SCENE, AibtError

WEAK = 4
VARIABLES = {SCENE: "ref", CONTEXT: "var", DYNAMIC: "dynamic"}
SEPARATOR = "---"

# What the game has before the names of enums. The text only has that of a situation, and can be read with that of others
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


def _enum(kind):
    """The names of an enum in the text by value. A speed is a number"""
    if kind not in _PREFIXES and kind != "SOUNDS":
        return None
    names = {}
    for value, name in getattr(enums, kind).items():
        if kind == "SITUATIONS":
            name = _PREFIXES[kind] + name
        elif kind == "SOUNDS":
            name = "_" + name if value == 0 else name
        elif name.isupper():
            name = "".join(word.capitalize() for word in name.split("_"))
        names[value] = name
    return names


def _short(value):
    """The number with the fewest digits that is the same in 32 bits"""
    for digits in range(6, 9):
        short = float("%.*g" % (digits, value))
        if struct.pack("<f", short) == struct.pack("<f", value):
            return short
    return value


def _fields(spec, others):
    """The name in the text, the name here and the kind of every field"""
    names = [name for name, _, _ in spec.fields]
    if spec.name in others:
        names = [
            re.sub("[A-Z]|(?<=y)2", lambda match: "_" + match[0].lower(), name) for name in others[spec.name].split()
        ]
    return [(there, name, kind) for there, (name, kind, _) in zip(names, spec.fields)]


def _split(text):
    """What is between the commas that aren't in quotes or braces"""
    parts, start, depth, quoted = [], 0, 0, False
    for i, char in enumerate(text):
        if char == '"':
            quoted = not quoted
        elif not quoted:
            depth += (char == "{") - (char == "}")
            if char == "," and depth == 0:
                parts.append(text[start:i])
                start = i + 1
    parts.append(text[start:])
    return [part.strip() for part in parts if part.strip()]


# ----------------------------------------------------------------------------------------------------------------------
#    Writing
# ----------------------------------------------------------------------------------------------------------------------


def _checked(value, bad):
    """The text has no way to escape anything"""
    if bad:
        raise AibtError("The text of a behavior tree can't have this name or comment: %s" % value)
    return value


def _variable(tree, variable):
    kind, index = variable
    if kind not in VARIABLES:
        return "null"
    if kind == SCENE:
        name = tree.references[index]
        index = _checked(name, name != name.strip() or not name or re.search(r'[,{}"\r\n]| -> ', name))
    elif kind == DYNAMIC:
        index = format.DYNAMIC_NAMES[index]
    return "%s %s" % (VARIABLES[kind], index)


def _value(tree, spec, kind, value):
    if kind == "var":
        return _variable(tree, value)
    if kind == "str":
        text = '"%s"' % value
        return _checked(text, re.search(r"[\r\n]", value) or _split("%s, b" % text) != [text, "b"])
    if kind == "float":
        if not math.isfinite(value):
            raise AibtError("%s has a number that the text can't have: %s" % (spec.name, value))
        return repr(_short(value))
    names = _enum(kind)
    if names is None:
        return str(int(value))
    if value not in names:
        raise AibtError("%s has a value that the text has no name for: %d" % (spec.name, value))
    return names[value]


def _item(tree, spec, others, values):
    fields = ["%s: %s" % (there, _value(tree, spec, kind, values[name])) for there, name, kind in _fields(spec, others)]
    return spec.name + (" { %s }" % ", ".join(fields) if fields else "")


def _condition(tree, condition):
    out = "".join(
        word for word, bit in (("WEAK ", WEAK), ("ABORT ", ABORT), ("NOT ", NOT)) if condition.modifiers & bit
    )
    item = _item(tree, format.CONDITIONS[condition.type], _CONDITION_FIELDS, condition.values)
    out += _checked(item, " -> " in item)
    if condition.assign != format.NO_VARIABLE:
        out += " -> " + _variable(tree, condition.assign)
    return out


def _step(tree, step):
    if step.type == format.MATCH:
        name = step.values["name"]
        return "MATCH " + _checked(name, name != name.strip() or not name or re.search(r"[\r\n]", name))
    return "BEHAVIOR " + _item(tree, format.STEPS[step.type], _STEP_FIELDS, step.values)


def write(tree, resource):
    """resource is the path or hash of the tree"""
    format.check(tree)
    lines = [resource, SEPARATOR]
    stack = [(tree.root, 0)]
    while stack:
        scope, depth = stack.pop()
        # The end of the tree, which is always the root in those of the game
        name = "SCOPE" if depth else "SCOPE END"
        conditions = ", ".join(_condition(tree, condition) for condition in scope.conditions)
        lines.append("\t" * depth + name + (" " + conditions if conditions else ""))
        depth += 1
        in_sequence = len(scope.steps) > 1
        if in_sequence:
            lines.append("\t" * depth + "SEQUENCE")
        lines += ["\t" * (depth + in_sequence) + _step(tree, step) for step in scope.steps]
        stack.extend((child, depth) for child in reversed(scope.scopes))
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------------------------------------------------------
#    Reading
# ----------------------------------------------------------------------------------------------------------------------


class _Reader:
    def __init__(self):
        self.references = []

    def variable(self, text):
        if text == "null":
            return format.NO_VARIABLE
        word, _, index = text.partition(" ")
        kind = next((kind for kind, name in VARIABLES.items() if name == word), None)
        if kind == SCENE and index:
            if index not in self.references:
                self.references.append(index)
            return kind, self.references.index(index)
        if kind == DYNAMIC and index in format.DYNAMIC_NAMES:
            return kind, format.DYNAMIC_NAMES.index(index)
        if kind == CONTEXT and index.isdecimal():
            return kind, int(index)
        raise AibtError("There is no variable %s" % text)

    def value(self, kind, text):
        if kind == "var":
            return self.variable(text)
        if kind == "str":
            if len(text) < 2 or text[0] != '"' or text[-1] != '"':
                raise AibtError("%s has to be in quotes" % text)
            return text[1:-1]
        names = _enum(kind) if kind not in format.SIZES else None
        if names is not None:
            text = text.removeprefix(_PREFIXES.get(kind, "")) if kind != "SITUATIONS" else text
            value = next(
                (number for number, name in names.items() if text in (name, getattr(enums, kind)[number])), None
            )
            if value is None:
                raise AibtError("There is no value %s" % text)
            return value
        try:
            return float(text) if kind == "float" else int(text)
        except ValueError:
            raise AibtError("%s is not a number" % text) from None

    def item(self, kind, ids, specs, others, text):
        name, _, fields = text.partition(" {")
        if name not in ids:
            raise AibtError("%s is not supported" % name)
        if fields and not fields.endswith("}"):
            raise AibtError("%s has no } at its end" % name)
        found = {}
        for field in _split(fields[:-1]):
            key, colon, value = field.partition(": ")
            if not colon:
                raise AibtError("%s has no value for %s" % (name, field))
            # Either as and_unhandled or as andUnhandled
            found[key.replace("_", "").lower()] = value.strip()
        values = {}
        for there, here, field_kind in _fields(specs[ids[name]], others):
            value = found.pop(there.replace("_", ""), None)
            if value is None:
                raise AibtError("%s has no %s" % (name, there))
            values[here] = self.value(field_kind, value)
        if found:
            raise AibtError("%s can't have %s" % (name, ", ".join(found)))
        return kind(ids[name], values)

    def condition(self, text):
        modifiers = 0
        for word, bit in (("WEAK ", WEAK), ("ABORT ", ABORT), ("NOT ", NOT)):
            if text.startswith(word):
                modifiers |= bit
                text = text[len(word) :]
        text, _, assign = text.partition(" -> ")
        condition = self.item(
            format.Condition, format.CONDITION_IDS, format.CONDITIONS, _CONDITION_FIELDS, text.strip()
        )
        condition.modifiers = modifiers
        condition.assign = self.variable(assign.strip()) if assign else format.NO_VARIABLE
        return condition

    def line(self, text, parent):
        """Adds a line to the scope of its parent, and returns what the lines below it go in: a scope, and if in a sequence"""
        scope, in_sequence = parent
        word, _, rest = text.partition(" ")
        if word == "SCOPE":
            if in_sequence:
                raise AibtError("A sequence can only have behaviors")
            rest = rest.strip()
            if rest == "END" or rest.startswith("END "):
                rest = rest[3:]
            child = format.Scope([self.condition(condition) for condition in _split(rest)])
            scope.scopes.append(child)
            return child, False
        if word == "SEQUENCE" and not rest and not in_sequence:
            return scope, True
        if word == "MATCH" and rest:
            scope.steps.append(format.Step(format.MATCH, {"name": rest.strip()}))
        elif word == "BEHAVIOR" and rest:
            scope.steps.append(self.item(format.Step, format.STEP_IDS, format.STEPS, _STEP_FIELDS, rest.strip()))
        else:
            raise AibtError("There can't be %s here" % text)
        return None

    def tree(self, text, first):
        top = format.Scope()
        stack = [(-1, (top, False))]
        for number, line in enumerate(text.splitlines(), first):
            content = line.strip()
            if not content or content.startswith("//"):
                continue
            indent = len(line) - len(line.lstrip("\t"))
            try:
                if line.startswith(" "):
                    raise AibtError("Lines have to start with tabs, not spaces")
                while stack[-1][0] >= indent:
                    stack.pop()
                parent = stack[-1][1]
                if parent is None:
                    raise AibtError("Nothing can be below a behavior")
                if parent[0] is top and (top.scopes or not content.startswith("SCOPE")):
                    raise AibtError("There has to be one SCOPE with all the others in it")
                stack.append((indent, self.line(content, parent)))
            except AibtError as error:
                raise AibtError("Line %d: %s" % (number, error)) from None
        if not top.scopes:
            raise AibtError("This is not the text of a behavior tree")
        return format.Tree(top.scopes[0], self.references)


def read(text):
    """The path or hash of the tree, which is empty without one, and the tree"""
    text = text.replace("\r\n", "\n")
    resource, separator, rest = text.partition(SEPARATOR)
    if separator:
        tree = _Reader().tree(rest, resource.count("\n") + 1)
    else:
        resource, tree = "", _Reader().tree(text, 1)
    format.check(tree)
    return resource.strip(), tree
