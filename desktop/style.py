"""Дневная и ночная палитры ботанического атласа."""

from dataclasses import asdict, dataclass
from pathlib import Path
from string import Template

from PyQt6.QtCore import QObject
from PyQt6.QtGui import QColor, QFontDatabase, QGuiApplication, QPalette
from PyQt6.QtWidgets import QApplication

UI_FONTS = ["Onest", "Helvetica Neue", "Arial", "DejaVu Sans"]


def _install_font():
    app = QApplication.instance()
    if app.property("onestLoaded"):
        return
    path = Path(__file__).resolve().with_name("assets") / "Onest.ttf"
    if QFontDatabase.addApplicationFont(str(path)) >= 0:
        font = app.font()
        font.setFamilies(UI_FONTS)
        app.setFont(font)
        app.setProperty("onestLoaded", True)


@dataclass(frozen=True)
class _Colors:
    paper: str
    panel: str
    ink: str
    sub: str
    line: str
    faint: str
    accent: str
    wash: str
    ok: str
    warning: str
    dot: str


_DAY = _Colors(
    paper="#f8f8f2",
    panel="#f8f8f2",
    ink="#1d2521",
    sub="#505c51",
    line="#b8c0b5",
    faint="#dce1d7",
    accent="#a1371e",
    wash="#efdfd2",
    ok="#285e45",
    warning="#984719",
    dot="#778675",
)
_NIGHT = _Colors(
    paper="#0e1515",
    panel="#111a19",
    ink="#e5eee4",
    sub="#a2b3aa",
    line="#455650",
    faint="#293933",
    accent="#92ecce",
    wash="#193a32",
    ok="#a5d6b8",
    warning="#ffc480",
    dot="#56776d",
)


def _palette(colors):
    palette = QPalette(QGuiApplication.palette())
    role = QPalette.ColorRole
    for key, value in {
        role.Window: colors.paper,
        role.Base: colors.panel,
        role.AlternateBase: colors.paper,
        role.WindowText: colors.ink,
        role.Text: colors.ink,
        role.ButtonText: colors.ink,
        role.Button: colors.panel,
        role.PlaceholderText: colors.sub,
        role.Accent: colors.accent,
        role.Highlight: colors.wash,
        role.HighlightedText: colors.ink,
        role.Link: colors.ok,
        role.LinkVisited: colors.accent,
        role.Light: colors.panel,
        role.Midlight: colors.faint,
        role.Mid: colors.line,
        role.Dark: colors.line,
        role.Shadow: colors.dot,
        role.ToolTipBase: colors.panel,
        role.ToolTipText: colors.ink,
    }.items():
        palette.setColor(key, QColor(value))
    for key in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, key, QColor(colors.sub))
    return palette


_QSS = Template("""
QMainWindow, QDialog, #central, #monitorBody { background: $paper; color: $ink; }
QLabel { color: $ink; background: transparent; }
#sampleStamp, #errorBanner { font-size: 16px; font-weight: 500; }
#toolbar { background: rgba(4,24,22,35); border: 0; border-bottom: 1px solid rgba(255,255,255,70); }
#toolbar[scrolled="true"] { background: #0a2422; }
#toolbar #brand { color: #fffdf3; font-size: 17px; font-weight: 600; }
#sampleStrip { background: $footer; border: 0; border-top: 1px solid rgba(255,255,255,70); }
#sampleStrip QLabel { color: #edf4ec; font-size: 14px; }
#sampleStrip #sampleStatus, #sampleStrip #hint { color: #bed2ca; font-size: 13px; }
#sampleStrip #sampleIndicator, #sampleStrip #sampleStatus[tone="ok"] {color: #cfffa4;}
#sampleStrip #sampleStatus[tone="warning"],
#sampleStrip #sampleIndicator[tone="warning"] {color:#ffd593;}
#toolbar QPushButton, #sampleStrip #primary { color: #fffdf3; background: rgba(7,28,26,75);
    border: 1px solid rgba(255,255,255,115); border-radius: 19px; padding: 0;
    font-size: 14px; font-weight: 500; }
#sampleStrip #primary { min-width: 107px; min-height: 36px; }
#sampleStrip #primary:disabled { color: #99aba6; }
#toolbar QPushButton:hover, #sampleStrip #primary:hover { background: rgba(135,185,149,75); }
#toolbar QPushButton:focus, #sampleStrip #primary:focus {border-color: #ddffa7;}
#toolbar #navigation { border: 0; border-radius: 0; border-bottom: 2px solid transparent;
    color: #dbe8df; background: transparent; font-size: 15px; padding: 6px 6px; }
#toolbar #navigation:checked, #toolbar #navigation:focus, #toolbar #navigation:hover {
    color: #fffdf3; border-bottom-color: #d7ffa1; }
#brandMark { color: $paper; background: $ink; border-radius: 1px; }
#pageTitle, QDialog #sectionTitle { color: $ink; font-size: 30px; font-weight: 600; }
#sectionTitle { color: $ink; font-size: 20px; font-weight: 600; }
#subtitle { color: $sub; font-size: 16px; }
#hint, #deviceId { color: $sub; font-size: 15px; }
#deviceId { font-family: "$mono"; }
#surface { background: $paper; border: 0; }
QLabel[tone="ok"], #hint[tone="ok"] { color: $ok; }
QLabel[tone="warning"], QLabel[tone="error"], #hint[tone="warning"], #hint[tone="error"],
#errorBanner { color: $accent; }
QLabel[tone="muted"] { color: $sub; }
QGroupBox { background: $panel; color: $ink; border: 1px solid $line;
    margin-top: 9px; padding: 14px 10px 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QPushButton, QToolButton {
    color: $ink; background: $panel; border: 1px solid $line; border-radius: 2px;
    padding: 5px 9px; min-height: 24px; font-size: 15px; font-weight: 600;
}
QPushButton:hover, QToolButton:hover { border-color: $ink; background: $faint; }
QPushButton:pressed, QToolButton:pressed { background: $wash; border-color: $accent; }
#primary { color: $paper; background: $ink; border-color: $ink; }
#primary:hover { background: $sub; border-color: $sub; }
#connectionToggle { background: transparent; border-color: transparent; color: $ink; }
#connectionToggle:hover { border-color: $line; background: $faint; }
QLineEdit, QComboBox, QAbstractSpinBox {
    color: $ink; background: $panel; selection-background-color: $wash;
    selection-color: $ink; border: 1px solid $line; border-radius: 2px;
    padding: 4px 6px; min-height: 24px; font-size: 16px;
}
QCheckBox::indicator:unchecked {
    background: $panel; border: 1px solid $sub; border-radius: 1px;
}
QDialog QLabel, QCheckBox { font-size: 15px; }
QCheckBox { color: $ink; spacing: 6px; border: 1px solid transparent; padding: 2px; }
QTableView, QListWidget, QComboBox QAbstractItemView {
    background: $panel; alternate-background-color: $paper; color: $ink;
    gridline-color: $line; selection-background-color: $wash; selection-color: $ink;
    border: 1px solid $line; font-size: 16px;
}
QTableView { border: 0; font-family: "$mono"; font-size: 15px; }
QTableView::item { border-bottom: 1px solid $faint; padding: 2px 3px; }
QListWidget::item { padding: 8px; border-bottom: 1px solid $faint; }
QListWidget::item:selected { background: $wash; color: $ink; }
QHeaderView::section {
    background: $panel; color: $sub; border: 0; border-bottom: 1px solid $line;
    font-size: 15px; font-weight: 600; padding: 4px;
}
QScrollArea { border: 0; background: transparent; }
QStatusBar { background: $paper; color: $sub; font-size: 15px; }
QToolTip { color: $ink; background: $panel; border: 1px solid $line; padding: 4px; }
QPushButton:disabled, QToolButton:disabled, #primary:disabled,
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled {
    color: $sub; background: $paper; border-color: $faint;
}
QPushButton:focus, QToolButton:focus, #primary:focus, #connectionToggle:focus {
    border: 2px solid $accent; padding: 4px 8px; }
QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus {
    border: 2px solid $accent; padding: 3px 5px;
}
QCheckBox:focus { border: 2px solid $accent; padding: 1px; }
QTableView:focus, QListWidget:focus { border: 2px solid $accent; }
""")


class _WindowTheme(QObject):
    def set_night(self, night):
        colors = _NIGHT if night else _DAY
        # При первом показе палитра самого окна ещё может быть системной.
        self.ink = QColor(colors.ink)
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
        # QPainter, всплывающие меню и дочерние диалоги используют ту же палитру.
        QGuiApplication.setPalette(_palette(colors))
        footer = "#05121f" if night else "#081e1a"
        self.parent().setStyleSheet(_QSS.substitute(asdict(colors), mono=mono, footer=footer))


def install_window_theme(window, night=False):
    """Применяет выбранную оператором тему ко всему приложению и рабочему окну."""
    _install_font()
    controller = _WindowTheme(window)
    controller.set_night(night)
    return controller
