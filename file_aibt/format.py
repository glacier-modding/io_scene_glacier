"""
Reads and writes the compiled behavior trees (AIBZ) of HITMAN 3, without Blender.

A tree is a chain of scopes. The game goes through them in order, takes the first whose conditions all hold and goes
into it, until it gets to a step to do: a behavior, or a sequence of commands and behaviors. It does so over and over,
so a scope earlier in the tree interrupts what the actor does because of a later one.
"""

import hashlib
import struct

from . import enums

NONE = 0xFFFFFFFFFFFFFFFF
RELOCATIONS = 0x12EBA5ED
STRING_FLAG = 0x40000000

SCOPE, MATCH, SEQUENCE = 0, 2, 3
# A behavior goes on until it is done, but a command is over at once
FIRST_COMMAND = 142

# How a condition is used
NOT, ABORT = 1, 2

# What a variable refers to
SCENE, CONTEXT, DYNAMIC = 0, 1, 2
VARIABLES = 64
DYNAMIC_NAMES = ("Me", "Hitman", "InSight", "RecentlyInSight", "Sounds")
NO_VARIABLE = (-1, 0)

SIZES = {"var": 8, "str": 16, "float": 4, "int": 4, "bool": 4}

# The fields of each type of step: "name:kind", at the next multiple of 4, or 8 for a string. A kind that isn't in SIZES
# is an enum. The layouts are those of https://github.com/atampy25/hitman-behavior. Types that the game only makes itself,
# for entities of a scene, aren't here
_STEPS = {
    "Dummy": "",
    "Error": "",
    "Wait": "duration:float variance:float",
    "WaitForStanding": "duration:float variance:float",
    "WaitBasedOnDistanceToTarget": "target:var min_distance:float duration_max:float",
    "WaitForItemHandled": "situation:var distance:float duration:float variance:float",
    "AbandonOrder": "situation:var",
    "CompleteOrder": "situation:var",
    "PlayAct": "act:str target:var speak:SOUNDS event:EVENTS duration:float variance:float",
    "ConfiguredAct": "target:var act:str",
    "PlayReaction": "situation:var target:var standing_down:float delay:float delay_variance:float discrete_variance:bool",
    "SituationAct": "situation:var",
    "SituationApproach": "situation:var",
    "SituationGetHelp": "situation:var",
    "SituationFace": "situation:var",
    "SituationConversation": "situation:var",
    "Holster": "situation:var holster:bool",
    "SpeakWait": "speak:SOUNDS duration:float",
    "SpeakWaitWithFallbackIfAlone": "speak_if_not_alone:SOUNDS speak_fallback:SOUNDS sighting_expiration_threshold:float wait_time:float",
    "ConfiguredSpeak": "target:var speak:str",
    "ConditionedConfiguredSpeak": "target:var condition:str speak_if_true:str speak_if_false:str",
    "ConditionedConfiguredAct": "target:var condition:str act_if_true:str act_if_false:str",
    "SpeakCustomOrDefaultDistractionAckSoundDef": "target:var speak:SOUNDS duration:float",
    "SpeakCustomOrDefaultDistractionInvestigationSoundDef": "target:var speak:SOUNDS duration:float",
    "SpeakCustomOrDefaultDistractionStndSoundDef": "target:var speak:SOUNDS duration:float",
    "PlayConversation": "conversation:CONVERSATIONS role:ROLES target:var wait_time:float",
    "PlayAnimation": "animation:str blocking_time:float",
    "MoveToLocation": "target:var distance:float must_be_visible:bool",
    "MoveToTargetKnownPosition": "target:var distance:float speed:SPEEDS precise:bool look_at_target:bool",
    "MoveToTargetActualPosition": "target:var distance:float speed:SPEEDS precise:bool look_at_target:bool",
    "MoveToInteraction": "target:var distance:float",
    "MoveToNPC": "target:var distance:float",
    "FollowTargetKnownPosition": "target:var distance:float speed:SPEEDS precise:bool",
    "FollowTargetActualPosition": "target:var distance:float speed:SPEEDS precise:bool",
    "PickUpItem": "target:var",
    "GrabItem": "target:var",
    "PutDownItem": "item:var",
    "Search": "target:var range:float max_time:float",
    "LimitedSearch": "target:var range:float max_moves:int max_time:float",
    "MoveTo": "target:var facing:var use_actual:bool distance:float",
    "Reposition": "situation:var",
    "SituationMoveTo": "situation:var",
    "FormationMove": "situation:var",
    "SituationJumpTo": "",
    "AmbientWalk": "target:var preferred_distance:float",
    "AmbientStand": "",
    "AmbientItemUse": "target:var",
    "AmbientLook": "target:var config:var",
    "AlertedStand": "target:var duration:float variance:float keep_facing:bool target_must_be_visible:bool",
    "AttentionToPerson": "target:var skip_stand_and_observe:bool should_run:bool",
    "StunnedByFlashGrenade": "",
    "CuriousIdle": "situation:var",
    "InvestigateWeapon": "situation:var",
    "DeliverWeapon": "situation:var",
    "RecoverUnconscious": "",
    "GetOutfit": "situation:var",
    "RadioCall": "situation:var",
    "EscortOut": "situation:var",
    "StashItem": "item:var stash_point:var",
    "CautiousSearchPosition": "situation:var",
    "LockdownWarning": "situation:var",
    "WakeUpUnconscious": "situation:var target:var",
    "DeadBodyInvestigate": "situation:var target:var",
    "GuardDeadBody": "situation:var",
    "DragDeadBody": "situation:var",
    "CuriousBystander": "situation:var",
    "DeadBodyBystander": "target:var keep_facing:bool",
    "StandOffArrest": "target:var",
    "StandOffReposition": "situation:var",
    "StandAndAim": "target:var crouch:bool",
    "CloseCombat": "",
    "MoveToCloseCombat": "",
    "MoveAwayFromCloseCombat": "",
    "CoverFightSeasonTwo": "situation:var target:var",
    "ShootFromPosition": "situation:var target:var",
    "StandAndShoot": "situation:var target:var",
    "CheckLastPosition": "situation:var target:var",
    "ProtoSearchIdle": "situation:var",
    "ProtoApproachSearchArea": "situation:var target:var",
    "ProtoSearchPosition": "situation:var target:var",
    "TriggerAlarm": "situation:var target:var",
    "MoveInCover": "situation:var target:var use_actual:bool",
    "MoveToCover": "situation:var target:var",
    "HomeAttackOrigin": "",
    "Shoot": "target:var",
    "Aim": "target:var duration:float",
    "MoveToRandomNeighbourNode": "target:var include_target:bool speed:SPEEDS precise:bool",
    "MoveToRandomNeighbourNodeAiming": "target:var aim_target:var include_target:bool speed:SPEEDS precise:bool",
    "MoveToAndPlayCombatPositionAct": "target:var precise:bool",
    "MoveToAimingAndPlayCombatPositionAct": "target:var aim_at:var precise:bool",
    "PlayJumpyReaction": "target:var",
    "JumpyInvestigation": "target:var stopping_distance:float pathfinder_distance_threshold:float look_around_animation:str",
    "AgitatedPatrol": "situation:var",
    "AgitatedGuard": "situation:var",
    "Scared": "situation:var target:var",
    "Flee": "situation:var",
    "AgitatedBystander": "situation:var",
    "SentryFrisk": "situation:var",
    "SentryIdle": "situation:var",
    "SentryWarning": "situation:var",
    "SentryCheckItem": "situation:var",
    "VIPScared": "situation:var",
    "VIPSafeRoomTrespasser": "situation:var",
    "DefendVIP": "",
    "CautiousVIP": "",
    "CautiousGuardVIP": "",
    "InfectedConfused": "range:float range_from_origin:float",
    "EnterInfected": "",
    "CureInfected": "",
    "SickActInfected": "play_chance:float",
    "SpeakTest": "",
    "RunToHelp": "target:var",
    "WaitForDialog": "",
    "WaitForConfiguredAct": "target:var",
    "TestFlashbangGrenadeThrow": "target:var",
    "RenewEvent": "entity:var event:EVENTS comment:str duration:float",
    "ExpireEvent": "target:var event:EVENTS",
    "ExpireEvents": "type:EVENTS",
    "SetEventHandled": "target:var event:EVENTS",
    "RenewSharedEvent": "target:var event:SHARED_EVENTS duration:float",
    "ExpireSharedEvent": "target:var event:SHARED_EVENTS",
    "ExpireAllEvents": "target:var event:EVENTS",
    "CreateOrJoinSituation": "type:SITUATIONS target:var comment:str reason:JOIN_REASONS",
    "JoinSituation": "situation:var comment:str reason:JOIN_REASONS",
    "ForceActorToJoinSituation": "actor:var situation:var reason:JOIN_REASONS",
    "JoinSituationWithActor": "type:SITUATIONS actor:var comment:str reason:JOIN_REASONS",
    "LeaveSituation": "situation:var",
    "Escalate": "situation:var",
    "RenewGoal": "target:var goal:GOALS comment:str",
    "ExpireGoal": "target:var goal:GOALS comment:str",
    "RenewGoalOf": "actor:var target:var goal:GOALS comment:str",
    "ExpireGoalOf": "actor:var target:var goal:GOALS comment:str",
    "SetTension": "tension:TENSIONS",
    "TriggerSpotted": "",
    "CopyKnownLocation": "from:var subject:var",
    "UpdateKnownLocation": "target:var",
    "TransferKnownObjectPositions": "from:var to:var",
    "WitnessAttack": "attacker:var victim:var",
    "Speak": "speak:SOUNDS may_interrupt:bool",
    "StartDynamicEnforcer": "event:SHARED_EVENTS",
    "StopDynamicEnforcer": "event:SHARED_EVENTS",
    "StartRangeBasedDynamicEnforcer": "target:var event:SHARED_EVENTS range:float",
    "StopRangeBasedDynamicEnforcerForLocation": "target:var event:SHARED_EVENTS",
    "StopRangeBasedDynamicEnforcer": "event:SHARED_EVENTS",
    "SetDistracted": "distracted:bool",
    "IgnoreAllDistractionsExceptTheNewest": "targets:var",
    "IgnoreDistractions": "target:var",
    "PerceptibleEntityNotifyWillReact": "actor:var target:var",
    "PerceptibleEntityNotifyReacted": "actor:var target:var",
    "PerceptibleEntityNotifyInvestigating": "actor:var target:var",
    "PerceptibleEntityNotifyInvestigated": "actor:var target:var",
    "PerceptibleEntityNotifyTerminate": "actor:var target:var",
    "LeaveDistractionAssistantRole": "actor:var situation:var",
    "LeaveDistractionAssitingGuardRole": "actor:var situation:var",
    "RequestSuitcaseAssistanceOverRadio": "npc_to_request:var",
    "RequestSuitcaseAssistanceFaceToFace": "target:var",
    "ExpireArrestReasons": "targets:var",
    "SetDialogSwitch_NPCID": "target:var",
    "InfectedAssignToFollowPlayer": "situation:var",
    "InfectedRemoveFromFollowPlayer": "situation:var",
    "Log": "text:str draw_box:bool",
}

_CONDITIONS = {
    "IsCurrent": "target:var event:EVENTS and_unhandled:bool",
    "Current": "event:EVENTS and_unhandled:bool",
    "IsExpired": "target:var event:EVENTS time:float",
    "HasGoal": "goal:GOALS",
    "HasGoalOnTarget": "target:var goal:GOALS",
    "HasUnhandledGoal": "goal:GOALS",
    "MaxActorsWithGoal": "type:GOALS target:var max_actors:int",
    "MinExpired": "target:var event:EVENTS time:float",
    "MaxExpired": "target:var event:EVENTS time:float",
    "MinAge": "target:var event:EVENTS age:float",
    "MaxAge": "target:var event:EVENTS age:float",
    "IsSharedOlder": "target:var event:EVENTS than_event:SHARED_EVENTS",
    "HasLongTermMemory": "target:var",
    "IsSharedEventCurrent": "target:var event:SHARED_EVENTS",
    "SharedEventCurrent": "event:SHARED_EVENTS",
    "IsSharedEventExpired": "target:var event:SHARED_EVENTS",
    "MinSharedEventExpired": "target:var event:SHARED_EVENTS time:float",
    "MaxSharedEventExpired": "target:var event:SHARED_EVENTS time:float",
    "MinSharedEventAge": "target:var event:SHARED_EVENTS age:float",
    "MaxSharedEventAge": "target:var event:SHARED_EVENTS age:float",
    "IsNull": "ref:var",
    "IsEqual": "a:var b:var",
    "IsOfType": "target:var type:ENTITY_TYPES",
    "IsOfActorType": "target:var type:ACTOR_TYPES",
    "IsOfActorRank": "target:var rank:ACTOR_RANKS",
    "IsOfActorRole": "target:var role:ACTOR_ROLES",
    "IsActorRoleBodyguard": "",
    "IsActorRoleVIP": "target:var",
    "IsActorDeafBlind": "target:var",
    "IsActorAlive": "target:var",
    "IsActorConscious": "actors:var",
    "HasConfiguredAct": "target:var act:str",
    "HasConfiguredSpeak": "target:var speak:str",
    "IsConfiguredConditionTrue": "target:var condition:str",
    "HasTension": "tension:TENSIONS",
    "HasTensionOrHigher": "tension:TENSIONS",
    "IsAIModified": "modifier:MODIFIERS",
    "HasSameOutfit": "a:var b:var",
    "IsLegal": "legal_type:LEGAL_TYPES",
    "IsItemLegalOnHitman": "item:var hitman:var",
    "IsItemIllegalOnHitman": "item:var hitman:var",
    "IsItemSuspiciousOnHitman": "item:var actor:var",
    "AreVisibleItemsLegal": "actor:var include_weapons:bool",
    "AreVisibleItemsIllegal": "actor:var include_weapons:bool",
    "AreVisibleItemsSuspicious": "actor:var include_weapons:bool",
    "AreVisibleWeaponsLegal": "actor:var",
    "AreVisibleWeaponsIllegal": "target:var",
    "AreVisibleWeaponsSuspicious": "target:var",
    "OnlyLegalWeaponsDropped": "actor:var",
    "IllegalWeaponDropped": "target:var",
    "SuspiciousWeaponDropped": "target:var",
    "OnlyLegalItemsDropped": "actor:var include_weapons:bool",
    "IllegalItemDropped": "actor:var include_weapons:bool",
    "SuspiciousItemDropped": "actor:var include_weapons:bool",
    "OnlyLegalWeaponsPickedUp": "actor:var",
    "IllegalWeaponPickedUp": "target:var",
    "SuspiciousWeaponPickedUp": "target:var",
    "OnlyLegalItemsPickedUp": "actor:var include_weapons:bool",
    "IllegalItemPickedUp": "actor:var include_weapons:bool",
    "SuspiciousItemPickedUp": "actor:var include_weapons:bool",
    "ThrownBy": "target:var",
    "GetItemBeingThrownBy": "target:var",
    "Owner": "target:var",
    "PreviousOwner": "target:var",
    "IsOwner": "item:var owner:var",
    "IsPreviousOwner": "item:var owner:var",
    "GetItemDroppedBy": "target:var",
    "CausedBy": "causalnode:var",
    "BeingPickedUpBy": "target:var",
    "IsSuitcase": "target:var",
    "IsNotSuitcase": "target:var",
    "IsVisiblyPerceptible": "items:var",
    "HasCustomInvestigationAckSoundDef": "entity:var",
    "FindStashPointsForItem": "item:var",
    "MinDistance": "from:var to:var distance:float",
    "MaxDistance": "from:var to:var distance:float",
    "MinActualDistance": "from:var to:var distance:float",
    "MinActualDistance2D": "from:var to:var distance:float",
    "MaxActualDistance": "from:var to:var distance:float",
    "MaxActualDistance2D": "from:var to:var distance:float",
    "ActualInsideSlice": "a:var b:var angle:float cone_width:float",
    "MaxDistanceToKnownPosition": "target:var distance:float",
    "IsDistanceFromKnownToActualGreaterThan": "known_entity:var distance:float",
    "IsDistanceFromKnownToActualLessThan": "target:var distance:float",
    "InSituation": "type:SITUATIONS",
    "IsActorInSituation": "actor:var situation:var",
    "SituationTarget": "situation:var",
    "SituationHuntTarget": "situation:var",
    "IsSituationTarget": "situation:var target:var",
    "SituationFromActors": "type:SITUATIONS actors:var",
    "ActorsNotInSituation": "type:SITUATIONS actors:var",
    "SituationFromTarget": "type:SITUATIONS target:var",
    "TargetsNotInSituation": "type:SITUATIONS targets:var",
    "MaxSituationAge": "situation:var max_age:float",
    "MinSituationAge": "situation:var age:float",
    "IsOrderInvalid": "situation:var",
    "IsSituationOlderThanSharedEvent": "situation:var target:var event:SHARED_EVENTS",
    "HasOrder": "target:var order:SHARED_EVENTS",
    "HasPendingOrder": "target:var order:SHARED_EVENTS",
    "IsCombatDisabled": "",
    "CanJoinSituation": "situation:var",
    "InfectedMayFollowPlayer": "situation:var",
    "CanDistractionEscalateTo": "target:var event:EVENTS",
    "CanReactToDistractionType": "event:EVENTS",
    "CanInvestigateDistraction": "target:var",
    "IsCurrentDistractionTarget": "target:var",
    "IsNotCurrentDistractionTarget": "target:var",
    "IsHighestPriorityTypeToInvestigate": "target:var event:EVENTS",
    "IsHighestPriorityTypeToInvestigateFor": "actor:var event:EVENTS",
    "IsHighestPriorityTypeToReact": "target:var event:EVENTS",
    "HasBystanderSomethingElseToInvestigate": "",
    "IsDistractionNewerThanCurrentOne": "target:var",
    "ShouldDistractionDiscardNewOcurrences": "target:var",
    "IsDistractionInterruptableByNewOcurrences": "target:var",
    "IsSameDistractionTypeAsTheCurrentOne": "target:var",
    "IsDistracted": "",
    "HasCustomDistractionAckSoundDef": "entity:var",
    "HasCustomDistractionStndSoundDef": "entity:var",
    "PerceptibleEntityEndAfterReact": "target:var",
    "PerceptibleEntityEndAfterMoveTo": "target:var",
    "FindSuitcaseAssitanceForCivilian": "",
    "FindSuitcaseAssitanceForSentry": "",
    "IsValidForSuitcaseAssistance": "target:var",
    "SuitcaseAssistanceRequesterFaceToFace": "",
    "SuitcaseAssistanceRequesterRadio": "",
    "IsDistractionTargetBeingHandled": "target:var",
    "CanArrestReasonEscalateTo": "targets:var reason:EVENTS",
    "IsHighestSeverityReasonToArrest": "targets:var reason:EVENTS",
    "Breakpoint": "",
    "IsInSniperIsland": "a:var",
    "SituationIsType": "situation:var type:SITUATIONS",
    "IntRuntimeParamEqualsTo": "parameter:str value:int",
    "IsNewArrestEnabled": "",
    "IsDebugBuild": "",
    "GetRandomFightTarget": "target:var",
    "IsCombatPositionActReady": "target:var",
    "CurrentSetpieceVisualDistractions": "target:var",
    "CurrentSetpieceSoundDistractions": "target:var",
    "AreBehaviorsDisabled": "",
    "IsDifficultyEqual": "difficulty_level:int",
    "IsDifficultyGreaterOrEqual": "difficulty_level:int",
    "IsDifficultyLessOrEqual": "difficulty_level:int",
    "IsSeasonTwoCombatEnabled": "",
    "IsRealCombatSituation": "target:var",
    "RemoveSituationsWithDesiredNumberOfCombatants": "target:var",
    "RemoveCombatSituationsStandingDown": "target:var",
    "CombatSituationsWithDesiredNumberOfCombatants": "combat_situations:var",
    "CombatSituationsThatCanDiscardCombatants": "target:var",
    "CombatSituationsStandingDown": "target:var",
    "HasCombatFightOrder": "target:var",
    "IsAccidentDeathContext": "target:var death_context_type:DEATH_CONTEXTS",
    "IsAccidentScaleContext": "target:var scale_context_type:SCALE_CONTEXTS",
    "IsAccidentVictimDisposable": "target:var",
    "IsAccidentBystandingGuardSearching": "target:var",
}


class AibtError(Exception):
    pass


def resource_id(path):
    """The hash of an IOI path"""
    return "00" + hashlib.md5(path.lower().encode()).hexdigest()[2:16].upper()


class Spec:
    """The type of a step or a condition, with the fields that it has in a file"""

    def __init__(self, value, name, text, start):
        self.value, self.name = value, name
        self.fields = []
        self.align = 4
        offset = start
        for item in text.split():
            name, _, kind = item.partition(":")
            if kind == "str":
                offset = (offset + 7) & ~7
                self.align = 8
            self.fields.append((name, kind, offset))
            offset += SIZES.get(kind, 4)
        self.size = (offset + self.align - 1) & ~(self.align - 1)

    def defaults(self):
        return {name: default(kind) for name, kind, _ in self.fields}


def default(kind):
    if kind == "var":
        return NO_VARIABLE
    if kind == "str":
        return ""
    if kind == "float":
        return 0.0
    return 0


def _specs(names, texts, start):
    by_name = {name: value for value, name in names.items()}
    return {by_name[name]: Spec(by_name[name], name, text, start) for name, text in texts.items()}


STEPS = _specs(enums.BEHAVIORS, _STEPS, 4)
CONDITIONS = _specs(enums.CONDITIONS, _CONDITIONS, 16)
STEP_IDS = {spec.name: value for value, spec in STEPS.items()}
CONDITION_IDS = {spec.name: value for value, spec in CONDITIONS.items()}
STEP_IDS["Match"] = MATCH


class Step:
    """A behavior or a command. A match has the name of what it matches, and is for behaviors that the scene gives"""

    def __init__(self, type, values=None):
        self.type = type
        self.values = {"name": ""} if type == MATCH else STEPS[type].defaults()
        self.values.update(values or {})


class Condition:
    def __init__(self, type, values=None, modifiers=0, assign=NO_VARIABLE):
        self.type = type
        self.modifiers = modifiers
        self.assign = assign
        self.values = CONDITIONS[type].defaults()
        self.values.update(values or {})


class Scope:
    """Conditions, with either more scopes or the steps to do in it"""

    def __init__(self, conditions=(), scopes=(), steps=(), label=""):
        self.conditions = list(conditions)
        self.scopes = list(scopes)
        self.steps = list(steps)
        # Isn't in the file
        self.label = label

    def walk(self):
        """This and all the scopes in it, in the order in which the game goes through them"""
        stack = [self]
        while stack:
            scope = stack.pop()
            yield scope
            stack.extend(reversed(scope.scopes))


class Tree:
    def __init__(self, root=None, references=(), names=None):
        self.root = root or Scope()
        # Names of the contextual variables by index, which aren't in the file
        self.names = names or {}
        # Names of the entities of the scene that the tree uses, which are properties of its entity
        self.references = list(references)

    def variables(self):
        """All the variables that the tree has"""
        for scope in self.root.walk():
            for condition in scope.conditions:
                yield condition.assign
            for spec, item in [(CONDITIONS[c.type], c) for c in scope.conditions] + [
                (STEPS[s.type], s) for s in scope.steps if s.type != MATCH
            ]:
                for name, kind, _ in spec.fields:
                    if kind == "var":
                        yield item.values[name]


# ----------------------------------------------------------------------------------------------------------------------
#    Reading
# ----------------------------------------------------------------------------------------------------------------------


class _Reader:
    def __init__(self, data):
        if len(data) < 16 or data[:4] != b"BIN1":
            raise AibtError("This is not a compiled behavior tree")
        if data[4]:
            raise AibtError("Big endian files are not supported")
        size = struct.unpack_from(">I", data, 8)[0]
        self.data = data[16 : 16 + size]
        if len(self.data) != size or size < 64:
            raise AibtError("The file is cut short")

    def read(self, format, offset):
        try:
            return struct.unpack_from("<" + format, self.data, offset)[0]
        except struct.error:
            raise AibtError("The file is damaged, or isn't a behavior tree of HITMAN 3") from None

    def string(self, offset):
        length = self.read("I", offset) & ~STRING_FLAG
        start = self.read("Q", offset + 8)
        if start + length > len(self.data):
            raise AibtError("The file is damaged, or isn't a behavior tree of HITMAN 3")
        return self.data[start : start + length].decode("utf-8", "surrogateescape")

    def pointers(self, offset):
        start, end = self.read("Q", offset), self.read("Q", offset + 8)
        if start == NONE:
            return []
        if end > len(self.data) or start > end:
            raise AibtError("The file is damaged, or isn't a behavior tree of HITMAN 3")
        return [self.read("Q", at) for at in range(start, end, 8)]

    def values(self, spec, offset):
        values = {}
        for name, kind, at in spec.fields:
            at += offset
            if kind == "var":
                values[name] = (self.read("i", at), self.read("I", at + 4))
            elif kind == "str":
                values[name] = self.string(at)
            elif kind == "float":
                values[name] = self.read("f", at)
            else:
                values[name] = self.read("i", at)
        return values

    def condition(self, offset):
        type = self.read("i", offset)
        if type not in CONDITIONS:
            raise AibtError("The condition %s is not supported" % enums.CONDITIONS.get(type, type))
        return Condition(
            type,
            self.values(CONDITIONS[type], offset),
            self.read("I", offset + 4),
            (self.read("i", offset + 8), self.read("I", offset + 12)),
        )

    def step(self, offset):
        type = self.read("i", offset)
        if type == MATCH:
            return Step(MATCH, {"name": self.string(offset + 16)})
        if type not in STEPS:
            raise AibtError("The behavior %s is not supported" % enums.BEHAVIORS.get(type, type))
        return Step(type, self.values(STEPS[type], offset))

    def tree(self):
        root = Scope()
        stack = [(root, 0)]
        seen = set()
        while stack:
            scope, offset = stack.pop()
            # A scope is read only once, or a damaged file could be read forever
            if offset in seen or self.read("i", offset) != SCOPE:
                raise AibtError("The file is damaged, or isn't a behavior tree of HITMAN 3")
            seen.add(offset)
            scope.conditions = [self.condition(at) for at in self.pointers(offset + 24)]
            child, end = self.read("Q", offset + 8), self.read("Q", offset + 16)
            if child in (NONE, end):
                continue
            type = self.read("i", child)
            if type == SCOPE:
                # The last scope in this one goes on with the one after this
                while child not in (NONE, end):
                    scope.scopes.append(Scope())
                    stack.append((scope.scopes[-1], child))
                    if len(scope.scopes) * 40 > len(self.data):
                        raise AibtError("The file is damaged, or isn't a behavior tree of HITMAN 3")
                    child = self.read("Q", child + 16)
            elif type == SEQUENCE:
                scope.steps = [self.step(at) for at in self.pointers(child + 8)]
            else:
                scope.steps = [self.step(child)]
        start, end = self.read("Q", 48), self.read("Q", 56)
        names = [self.string(at) for at in range(start, end, 16)] if start != NONE and end <= len(self.data) else []
        return Tree(root, names)


def read(data):
    return _Reader(data).tree()


# ----------------------------------------------------------------------------------------------------------------------
#    Writing
# ----------------------------------------------------------------------------------------------------------------------


class Bin1:
    """A BIN1 file, in which pointers are offsets that a table at the end lists"""

    def __init__(self):
        self.data = bytearray()
        self.relocations = []

    def allocate(self, size, align=4):
        self.data += bytes(-len(self.data) % align)
        offset = len(self.data)
        self.data += bytes(size)
        return offset

    def put(self, format, offset, *values):
        struct.pack_into("<" + format, self.data, offset, *values)

    def pointer(self, at, value):
        self.put("Q", at, NONE if value is None else value)
        self.relocations.append(at)

    def string(self, at, text):
        """Writes the text and the string at an offset that has it"""
        raw = text.encode("utf-8", "surrogateescape")
        start = self.allocate(4 + len(raw) + 1) + 4
        self.put("I", start - 4, len(raw) + 1)
        self.data[start : start + len(raw)] = raw
        self.put("I", at, len(raw) | STRING_FLAG)
        self.pointer(at + 8, start)

    def array(self, at, count, stride, align=8):
        """Makes an array and the reference to it at an offset. Returns where it starts"""
        # The number of items is right before the array
        self.allocate(4)
        self.data += bytes(-len(self.data) % align)
        start = self.allocate(count * stride)
        self.put("I", start - 4, count)
        self.pointer(at, start)
        self.pointer(at + 8, start + count * stride)
        return start

    def bytes(self):
        relocations = sorted(self.relocations)
        header = b"BIN1" + bytes((0, 8, 1, 0)) + struct.pack(">I", len(self.data)) + bytes(4)
        table = struct.pack("<3I", RELOCATIONS, 4 + 4 * len(relocations), len(relocations))
        return header + bytes(self.data) + table + struct.pack("<%dI" % len(relocations), *relocations)


def _values(out, spec, offset, values):
    for name, kind, at in spec.fields:
        value = values[name]
        if kind == "var":
            out.put("iI", offset + at, *value)
        elif kind == "str":
            out.string(offset + at, value)
        elif kind == "float":
            out.put("f", offset + at, value)
        else:
            out.put("i", offset + at, value)


def _step(out, step):
    spec = STEPS[step.type]
    offset = out.allocate(spec.size, spec.align)
    out.put("i", offset, step.type)
    _values(out, spec, offset, step.values)
    return offset


def _conditions(out, at, conditions):
    start = out.array(at, len(conditions), 8)
    for i, condition in enumerate(conditions):
        spec = CONDITIONS[condition.type]
        offset = out.allocate(spec.size, spec.align)
        out.put("iIiI", offset, condition.type, condition.modifiers, *condition.assign)
        out.pointer(start + 8 * i, offset)
        _values(out, spec, offset, condition.values)


def write(tree):
    """
    The bytes of a compiled tree, laid out as in those of the game: the scopes and steps in the order in which they are
    gone through, then the conditions from last to first. The game needs the order, as it tells by the addresses whether
    the current behavior is in a scope.
    """
    check(tree)
    out = Bin1()
    out.allocate(64, 8)
    # What the last scope at each level goes on with is only known once it is written, so note where to put it
    late = []
    stack = [(tree.root, [])]
    while stack:
        scope, waiting = stack.pop()
        offset = 0 if scope is tree.root else out.allocate(40, 8)
        for at in waiting:
            out.pointer(at, offset)
        # Where the offset of the next scope has to be put
        following = stack[-1][1] if stack else None
        after = [offset + 16]
        if not scope.scopes and not scope.steps:
            after.append(offset + 8)
        if not scope.scopes and scope.steps:
            if len(scope.steps) > 1:
                node = out.allocate(24, 8)
                out.put("i", node, SEQUENCE)
                start = out.array(node + 8, len(scope.steps), 8)
                for i, step in enumerate(scope.steps):
                    # The strings of a step are right after it
                    out.pointer(start + 8 * i, _step(out, step))
            elif scope.steps[0].type == MATCH:
                node = out.allocate(32, 8)
                out.put("i", node, MATCH)
                after.append(node + 8)
                late.append((node + 16, scope.steps[0].values["name"]))
            else:
                node = _step(out, scope.steps[0])
            out.pointer(offset + 8, node)
        if following is None:
            for at in after:
                out.pointer(at, None)
        else:
            following.extend(after)
        if scope.conditions:
            late.append((offset + 24, scope.conditions))
        else:
            out.pointer(offset + 24, None)
            out.pointer(offset + 32, None)
        stack.extend((child, []) for child in reversed(scope.scopes))
        if scope.scopes:
            stack[-1][1].append(offset + 8)
    for at, item in reversed(late):
        if isinstance(item, str):
            out.string(at, item)
        else:
            _conditions(out, at, item)
    out.pointer(40, 0)
    if tree.references:
        start = out.array(48, len(tree.references), 16)
        for i, name in enumerate(tree.references):
            out.string(start + 16 * i, name)
    else:
        out.pointer(48, None)
        out.pointer(56, None)
    return out.bytes()


def write_blueprint(references):
    """The bytes of the blueprint (AIBB) of the entity of a tree, which has a property for each entity that it uses"""
    out = Bin1()
    out.allocate(48, 8)
    if references:
        start = out.array(0, len(references), 24)
        out.pointer(16, start + 24 * len(references))
        for i, name in enumerate(references):
            out.string(start + 24 * i + 8, name)
    for at in range(0 if not references else 24, 48, 8):
        out.pointer(at, None)
    return out.bytes()


def check(tree):
    """Raises an error for what the game can't have"""
    for scope in tree.root.walk():
        if scope.scopes and scope.steps:
            raise AibtError("A branch can have either more branches or steps, not both")
        if len(scope.steps) > 1 and any(step.type == MATCH for step in scope.steps):
            raise AibtError("A match has to be the only step of its branch")
    for kind, index in tree.variables():
        if kind == SCENE and index >= len(tree.references):
            raise AibtError("A variable refers to an entity of the scene that the tree doesn't have")
        if kind != -1 and index >= VARIABLES:
            raise AibtError("A tree can have at most %d variables" % VARIABLES)
