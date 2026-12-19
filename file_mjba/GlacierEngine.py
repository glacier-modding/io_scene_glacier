"""Kept for scripts that used the first animation importer, see Animation.py"""

from .Animation import Animation


class GlacierEngine:
    def __init__(self):
        self.animation = None

    def import_animation(self, object, mjba_path, mrtr_path=""):
        self.animation = Animation(object, mjba_path, mrtr_path)
        return self.animation.import_animation()

    def export_animation(self, object, filepath=None):
        if self.animation is None:
            raise RuntimeError("Import an animation first, its MJBA is needed to export")
        return self.animation.export_animation(object, filepath)
