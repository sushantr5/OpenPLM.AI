"""FreeCAD add-on entry: adds "System of Record" to FreeCAD's Tools menu (connectors/freecad/sor_freecad.py)."""
import FreeCADGui as Gui

try:
    from PySide6 import QtCore
except ImportError:
    from PySide2 import QtCore


class _ShowSoR:
    def GetResources(self):
        return {"MenuText": "System of Record", "ToolTip": "Check items out of and into the system of record"}

    def Activated(self):
        import sor_freecad
        sor_freecad.show()

    def IsActive(self):
        return True


Gui.addCommand("SoR_Show", _ShowSoR())


def _add_to_tools_menu():
    mw = Gui.getMainWindow()
    for action in mw.menuBar().actions():
        if action.text().replace("&", "") == "Tools" and action.menu() is not None:
            item = action.menu().addAction("System of Record")
            item.triggered.connect(lambda: Gui.runCommand("SoR_Show"))
            return


QtCore.QTimer.singleShot(3000, _add_to_tools_menu)        # once the main window and its menus exist
