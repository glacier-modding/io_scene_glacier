<a href="https://glaciermodding.org/docs/modding/hitman/tools/blender/">
	<img src="https://img.shields.io/badge/docusaurus-glaciermodding.org-brightgreen" />
</a>

# Glacier 2 Blender addon
*View and create assets from the Glacier 2 game engine.*  

![lod_slider](https://user-images.githubusercontent.com/43296291/203970131-4080b2cb-c09e-49e4-b8a9-5aa9a9a61d50.gif)

## Supported Titles and Features
The following games are supported by this addon:

 * Hitman 2016
 * Hitman 2
 * Hitman 3
 * 007 First Light (`.prim` and `.borg` only)

The addon supports the following formats:

| Extension     | Description                    | Can import | Can export |
| ------------- | ------------------------------ |:----------:|:----------:|
| .prim         | Standard RenderPrimitive       |    Yes     |    Yes     |
| .weightedprim | Weighted RenderPrimitive       |    Yes     |    Yes     |
| .linkedprim   | Linked RenderPrimitive         |    Yes     |    Yes     |
| .borg         | AnimationBoneData              |    Yes     |    Yes     |
| .aloc         | Physics                        |    Yes     |    Yes     |
| .mjba         | MorphemeJointBoneAnimationData |    Yes     |    Yes     |
| .mrtr         | MorphemeRuntimeRig             |    Yes     |    Yes     |
| .atmd         | Animation events               |    Yes     |    Yes     |
| .vtxd         | VertexData                     |    Yes     |    Yes     |
| .aibz         | AI behavior tree               |    Yes     |    Yes     |
 
*Support for more formats or titles may be added in the future*

A whole outfit can be imported at once from its entity JSON, onto one armature (*File > Import > Glacier Outfit*). This
gets the meshes and textures from the game with `rpkg-cli`, the command line version of
[RPKG Tool](https://github.com/glacier-modding/RPKG-Tool/releases/latest), and `HMTextureTools` of
[TonyTools](https://github.com/AnthonyFuller/TonyTools/releases/latest). Unpack both to a folder in that of the game, such as
`HITMAN 3\Tools`, or set their paths in the preferences of the add-on. If Simple Mod Framework 2 is still in the folder of
the game, those that it came with are found too.
The armature also gets the rig (MRTR) that the game's animations of people are made for, to import or make animations.

Entity JSONs, materials and textures are exported in the formats of Simple Mod Framework 3 and GlacierKit 2. Outfits and
sequences can also be imported from the entity JSONs of the versions before.

Files that are named by their hash are exported with what they refer to, such as the rig of an animation: new ones as
`.metadata.json` for Simple Mod Framework 3, and as `.meta.json` for RPKG Tool and version 2. Only the `.metadata.json` has to
be next to the file in the mod. An edited mesh or animation of the game gets a `.metadata.json` too, from the one that
GlacierKit saved next to the file it was imported from, or from RPKG Tool's `.meta` or `.meta.json`, as version 3
needs it even when the file replaces one of the game.

AI behavior trees, which decide what NPCs do, can be seen, edited and made in the *AI Behavior Tree* editor. Its *Behavior
Tree* menu imports the trees of Hitman 3 from the game or from a file, exports them, and makes new ones: an empty one, a
dog that follows 47, a partner who fights beside him from cover, or one for the guards so that they fight the partner too.
They can also be exported and imported as `.behavior.txt`, the text of
[hitman-behavior](https://github.com/atampy25/hitman-behavior). Simple Mod Framework 3 takes it in a content folder in place
of the `.aibz`, and GlacierKit extracts the trees of the game as it.

To use a tree in a scene:

1. Export it as an `.aibz` with *Entity for Scenes*. The files go in the content folder of the mod, along with the
   `_behavior.entity.json`, which has the tree and what starts it.
2. Use *Copy Entity for a Scene* and paste that into the entity JSON of the scene. Set `m_pActor` to the NPC, and the others
   to what the tree uses: *Cover 1* to *3* of the partner are entities at places to fight from, such as behind a desk, and
   can be left empty. *Partner* of the guards is the NPC of the partner.
3. Trigger its *Promote* pin when the NPC should start to use the tree.

The game's own steps for gunfights only work against 47. *Cover Fight Season Two* crashes the game when the NPC fights
someone else, so the examples aim, shoot and duck with steps of their own.

Bullets of NPCs go through other NPCs without hurting them, unless the scene allows it for each one's weapon. To let the
partner and the guards hurt each other, the scene needs, for each of them:

* A `ZActorItemAction` with the NPC as its `m_pActor` and someone to shoot at as its `m_rShootTarget`. Its *Shoot* pin fires
  one shot, and from then on the weapon that the NPC has in hand can hurt NPCs.
* Something to trigger that pin once the weapon is in hand: a `ZActorKnowledgeCondition` for `AISET_Shooting`, a
  `valuebool_changed` template with that as its `m_rValueEntity`, and a `ZVoidSignalOnceEntity` between its *OnTrue* and
  *Shoot*.

The partner goes down for some seconds when he is hit, and has the shared event `AISET_Wounded` for as long. A
`ZAIModifierActor` with `m_bBlockDeath`, set and cleared by a condition for that event, protects him meanwhile. Nothing that
we know of gives an NPC health back, so give his outfit plenty of `m_fHitPoints`.

With [ZHMModSDK](https://github.com/OrfeasZ/ZHMModSDK)'s Editor mod, objects can also be linked to entities of the running
game, such as the parts of an outfit, so that moving one moves the other, and reshaping an outfit part shows in the game
(*Glacier* tab > *Editor Connection*).
 
## Requirements
 - Blender **3.0.0** or above

## Installation
 - Download the addon: **[Glacier 2  addon](https://github.com/glacier-modding/io_scene_glacier/archive/master.zip)**
 - Install the addon in blender like so:
   - go to *Edit > Preferences > Add-ons.*
   - use the *Install…* button and use the File Browser to select the `.zip`

## Credits

 * [PawREP](https://github.com/pawREP)
   * For making the original `.PRIM` editing tool known as PrimIO that was used as a reference.


 * [Khronos Group](https://github.com/KhronosGroup)
   * For making glTF-Blender-IO that was used as a reference addon.
   

 * [Atampy25](https://github.com/atampy25)
   * For [hitman-behavior](https://github.com/atampy25/hitman-behavior), which the fields of the steps and conditions of behavior trees are from.
