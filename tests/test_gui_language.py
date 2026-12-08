"""设置页手动切换控制面板语言：立即生效、保存到配置、保留未保存的草稿。"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QLabel

from lanimals.config import create_config, load_config
from lanimals.gui import i18n


@pytest.fixture(scope="module")
def qt_application() -> QApplication:
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def restore_i18n():
    names = ("_CURRENT_TRANSLATIONS", "_FALLBACK_TRANSLATIONS", "_INITIALIZED")
    saved = {name: getattr(i18n, name) for name in names}
    yield
    for name, value in saved.items():
        setattr(i18n, name, value)


def _window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str = "zh-CN"):
    from lanimals.gui import app as app_module

    create_config(tmp_path, password="password123")
    config_path = tmp_path / "config.toml"
    config_path.write_text(config_path.read_text().replace('gui_language = "auto"', f'gui_language = "{language}"'))
    monkeypatch.setattr(app_module.SystemTray, "start", lambda _tray: None)
    monkeypatch.setattr(app_module.QTimer, "singleShot", lambda *_args: None)
    window = app_module.LANimalsApp(data_dir=tmp_path)
    monkeypatch.setattr(window, "run_controller_action", lambda *_a, **_k: None)
    window.show_settings()
    return window


def _texts(widget) -> set[str]:
    return {label.text() for label in widget.findChildren(QLabel)}


def test_saved_language_is_used_on_startup(
    qt_application: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = _window(tmp_path, monkeypatch, language="en")
    assert "Language" in _texts(window.settings_view)
    assert window.settings_view.language_menu.currentData() == "en"


def test_switching_language_applies_immediately_and_is_saved(
    qt_application: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = _window(tmp_path, monkeypatch, language="zh-CN")
    assert "语言" in _texts(window.settings_view)
    old_view = window.settings_view

    menu = window.settings_view.language_menu
    menu.setCurrentIndex(menu.findData("en"))

    assert window.settings_view is not old_view
    assert "Language" in _texts(window.settings_view)
    assert "Settings" in _texts(window.page_header)
    assert window.settings_view.language_menu.currentData() == "en"
    assert window.update_button is window.settings_view.update_button
    assert window.update_button.text() == "Check for updates"
    assert window.page_host._current_name == "settings"
    assert window.settings_view.isVisible() or not window.isVisible()
    assert load_config(tmp_path).gui_language == "en"
    # 切换语言不需要“保存并重启”。
    assert not window.settings_view.save_restart_button.isEnabled()


def test_switching_language_keeps_unsaved_settings(
    qt_application: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = _window(tmp_path, monkeypatch, language="zh-CN")
    window.settings_view.port_entry.setText("9100")
    window.settings_view.upload_entry.setText("3")
    window.settings_view.https_switch.click()

    menu = window.settings_view.language_menu
    menu.setCurrentIndex(menu.findData("en"))

    view = window.settings_view
    assert view.port_entry.text() == "9100"
    assert view.upload_entry.text() == "3"
    assert view.https_switch.isChecked()
    assert view.save_restart_button.isEnabled()
    # 草稿仍未写入配置。
    assert load_config(tmp_path).port == 8787
