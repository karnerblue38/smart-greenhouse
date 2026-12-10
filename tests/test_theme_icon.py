"""Цвет иконки при несовпадении системной и выбранной темы."""

# ruff: noqa: E402
import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pytestqt")

from PyQt6.QtCore import QSettings
from PyQt6.QtGui import QColor, QPalette

from desktop.window import MainWindow


@pytest.mark.parametrize("night", [False, True])
def test_theme_icon_uses_atlas_palette_from_first_frame(qtbot, qapp, tmp_path, night):
    settings = QSettings(str(tmp_path / "theme.ini"), QSettings.Format.IniFormat)
    if night:
        settings.setValue("atlas_theme", "night")
    original = qapp.palette()
    system = QPalette(original)
    system.setColor(QPalette.ColorRole.Text, QColor("black" if night else "white"))
    qapp.setPalette(system)
    try:
        window = MainWindow(settings=settings, auto_connect=False)
        qtbot.addWidget(window)
        window.show()
        button = window.theme_button
        for index, expected_night in enumerate((night, not night, night)):
            if index:
                button.click()
            qapp.processEvents()
            assert button.isChecked() == expected_night
            icon = button.icon().pixmap(32, 32).toImage()
            pixels = [
                icon.pixelColor(x, y) for x in range(icon.width()) for y in range(icon.height())
            ]
            ink = max(pixels, key=QColor.alpha)
            assert ink.alpha() == 255
            assert ink.name() == button.palette().buttonText().color().name()
    finally:
        qapp.setPalette(original)
