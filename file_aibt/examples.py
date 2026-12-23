"""New behavior trees, and two examples to start from. Without Blender"""

from . import enums, format
from .format import ABORT, CONTEXT, DYNAMIC, NOT, Condition, Scope, Step, Tree

ME, HITMAN, IN_SIGHT, _, SOUNDS = ((DYNAMIC, i) for i in range(5))
NOISE, OTHER = (CONTEXT, 1), (CONTEXT, 2)


def _values(spec, values):
    """With the names of enums in place of their values"""
    kinds = {name: kind for name, kind, _ in spec.fields}
    result = {}
    for name, value in values.items():
        if name not in kinds:
            raise KeyError("%s has no %s" % (spec.name, name))
        if isinstance(value, str) and kinds[name].isupper():
            value = next(v for v, n in getattr(enums, kinds[name]).items() if n == value)
        result[name] = value
    return result


def when(name, modifiers=0, assign=format.NO_VARIABLE, **values):
    type = format.CONDITION_IDS[name]
    return Condition(type, _values(format.CONDITIONS[type], values), modifiers, assign)


def do(name, **values):
    type = format.STEP_IDS[name]
    return Step(type, _values(format.STEPS[type], values))


def _hear(event):
    """A sound that the actor hasn't reacted to yet"""
    return when("IsCurrent", target=SOUNDS, event=event, and_unhandled=1, assign=NOISE)


def _farther(distance):
    return when("MinActualDistance", **{"from": ME, "to": HITMAN, "distance": distance})


def _go_to_hitman(distance, speed):
    return do("MoveToTargetActualPosition", target=HITMAN, distance=distance, speed=speed, precise=1, look_at_target=1)


def _startled(label, event, seconds):
    steps = [
        do("SetEventHandled", target=NOISE, event=event),
        do("AlertedStand", target=NOISE, duration=seconds, variance=0.5, keep_facing=1),
    ]
    return Scope([_hear(event)], steps=steps, label=label)


def empty():
    return Tree(
        Scope(
            scopes=[Scope(steps=[do("AlertedStand", target=HITMAN, duration=-1.0, keep_facing=1)], label="Otherwise")]
        )
    )


def dog():
    """Follows 47, runs when left behind, and goes to see what makes a sound and who it meets"""
    sniff = [
        do("SetEventHandled", target=NOISE, event="SoundThrownItemCollision"),
        do("MoveToLocation", target=NOISE, distance=0.5, speed="Walking"),
        do("AlertedStand", target=NOISE, duration=2.0, variance=1.0, keep_facing=1),
    ]
    stranger = [
        when("IsOfType", target=IN_SIGHT, type="ACTOR", assign=OTHER),
        when("MaxActualDistance", **{"from": ME, "to": OTHER, "distance": 3.0, "assign": OTHER}),
        when("IsExpired", target=OTHER, event="ReactedTo", time=0.0, assign=OTHER),
    ]
    greet = [
        # Not the same person again for a minute
        do("RenewEvent", entity=OTHER, event="ReactedTo", comment="The dog has met them", duration=60.0),
        do("AlertedStand", target=OTHER, duration=3.0, variance=1.0, keep_facing=1),
    ]
    root = Scope(
        scopes=[
            _startled("Startled by a shot", "SoundHitmanGunShot", 1.5),
            _startled("Startled by a shot of others", "SoundGunShot", 1.5),
            _startled("Startled by an explosion", "SoundExplosion", 3.0),
            Scope([_hear("SoundThrownItemCollision")], steps=sniff, label="Go and sniff what 47 threw"),
            Scope([_farther(12.0)], steps=[_go_to_hitman(2.0, "Jogging")], label="Left behind, so run"),
            Scope([_farther(4.0)], steps=[_go_to_hitman(2.0, "Walking")], label="Follow 47"),
            Scope(stranger, steps=greet, label="Look at someone new"),
            Scope(steps=[do("AlertedStand", target=HITMAN, duration=-1.0, keep_facing=1)], label="Wait beside 47"),
        ]
    )
    return Tree(root, names={1: "noise", 2: "stranger"})


def partner():
    """Follows 47, sneaks when he does, keeps watch while he drags a body, and shoots at those who fight him"""
    enemy = [
        when("IsSharedEventCurrent", target=IN_SIGHT, event="InCombat", assign=OTHER),
        when("IsOfActorType", target=OTHER, type="Guard", assign=OTHER),
        when("IsEqual", NOT, a=OTHER, b=ME),
    ]
    shoot = [
        do("Aim", target=OTHER, duration=1.0),
        do("Shoot", target=OTHER),
        do("Wait", duration=0.5, variance=0.5),
    ]
    look_around = do("PlayAnimation", animation="Investigate_LookAround", blocking_time=-1.0)
    fight = Scope(
        # Stops as soon as the fight is over
        [when("IsSharedEventCurrent", ABORT, target=HITMAN, event="InCombat")],
        [
            Scope(
                [when("HasTension", NOT, tension="Combat")],
                steps=[do("SetTension", tension="Combat")],
                label="Get tense",
            ),
            Scope(enemy, steps=shoot, label="Shoot at a guard who fights"),
            Scope([_farther(8.0)], steps=[_go_to_hitman(3.0, "Jogging")], label="Stay near 47"),
            Scope(
                steps=[do("AlertedStand", target=HITMAN, duration=1.0, variance=0.5, keep_facing=1)],
                label="Look for a target",
            ),
        ],
        label="Fight beside 47",
    )
    watch = Scope(
        [when("IsSharedEventCurrent", ABORT, target=HITMAN, event="DraggingBody")],
        [
            Scope([_farther(5.0)], steps=[_go_to_hitman(3.0, "Walking")], label="Come along"),
            Scope(steps=[look_around], label="Look around"),
        ],
        label="Keep watch while 47 drags a body",
    )
    sneaking = when("IsSharedEventCurrent", target=HITMAN, event="Sneaking")
    root = Scope(
        scopes=[
            fight,
            Scope(
                [when("HasTension", tension="Combat")], steps=[do("SetTension", tension="Ambient")], label="Calm down"
            ),
            _startled("Turn to a shot", "SoundGunShot", 2.0),
            watch,
            Scope([_farther(12.0)], steps=[_go_to_hitman(2.5, "Jogging")], label="Left behind, so run"),
            Scope([sneaking, _farther(4.0)], steps=[_go_to_hitman(2.5, "Sneaking")], label="Sneak along"),
            Scope([_farther(4.0)], steps=[_go_to_hitman(2.5, "Walking")], label="Follow 47"),
            Scope(steps=[do("AlertedStand", target=HITMAN, duration=-1.0, keep_facing=1)], label="Wait beside 47"),
        ]
    )
    return Tree(root, names={1: "noise", 2: "enemy"})


EXAMPLES = {
    "EMPTY": ("New Tree", "An actor who only stands and looks at 47", empty),
    "DOG": ("Dog", "A dog that follows 47, and goes to see what makes a sound and who it meets", dog),
    "PARTNER": (
        "Partner for 47",
        "Someone who follows 47, sneaks with him, keeps watch and fights beside him",
        partner,
    ),
}
