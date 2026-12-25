import os
import tempfile

import bpy
from bpy.props import StringProperty
from bpy.types import Operator
from bpy_extras.io_utils import ExportHelper, ImportHelper


def _collection(context):
    return context.view_layer.active_layer_collection.collection


class ImportVTXD(Operator, ImportHelper):
    """Put the vertex paint of a VertexData (.vtxd) on the meshes of the active collection,
    imported from the PRIM it belongs to. It becomes their "VTXD" colour attribute"""

    bl_idname = "import_mesh.glacier_vtxd"
    bl_label = "Import VTXD Vertex Paint"
    bl_options = {"UNDO"}
    filename_ext = ".VTXD"
    filter_glob: StringProperty(default="*.vtxd", options={"HIDDEN"})

    def execute(self, context):
        from . import bl_vtxd

        collection = _collection(context)
        try:
            warnings = bl_vtxd.load_vtxd(collection, self.filepath)
        except (OSError, ValueError, IndexError, EOFError) as error:
            self.report({"ERROR"}, "Couldn't read the VTXD: %s" % error)
            return {"CANCELLED"}
        for warning in warnings:
            self.report({"WARNING"}, warning)
        return {"FINISHED"}


class ExportVTXD(Operator, ExportHelper):
    """Save the "VTXD" colour attribute of the meshes of the active collection as a
    VertexData (.vtxd), for the PRIM exported from the same collection"""

    bl_idname = "export_mesh.glacier_vtxd"
    bl_label = "Export VTXD Vertex Paint"
    filename_ext = ".VTXD"
    filter_glob: StringProperty(default="*.vtxd", options={"HIDDEN"})

    def execute(self, context):
        from ..file_prim import bl_export_prim

        collection = _collection(context)
        # The vertices are those of the exported PRIM, which this exports aside
        handle, prim_path = tempfile.mkstemp(suffix=".PRIM")
        os.close(handle)
        try:
            result = bl_export_prim.save_prim(
                collection, filepath=prim_path, vtxd_filepath=self.filepath
            )
        finally:
            if os.path.exists(prim_path):
                os.remove(prim_path)
        if result != {"FINISHED"}:
            return {"CANCELLED"}
        self.report({"INFO"}, "Saved %s" % os.path.basename(self.filepath))
        return {"FINISHED"}


def menu_func_import(self, context):
    self.layout.operator(ImportVTXD.bl_idname, text="Glacier VertexData (.vtxd)")


def menu_func_export(self, context):
    self.layout.operator(ExportVTXD.bl_idname, text="Glacier VertexData (.vtxd)")


classes = [ImportVTXD, ExportVTXD]


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file_import.append(menu_func_import)
    bpy.types.TOPBAR_MT_file_export.append(menu_func_export)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
    bpy.types.TOPBAR_MT_file_export.remove(menu_func_export)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
