"""New behavior trees, and examples to start from. Without Blender"""

from . import enums, format
from .format import ABORT, CONTEXT, DYNAMIC, NOT, SCENE, Condition, Scope, Step, Tree

ME, HITMAN, IN_SIGHT, _, SOUNDS = ((DYNAMIC, i) for i in range(5))
COVERS = 3
NOISE, OTHER, FIGHT, NEXT = (CONTEXT, 1), (CONTEXT, 2), (CONTEXT, 3), (CONTEXT, 4)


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
        do("AlertedStand", target=NOISE, duration=seconds, variance=0.5),
    ]
    return Scope([_hear(event)], steps=steps, label=label)


def empty():
    return Tree(Scope(scopes=[Scope(steps=[do("AlertedStand", target=HITMAN, duration=-1.0)], label="Otherwise")]))


def dog():
    """Follows 47, runs when left behind, and goes to see what makes a sound and who it meets"""
    sniff = [
        do("SetEventHandled", target=NOISE, event="SoundThrownItemCollision"),
        do("MoveToLocation", target=NOISE, distance=0.5),
        do("AlertedStand", target=NOISE, duration=2.0, variance=1.0),
    ]
    stranger = [
        when("IsOfType", target=IN_SIGHT, type="ACTOR", assign=OTHER),
        when("MaxActualDistance", **{"from": ME, "to": OTHER, "distance": 3.0, "assign": OTHER}),
        when("IsExpired", target=OTHER, event="ReactedTo", time=0.0, assign=OTHER),
    ]
    greet = [
        # Not the same person again for a minute
        do("RenewEvent", entity=OTHER, event="ReactedTo", comment="The dog has met them", duration=60.0),
        do("AlertedStand", target=OTHER, duration=3.0, variance=1.0),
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
            Scope(steps=[do("AlertedStand", target=HITMAN, duration=-1.0)], label="Wait beside 47"),
        ]
    )
    return Tree(root, names={1: "noise", 2: "stranger"})


def _stop_fighting():
    return [
        do("ExpireGoal", target=OTHER, goal="Kill"),
        do("LeaveSituation", situation=FIGHT),
        do("Wait"),
    ]


def _attack(target, comment):
    """The game has those who fight the same target share a situation, which gives them orders and places to fight from"""
    return [
        do("RenewGoal", target=target, goal="Kill", comment=comment),
        do("CreateOrJoinSituation", type="ProtoCombat", target=target, comment=comment, reason="Default"),
        do("Wait"),
    ]


def _fighting(*more):
    return [
        when("InSituation", ABORT, type="ProtoCombat", assign=FIGHT),
        when("SituationTarget", situation=FIGHT, assign=OTHER),
        *more,
    ]


def _shoot():
    return [do("Aim", target=OTHER, duration=0.5), do("Shoot", target=OTHER)]


def _until_hit():
    """Shooting goes on until it is done unless something interrupts it, and a hit is over by then"""
    return when("IsSharedEventCurrent", NOT | ABORT, target=ME, event="TakingProjectileDamage")


def _stay_down(label):
    """While it hurts. The guards still shoot at him, so the scene should protect him for as long"""
    return Scope(
        [when("IsSharedEventCurrent", ABORT, target=ME, event="Wounded")],
        steps=[do("StandAndAim", target=OTHER, crouch=1)],
        label=label,
    )


def _stand_up(after, label):
    """He stays down after a step that has him crouch, and would shoot at what he hides behind"""
    return Scope([after], steps=[do("StandAndAim", target=OTHER, crouch=0)], label=label)


def _wounded():
    """
    A hit takes him out of the fight for some seconds, but not again at once, so that he gets to shoot back. No step
    gives health back, so the scene has to give him plenty of it
    """
    return Scope(
        [
            when("MaxSharedEventExpired", target=ME, event="TakingProjectileDamage", time=1.0),
            when("IsCurrent", NOT, target=ME, event="HeWoundedMeLongDistance"),
        ],
        steps=[
            do("RenewSharedEvent", target=ME, event="Wounded", duration=6.0),
            do("RenewEvent", entity=ME, event="HeWoundedMeLongDistance", comment="Not again at once", duration=9.0),
            do("Wait"),
        ],
        label="Hit by a bullet",
    )


def _draw_weapon():
    return Scope(
        [
            when("IsSharedEventCurrent", target=ME, event="Armed"),
            when("IsSharedEventCurrent", NOT, target=ME, event="WeaponEquipped"),
        ],
        steps=[do("PlayReaction", situation=FIGHT, target=OTHER)],
        label="Draw the weapon",
    )


def _enemy(variable):
    """A guard in sight who fights while 47 does"""
    return [
        when("IsSharedEventCurrent", target=HITMAN, event="InCombat"),
        when("IsSharedEventCurrent", ABORT, target=IN_SIGHT, event="InCombat", assign=variable),
        when("IsOfActorType", target=variable, type="Guard", assign=variable),
        when("IsEqual", NOT, a=variable, b=ME),
    ]


def _cover(number):
    """
    A place to fight from while 47 is near it. The game's own step for this, CoverFightSeasonTwo, only works against 47: it
    needs an order that the game gives to those who fight him, and crashes the game without one
    """
    cover = (SCENE, number)

    def near(who, distance, modifiers=0):
        return when("MaxActualDistance", modifiers, **{"from": who, "to": cover, "distance": distance})

    return Scope(
        [near(HITMAN, 8.0), near(OTHER, 3.0, NOT)],
        [
            Scope(
                [near(ME, 1.0, NOT)],
                steps=[
                    do("MoveToTargetActualPosition", target=cover, distance=0.0, speed="Sprinting", precise=1),
                ],
                label="Run to it",
            ),
            _stay_down("Stay down while it hurts"),
            Scope(
                [when("IsCurrent", ABORT, target=ME, event="NeedCover")],
                steps=[do("StandAndAim", target=OTHER, crouch=1)],
                label="Duck",
            ),
            _stand_up(when("MaxExpired", ABORT, target=ME, event="NeedCover", time=1.0), "Rise"),
            _stand_up(when("MaxSharedEventExpired", ABORT, target=ME, event="Wounded", time=1.0), "Get up again"),
            Scope(
                [when("IsCurrent", target=OTHER, event="InSight"), _until_hit()],
                steps=[
                    *_shoot(),
                    do("RenewEvent", entity=ME, event="NeedCover", comment="Duck between shots", duration=2.5),
                ],
                label="Shoot from cover",
            ),
            Scope(
                steps=[
                    # Hears where the guard is and aims there, which also turns him that way. AlertedStand wouldn't
                    do("UpdateKnownLocation", target=OTHER),
                    do("Aim", target=OTHER, duration=0.5),
                    do("RenewEvent", entity=ME, event="NeedCover", comment="Stay down for now", duration=1.0),
                ],
                label="Wait for the guard",
            ),
        ],
        label="Fight from cover %d" % (number + 1),
    )


def partner():
    """
    Follows 47, sneaks when he does, and keeps watch while he drags a body. Fights the guards who fight 47, from the
    first cover near him, and stays down for some seconds when he is hit
    """
    in_sight = when("IsCurrent", target=OTHER, event="InSight")
    look_around = do("PlayAnimation", animation="Investigate_LookAround", blocking_time=-1.0)
    fight = Scope(
        _fighting(),
        [
            Scope(
                [when("IsSituationTarget", situation=FIGHT, target=HITMAN)],
                steps=_stop_fighting(),
                label="Never fight 47",
            ),
            Scope(
                [when("IsSharedEventCurrent", target=OTHER, event="Dead")],
                steps=_stop_fighting(),
                label="The guard is dead",
            ),
            Scope(
                [when("IsSharedEventCurrent", target=OTHER, event="Pacified")],
                steps=_stop_fighting(),
                label="The guard is knocked out",
            ),
            Scope(
                [
                    # While 47 fights, a guard only pauses, such as to change his target
                    when("IsSharedEventCurrent", NOT, target=OTHER, event="InCombat"),
                    when("IsSharedEventCurrent", NOT, target=HITMAN, event="InCombat"),
                ],
                steps=_stop_fighting(),
                label="The guard gave up",
            ),
            Scope(
                [when("HasTension", NOT, tension="Combat")],
                steps=[do("SetTension", tension="Combat")],
                label="Get tense",
            ),
            _draw_weapon(),
            Scope(
                [when("IsOrderInvalid", situation=FIGHT)],
                steps=[do("AbandonOrder", situation=FIGHT)],
                label="The place is taken",
            ),
            Scope(
                [when("IsCurrent", NOT, target=OTHER, event="InSight"), *_enemy(NEXT)],
                steps=_stop_fighting()[:2] + _attack(NEXT, "This guard is in sight, the other one isn't"),
                label="Turn to a guard in sight",
            ),
            *(_cover(number) for number in range(COVERS)),
            _stay_down("Crouch while it hurts"),
            _stand_up(when("MaxSharedEventExpired", ABORT, target=ME, event="Wounded", time=1.0), "Get up"),
            Scope([in_sight, _until_hit()], steps=_shoot(), label="Shoot from here"),
            Scope(
                steps=[
                    do("UpdateKnownLocation", target=OTHER),
                    do("MoveToLocation", target=OTHER, distance=5.0, must_be_visible=1),
                    do("AlertedStand", target=OTHER, duration=1.0, variance=0.5),
                ],
                label="Look for the guard",
            ),
        ],
        label="Fight",
    )
    assist = Scope(_enemy(OTHER), steps=_attack(OTHER, "This guard fights 47"), label="Help 47 against a guard")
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
            _wounded(),
            fight,
            assist,
            Scope(
                [when("IsSharedEventCurrent", ABORT, target=HITMAN, event="InCombat")],
                steps=[look_around],
                label="Look for who fights 47",
            ),
            Scope(
                [when("HasTension", tension="Combat")], steps=[do("SetTension", tension="Ambient")], label="Calm down"
            ),
            _startled("Turn to a shot", "SoundGunShot", 2.0),
            watch,
            Scope([_farther(12.0)], steps=[_go_to_hitman(2.5, "Jogging")], label="Left behind, so run"),
            Scope([sneaking, _farther(4.0)], steps=[_go_to_hitman(2.5, "Sneaking")], label="Sneak along"),
            Scope([_farther(4.0)], steps=[_go_to_hitman(2.5, "Walking")], label="Follow 47"),
            Scope(steps=[do("AlertedStand", target=HITMAN, duration=-1.0)], label="Wait beside 47"),
        ]
    )
    covers = ["Cover %d" % (number + 1) for number in range(COVERS)]
    return Tree(root, covers, {1: "noise", 2: "enemy", 3: "fight", 4: "next enemy"})


def guard():
    """
    For the guards of a scene with a partner: they turn to him for some seconds when he shoots, and then back to 47. Else
    they do what all guards do, which includes the fight against 47. The game's own fight only works against him
    """
    partner = (SCENE, 0)

    def turn(comment):
        return [
            # Not to him again for some time
            do("RenewEvent", entity=partner, event="ReactedTo", comment="Turned to the partner", duration=14.0),
            *_attack(partner, comment),
        ]

    in_sight = when("IsCurrent", target=partner, event="InSight")
    fight = Scope(
        _fighting(when("IsSituationTarget", situation=FIGHT, target=partner)),
        [
            Scope(
                [when("IsSharedEventCurrent", target=partner, event="Dead")],
                steps=_stop_fighting(),
                label="The partner is dead",
            ),
            Scope(
                [
                    when("MinAge", target=partner, event="ReactedTo", age=6.0),
                    when("IsSharedEventCurrent", target=HITMAN, event="InCombat"),
                ],
                steps=_stop_fighting(),
                label="Back to 47",
            ),
            _draw_weapon(),
            Scope([in_sight], steps=_shoot(), label="Shoot at the partner"),
            Scope(steps=_stop_fighting(), label="Lost sight of him"),
        ],
        label="Fight the partner",
    )
    notice = Scope(
        [
            when("IsSharedEventCurrent", ABORT, target=partner, event="Shooting"),
            in_sight,
            when("IsExpired", target=partner, event="ReactedTo", time=0.0),
        ],
        [
            Scope(
                _fighting(when("IsSituationTarget", NOT, situation=FIGHT, target=partner)),
                steps=_stop_fighting()[:2] + turn("The partner of 47 shoots at us"),
                label="Turn from 47 to the partner",
            ),
            Scope(
                [when("InSituation", NOT, type="ProtoCombat")],
                steps=turn("The partner of 47 fights us"),
                label="Turn to the partner",
            ),
        ],
        label="The partner shoots",
    )
    return Tree(Scope(scopes=[fight, notice]), ["Partner"], {2: "target", 3: "fight"})


EXAMPLES = {
    "EMPTY": ("New Tree", "An actor who only stands and looks at 47", empty),
    "DOG": ("Dog", "A dog that follows 47, and goes to see what makes a sound and who it meets", dog),
    "PARTNER": (
        "Partner for 47",
        "Someone who follows 47, sneaks with him, keeps watch and fights beside him",
        partner,
    ),
    "GUARD": (
        "Guard against the Partner",
        "For the guards of a scene with a partner, so that they shoot at him as well. The rest is up to the game's tree",
        guard,
    ),
}
