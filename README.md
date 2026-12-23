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
 
*Support for more formats or titles may be added in the future*

A whole outfit can be imported at once from its entity JSON, onto one armature (*File > Import > Glacier Outfit*). This
gets the meshes from the game with `rpkg-cli`, which comes with
[RPKG Tool](https://github.com/glacier-modding/RPKG-Tool) and Simple Mod Framework.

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
   
