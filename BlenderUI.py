import bpy


def MessageBox(message="", title="Glacier Engine", icon="INFO"):
    # Without a window (blender --background) there is nothing to show it in
    if bpy.app.background:
        print("%s: %s" % (title, message))
        return

    def draw(self, context):
        self.layout.label(text=message)

    bpy.context.window_manager.popup_menu(draw, title=title, icon=icon)
