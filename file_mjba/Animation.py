"""
Kept for scripts that used the first animation importer. The work is now done by
bl_animation.py, this gives it the old interface.
"""

import bpy

from . import bl_animation


class Animation:
    """An MJBA animation for one armature object"""

    def __init__(self, object, mjba_path, mrtr_path="", keep_lengths=True, root_motion=True):
        self.object = object
        self.mjba_path = mjba_path
        self.mrtr_path = mrtr_path
        self.keep_lengths = keep_lengths
        self.root_motion = root_motion
        self.warnings = []

    def import_animation(self, *_ignored):
        """Puts the animation on the armature as a new action. Returns the warnings."""
        self.warnings = bl_animation.import_animation(
            bpy.context,
            self.object,
            self.mjba_path,
            self.mrtr_path,
            self.keep_lengths,
            self.root_motion,
        )
        return self.warnings

    def apply_animation(self):
        """The animation is applied while importing, this only shows the first frame"""
        scene = bpy.context.scene
        scene.frame_set(scene.frame_start)

    def export_animation(self, object=None, filepath=None):
        """
        Writes the armature's animation as a MJBA, by default over a copy of the original
        next to it. Returns the frame count.
        """
        if filepath is None:
            root, extension = self.mjba_path.rsplit(".", 1)
            filepath = root + "_export." + extension
        return bl_animation.export_animation(
            bpy.context,
            object or self.object,
            filepath,
            self.mjba_path,
            self.mrtr_path,
            self.keep_lengths,
            self.root_motion,
        )
