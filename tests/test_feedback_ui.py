import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "darwin":
    import PyQt5
    plugin_root = Path(PyQt5.__file__).parent / "Qt5/plugins"
    if not Path("/tmp/md_build/.venv/lib/python3.13/site-packages/PyQt5/Qt5/plugins/platforms/libqoffscreen.dylib").exists():
        raise RuntimeError("Run the UI check from a local (non-iCloud) Python environment; see README.")
    os.environ.setdefault("QT_PLUGIN_PATH", "/tmp/md_build/.venv/lib/python3.13/site-packages/PyQt5/Qt5/plugins")
sys.path.insert(0, str(ROOT))
from PyQt5.QtWidgets import QApplication
from core import feedback
from core.scanner import MediaFile
from core.deduplicator import DedupResult, DuplicateGroup, TAG_VIDEO_SAME
from ui.main_window import MainWindow

app = QApplication([])
tmp = tempfile.TemporaryDirectory(prefix="md-feedback-ui-")
db = os.path.join(tmp.name, "feedback.sqlite")
media = [MediaFile(path=os.path.join(tmp.name, name), size=100, mtime=i, media_type="video")
         for i, name in enumerate(("a.mp4", "b.mp4", "c.mp4"))]
group = DuplicateGroup(kind=TAG_VIDEO_SAME, files=media)
result = DedupResult(groups=[group], total_media=3, total_size=300)
win = MainWindow()
win.show()
app.processEvents()
assert win.btn_feedback.isVisibleTo(win)
assert win.ocr_check.isVisibleTo(win)
assert not win.ocr_check.isChecked()
win.result = result
win._all_detected_groups = [group]
win._unfiltered_groups = [group]
original_db_path = feedback.db_path
feedback.db_path = lambda: db
try:
    win._refresh_result_groups()
    items = [win.tree.topLevelItem(0).child(i) for i in range(3)]
    win.tree.clearSelection()
    win.tree.setCurrentItem(items[0])
    assert not win.btn_feedback.isEnabled()
    for item in items:
        item.setSelected(True)
    assert win.btn_feedback.isEnabled()
    assert "两两都不同" in win.feedback_hint.text()
    win._mark_selected_not_duplicate(items[:2])
    assert len(feedback.list_ignored(db_file=db)) == 1
    assert [len(g.files) for g in win.result.groups] == [2]

    assert feedback.clear_feedback(db_file=db)
    win._refresh_result_groups()
    items = [win.tree.topLevelItem(0).child(i) for i in range(3)]
    win._mark_selected_not_duplicate(items, media[2].path)
    assert len(feedback.list_ignored(db_file=db)) == 2
    assert feedback.is_ignored(media[0].path, media[2].path, db_file=db)

    assert feedback.clear_feedback(db_file=db)
    win._refresh_result_groups()
    items = [win.tree.topLevelItem(0).child(i) for i in range(3)]
    win.tree.clearSelection()
    for item in items:
        item.setSelected(True)

    class FakeMessage:
        Question = AcceptRole = RejectRole = 0
        choice = 0
        buttons = []
        def __init__(self, *args, **kwargs):
            pass
        def setWindowTitle(self, *args):
            pass
        def setIcon(self, *args):
            pass
        def setText(self, *args):
            pass
        def setInformativeText(self, *args):
            pass
        @classmethod
        def addButton(cls, *args, **kwargs):
            button = object()
            cls.buttons.append(button)
            return button
        def exec_(self):
            return 0
        def clickedButton(self):
            return self.buttons[self.choice]

    from unittest import mock
    with mock.patch("ui.main_window.QMessageBox", FakeMessage):
        win.btn_feedback.click()
    assert len(feedback.list_ignored(db_file=db)) == 3
    assert len(win.result.groups) == 0
    win._refresh_result_groups()
    assert len(win.result.groups) == 0

    assert feedback.clear_feedback(db_file=db)
    win._refresh_result_groups()
    items = [win.tree.topLevelItem(0).child(i) for i in range(3)]
    win.tree.clearSelection()
    win.tree.setCurrentItem(items[1])
    for item in items:
        item.setSelected(True)
    FakeMessage.choice = 1
    FakeMessage.buttons = []
    with mock.patch("ui.main_window.QMessageBox", FakeMessage):
        win._on_feedback_button()
    assert feedback.is_ignored(media[0].path, media[1].path, db_file=db)
    assert feedback.is_ignored(media[1].path, media[2].path, db_file=db)
    assert not feedback.is_ignored(media[0].path, media[2].path, db_file=db)
    assert len(feedback.list_ignored(db_file=db)) == 2
    print("MULTI-SELECT FEEDBACK UI OK")
finally:
    feedback.db_path = original_db_path
    win.close()
    tmp.cleanup()
