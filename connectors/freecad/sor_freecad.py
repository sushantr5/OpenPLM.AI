# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""The System of Record panel inside FreeCAD: the designer's connector (docs/18 §8).

A dock panel in FreeCAD's window. Sign in, see your work, check an item out (the engine's edit lease; the model and,
for an assembly, its component files come into your workspace and open in FreeCAD), edit with FreeCAD as usual, then
check in under a change: one change set with the new files, renditions, measured masses, the assembly's file references
and BOM, and the releases, submitted for signature. After the design authority signs, commit from here; the leases go
back.

The workflow is CAD-neutral (connectors/workspace.py); this file is only FreeCAD's part: the panel, saving open
documents, and reading/exporting models through the same FreeCAD adapter agents use (agenthost/adapters/freecad.py),
so a person's renditions and an agent's are made by the same recipe.

Install: copy or link connectors/freecad into FreeCAD's Mod folder (it is an add-on: Init.py, InitGui.py), or run
  import sor_freecad; sor_freecad.show("http://127.0.0.1:8765")
from FreeCAD's Python console with this folder on sys.path.
"""
import datetime
import os
import sys

import FreeCAD as App
import FreeCADGui as Gui

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repository root
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agenthost import cad as CAD                      # noqa: E402  (CAD-neutral core: attribute map, preview)
from agenthost.adapters.freecad import FreeCadAdapter  # noqa: E402
from connectors.client import ApiError, Client         # noqa: E402
from connectors.workspace import CheckInError, Workspace  # noqa: E402

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:                                    # FreeCAD 0.21 / 1.0 builds with Qt5
    from PySide2 import QtCore, QtGui, QtWidgets

PANEL = None
ACCENT = "#2f5bd0"


class FreeCadSession:
    """FreeCAD's side of the connector contract (connectors/workspace.py)."""
    extension, native_format = ".FCStd", "fcstd"

    def __init__(self):
        self.fc = FreeCadAdapter()

    def tool(self):
        return "freecad@" + ".".join(App.Version()[:3])

    def save_modified(self, folder):
        folder = os.path.normcase(os.path.abspath(folder))
        for doc in App.listDocuments().values():
            if not doc.FileName or os.path.normcase(os.path.dirname(os.path.abspath(doc.FileName))) != folder:
                continue
            gdoc = Gui.getDocument(doc.Name)
            if gdoc is not None and gdoc.Modified:
                doc.save()

    def info(self, path):
        out = self.fc.summary(path)
        if out["kind"] == "assembly":
            out["components"] = self.fc.components(path)
        return out

    def export_step(self, path, out):
        self.fc.export(path, "step", out)

    def preview(self, path, out):
        CAD.preview(path, out)


def tidy(doc):
    """Show each model's result, hide what it is built from. Models saved by headless FreeCAD (an agent's, or the
    renditions service's) carry no display state, so without this a freshly checked-out model can look empty."""
    for o in doc.Objects:
        vo = getattr(o, "ViewObject", None)
        if vo is None or o.TypeId.startswith("Spreadsheet"):
            continue
        if o.TypeId in ("App::Origin", "App::Line", "App::Plane", "App::Point"):
            vo.Visibility = False
            continue
        consumed = any(parent.TypeId != "App::Part" for parent in o.InList)    # an input of a boolean or fusion
        vo.Visibility = not consumed


# ------------------------------------------------------------------------------------------------ the panel
class Panel(QtWidgets.QDockWidget):
    def __init__(self, base, workspace_root):
        super().__init__("OpenPLM.AI")
        self.setObjectName("SoRConnector")
        self.client, self.ws, self.root = Client(base), None, workspace_root
        self.cad = FreeCadSession()
        body = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(body)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        head = QtWidgets.QLabel(f"<b style='font-size:15px'>System of Record</b><br>"
                                f"<span style='color:#cfdcff'>{base}</span>")
        head.setStyleSheet(f"background:{ACCENT}; color:white; padding:8px 10px; border-radius:6px;")
        lay.addWidget(head)

        row = QtWidgets.QHBoxLayout()
        self.person = QtWidgets.QComboBox()
        self.signin = QtWidgets.QPushButton("Sign in")
        self.signin.clicked.connect(self.do_signin)
        row.addWidget(self.person, 1)
        row.addWidget(self.signin)
        lay.addLayout(row)
        self.who = QtWidgets.QLabel("Not signed in")
        self.who.setStyleSheet("color:#556")
        lay.addWidget(self.who)

        box = QtWidgets.QGroupBox("My work")
        bl = QtWidgets.QVBoxLayout(box)
        self.work = QtWidgets.QListWidget()
        self.work.setMaximumHeight(84)
        self.work.itemClicked.connect(self.pick_work)
        bl.addWidget(self.work)
        lay.addWidget(box)

        box = QtWidgets.QGroupBox("Open from the record")
        bl = QtWidgets.QGridLayout(box)
        self.item = QtWidgets.QLineEdit()
        self.item.setPlaceholderText("Item, e.g. P-501")
        self.checkout_btn = QtWidgets.QPushButton("Check out")
        self.checkout_btn.setStyleSheet(f"background:{ACCENT}; color:white; padding:4px 10px; border-radius:4px;")
        self.checkout_btn.clicked.connect(lambda: self.do_checkout(True))
        self.open_btn = QtWidgets.QPushButton("Open read-only")
        self.open_btn.clicked.connect(lambda: self.do_checkout(False))
        bl.addWidget(self.item, 0, 0, 1, 2)
        bl.addWidget(self.checkout_btn, 1, 0)
        bl.addWidget(self.open_btn, 1, 1)
        lay.addWidget(box)

        box = QtWidgets.QGroupBox("Workspace")
        bl = QtWidgets.QVBoxLayout(box)
        self.table = QtWidgets.QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["File", "State", "Changed"])
        self.table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setMinimumHeight(150)
        bl.addWidget(self.table)
        lay.addWidget(box)

        box = QtWidgets.QGroupBox("Check in")
        bl = QtWidgets.QGridLayout(box)
        self.change = QtWidgets.QLineEdit()
        self.change.setPlaceholderText("Change, e.g. ECN-206")
        self.purpose = QtWidgets.QLineEdit()
        self.purpose.setPlaceholderText("What changed")
        self.release = QtWidgets.QCheckBox("Release when signed")
        self.release.setChecked(True)
        self.checkin_btn = QtWidgets.QPushButton("Check in")
        self.checkin_btn.setStyleSheet(f"background:{ACCENT}; color:white; padding:4px 10px; border-radius:4px;")
        self.checkin_btn.clicked.connect(self.do_checkin)
        bl.addWidget(QtWidgets.QLabel("Change"), 0, 0)
        bl.addWidget(self.change, 0, 1)
        bl.addWidget(QtWidgets.QLabel("Purpose"), 1, 0)
        bl.addWidget(self.purpose, 1, 1)
        bl.addWidget(self.release, 2, 0, 1, 2)
        bl.addWidget(self.checkin_btn, 3, 0, 1, 2)
        self.pending_lbl = QtWidgets.QLabel("")
        self.pending_lbl.setWordWrap(True)
        bl.addWidget(self.pending_lbl, 4, 0, 1, 2)
        prow = QtWidgets.QHBoxLayout()
        self.refresh_btn = QtWidgets.QPushButton("Refresh")
        self.refresh_btn.clicked.connect(self.refresh)
        self.commit_btn = QtWidgets.QPushButton("Commit")
        self.commit_btn.setEnabled(False)
        self.commit_btn.clicked.connect(self.do_commit)
        prow.addWidget(self.refresh_btn)
        prow.addWidget(self.commit_btn)
        bl.addLayout(prow, 5, 0, 1, 2)
        lay.addWidget(box)

        self.logbox = QtWidgets.QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setStyleSheet("font-family:Consolas; font-size:11px; background:#f6f8fb;")
        lay.addWidget(self.logbox, 1)
        self.setWidget(body)
        try:
            for p in self.client.people():
                self.person.addItem(p["principal"])
        except Exception as e:
            self.log(f"The system of record is not reachable: {e}")

    # ------------------------------------------------------------------ helpers
    def log(self, text):
        self.logbox.appendPlainText(f"{datetime.datetime.now():%H:%M:%S}  {text}")
        self.logbox.verticalScrollBar().setValue(self.logbox.verticalScrollBar().maximum())
        QtWidgets.QApplication.processEvents()

    def guard(fn):
        def run(self, *a):
            try:
                QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
                return fn(self, *a)
            except (ApiError, CheckInError, CAD.CadError) as e:
                self.log(f"Refused: {e}")
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
                self.show_files()
        return run

    def show_files(self):
        if not self.ws:
            return
        rows = self.ws.status()
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            for j, text in enumerate((r["file"], r["state"], "yes" if r["modified"] else "")):
                cell = QtWidgets.QTableWidgetItem(text)
                if j == 1 and r["state"] == "checked out":
                    cell.setForeground(QtGui.QColor(ACCENT))
                if j == 1 and r["state"] == "new":
                    cell.setForeground(QtGui.QColor("#1f7a4d"))
                self.table.setItem(i, j, cell)

    # ------------------------------------------------------------------ actions
    @guard
    def do_signin(self, *_):
        p = self.client.sign_in(self.person.currentText())
        self.who.setText(f"Signed in as <b>{p['principal']}</b> · " + ", ".join(p.get("roles") or p.get("teams") or []))
        folder = os.path.join(self.root, p["principal"].split(":")[-1])
        self.ws = Workspace(self.client, folder, self.cad, attribute_map=CAD.config()["attribute_map"], log=self.log)
        self.log(f"Signed in; workspace ...{os.sep}{os.path.basename(folder)}")
        self.load_work()
        self.refresh()

    def load_work(self):
        self.work.clear()
        for w in self.client.work():
            if w.get("state") in ("open", "claimed") and "engineering" in (w.get("task") or ""):
                it = QtWidgets.QListWidgetItem(f"{w.get('task')}")
                it.setData(QtCore.Qt.UserRole, w)
                self.work.addItem(it)

    def pick_work(self, it):
        w = it.data(QtCore.Qt.UserRole)
        number = next((t for t in (w.get("task") or "").replace(":", " ").split() if t.startswith("ECN-")), "")
        if number:
            self.change.setText(number)
        if w.get("part_number"):
            self.item.setText(w["part_number"])

    @guard
    def do_checkout(self, edit):
        pn = self.item.text().strip()
        out = self.ws.checkout(pn, edit=edit)
        path = self.ws.path(out["file"])
        doc = next((d for d in App.listDocuments().values()
                    if d.FileName and os.path.normcase(d.FileName) == os.path.normcase(path)), None)
        if doc is not None:
            App.closeDocument(doc.Name)                # reopen what was downloaded
        doc = App.openDocument(path)
        tidy(doc)
        Gui.ActiveDocument = Gui.getDocument(doc.Name)
        Gui.SendMsgToActiveView("ViewFit")
        Gui.activeDocument().activeView().viewIsometric()
        if out.get("lease"):
            until = datetime.datetime.fromtimestamp(out["lease"]["expires"])
            self.log(f"Edit lease on {out['file']} until {until:%H:%M}: nobody else can check it in meanwhile")

    @guard
    def do_checkin(self, *_):
        res = self.ws.checkin(self.change.text().strip(), self.purpose.text().strip() or "CAD check-in",
                              release=self.release.isChecked())
        for f in res["findings"]:
            self.log(f"  {f.get('rule')}: {f.get('message')}")
        self.refresh()

    @guard
    def refresh(self, *_):
        p = self.ws.pending() if self.ws else None
        if not p:
            self.pending_lbl.setText("")
            self.commit_btn.setEnabled(False)
            return
        signed = ", ".join(p["approvals"]) or "nobody yet"
        self.pending_lbl.setText(f"<b>{p['change_set']}</b>: {p['state']} · signed by {signed}")
        self.commit_btn.setEnabled(p["state"] == "Approved")
        if p["state"] == "Approved":
            self.commit_btn.setStyleSheet("background:#1f7a4d; color:white; padding:4px 10px; border-radius:4px;")

    @guard
    def do_commit(self, *_):
        out = self.ws.commit()
        if out.get("status") == "Committed":
            for tag in out.get("releases") or []:
                self.log(f"Released {tag}")
        else:
            self.log(f"Not committed: {out}")
        self.commit_btn.setEnabled(False)
        self.commit_btn.setStyleSheet("")
        self.refresh()


def show(base="http://127.0.0.1:8765", workspace_root=None):
    """Open the panel (once) on the right of FreeCAD's window."""
    global PANEL
    root = workspace_root or os.path.join(os.path.expanduser("~"), "SoR-Workspace")
    mw = Gui.getMainWindow()
    for old in mw.findChildren(QtWidgets.QDockWidget, "SoRConnector"):   # one panel, even after a module reload
        mw.removeDockWidget(old)
        old.setParent(None)
        old.deleteLater()
    PANEL = Panel(base, root)
    mw.addDockWidget(QtCore.Qt.RightDockWidgetArea, PANEL)
    PANEL.setMinimumWidth(360)
    PANEL.show()
    return PANEL
