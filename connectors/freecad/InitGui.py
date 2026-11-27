# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""FreeCAD add-on entry: adds "OpenPLM.AI" to FreeCAD's Tools menu (connectors/freecad/sor_freecad.py)."""
import FreeCADGui as Gui

try:
    from PySide6 import QtCore
except ImportError:
    from PySide2 import QtCore


class _ShowSoR:
    def GetResources(self):
        return {"MenuText": "OpenPLM.AI", "ToolTip": "Check items out of and into OpenPLM.AI"}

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
            item = action.menu().addAction("OpenPLM.AI")
            item.triggered.connect(lambda: Gui.runCommand("SoR_Show"))
            return


QtCore.QTimer.singleShot(3000, _add_to_tools_menu)        # once the main window and its menus exist
