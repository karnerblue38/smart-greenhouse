"""Ручные команды, отчёты выходов и состояния ожидания без подключения к GPIO."""

# ruff: noqa: E402
import pytest

pytest.importorskip("PyQt6")
pytest.importorskip("pytestqt")

from PyQt6.QtCore import Qt

from desktop.control import ControlPanel


@pytest.fixture
def panel(qtbot):
    control = ControlPanel()
    qtbot.addWidget(control)
    control.set_motion_allowed(False)
    control.show()
    return control


def test_commands_need_connection_and_explicit_action(panel, qtbot):
    sent = []
    panel.command_requested.connect(lambda *args: sent.append(args))
    panel.light_switch.click()
    panel.servo_send.click()
    assert not sent and not panel.entries
    panel.set_available(True)
    panel.set_outputs(False, 41)
    assert panel.servo_angle.value() == 41
    panel.light_switch.click()
    panel.set_outputs(True, 41)
    qtbot.keyClick(panel.light_switch, Qt.Key.Key_Space)
    assert sent == [("light", True), ("light", False)]
    assert all(type(value) is bool for _, value in sent)
    assert panel.light_switch.text() == "Включён"

    panel.servo_slider.setValue(0)
    assert panel.servo_angle.value() == 0
    panel.servo_send.click()
    panel.servo_angle.setValue(180)
    assert panel.servo_slider.value() == 180
    panel.servo_send.click()
    panel.servo_angle.selectAll()
    qtbot.keyClicks(panel.servo_angle, "73")
    qtbot.keyClick(panel.servo_angle, Qt.Key.Key_Return)
    assert sent[2:] == [("servo", 0), ("servo", 180)]
    panel.servo_send.click()
    assert sent[-1] == ("servo", 73)
    assert all(type(value) is int for _, value in sent[2:])
    assert "41°" in panel.servo_status.text()
    assert all(
        widget.minimum() == 0 and widget.maximum() == 180
        for widget in (panel.servo_angle, panel.servo_slider)
    )


def test_pending_is_independent_of_telemetry_and_connection(panel):
    panel.set_available(True)
    panel.command_requested.connect(panel.set_pending)
    panel.set_outputs(False, 0)
    panel.servo_slider.setValue(108)
    panel.set_outputs(True, 50)
    assert panel.servo_angle.value() == 108
    panel.servo_send.click()
    assert "108°" in panel.entries[0] and "50°" in panel.servo_status.text()
    panel.set_available(False)
    panel.set_available(True)
    panel.set_outputs(False, 60)
    assert panel.servo_angle.value() == 108
    assert "60°" in panel.servo_status.text()
    assert "Ждём" in panel.connection.text()
    panel.finish_command("light", True, "succeeded", None)
    assert panel.light_switch.isEnabled()
    assert not panel.servo_send.isEnabled() and not panel.servo_angle.isEnabled()
    panel.finish_command("servo", 108, "succeeded", None)
    assert panel.light_switch.isEnabled() and panel.servo_send.isEnabled()
    assert "Выполнено" in panel.entries[0]
    assert "60°" in panel.servo_status.text()
    panel.set_outputs(False, 108)
    assert "108°" in panel.servo_status.text()


@pytest.mark.parametrize(
    "status, expected",
    [("unknown", "неизвестен"), ("failed", "Ошибка"), ("expired", "истёк")],
)
def test_failed_command_is_not_an_output_and_reset_clears_device(panel, status, expected):
    panel.set_available(True)
    panel.set_outputs(False, 10)
    panel.set_pending("light", True)
    panel.set_available(False)
    panel.finish_command("light", True, status, "Нет ответа от Pi")
    assert panel.light_switch.text() == "Нет данных"
    assert not panel.light_switch.isEnabled()
    assert expected in panel.journal_button.summary.text()
    assert "Нет ответа от Pi" in panel.journal.text()
    panel.journal_button.click()
    panel.reset()
    assert not panel.entries and not panel.journal.isVisible()
    assert panel.light_switch.text() == "Нет данных" and "нет данных" in panel.servo_status.text()
    assert not panel.servo_send.isEnabled() and panel.servo_angle.value() == 90


@pytest.mark.parametrize("width", [285, 320, 510, 810, 1200])
def test_control_layout_keeps_both_channels_and_journal_visible(panel, width, qapp):
    panel.resize(width, 420)
    panel.set_night(True)
    panel.set_available(True)
    panel.set_outputs(True, 180)
    panel.set_pending("servo", 21)
    panel.finish_command("servo", 21, "failed", "Ошибка при отправке команды. " * 4)
    panel.journal_button.click()
    qapp.processEvents()
    assert panel.width() == width
    left, right = panel.channels
    assert not left.geometry().intersects(right.geometry())
    for widget in (left, right, panel.connection, panel.journal_button, panel.journal):
        assert panel.rect().contains(widget.geometry())
    for widget in (panel.light_switch, panel.servo_angle, panel.servo_send):
        assert widget.parentWidget().rect().contains(widget.geometry())
    assert not panel.grab().isNull()


def test_switch_waits_for_confirmation_without_freezing_servo_or_animation(panel, qtbot):
    panel.set_motion_allowed(True)
    panel.set_available(True)
    panel.set_outputs(True, 43)
    panel.command_requested.connect(panel.set_pending)
    switch = panel.light_switch
    start = panel._elapsed
    switch.click()
    assert switch.text() == "Выключаем…" and switch.isChecked()
    assert not switch.isEnabled() and panel.servo_send.isEnabled()
    panel.servo_angle.setValue(125)
    panel.servo_send.click()
    qtbot.waitUntil(lambda: panel._elapsed > start)
    panel.finish_command("light", False, "succeeded", "")
    assert switch.isEnabled() and not switch.isChecked() and switch.text() == "Выключен"
    assert panel.servo_angle.value() == 125 and not panel.servo_send.isEnabled()
    panel.finish_command("servo", 125, "succeeded", "")
    switch.click()
    panel.finish_command("light", True, "failed", "Ошибка GPIO")
    assert switch.isEnabled() and not switch.isChecked() and switch.text() == "Выключен"
    switch.click()
    panel.finish_command("light", True, "unknown", "Нет ответа")
    assert not switch.isEnabled() and switch.text() == "Нет данных"
    panel.set_outputs(True, 125)
    assert switch.isChecked() and switch.isEnabled() and switch.text() == "Включён"
