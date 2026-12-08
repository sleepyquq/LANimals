"""设置页与后台控制器的异步接线回归测试。"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from lanimals.gui.i18n import t
from lanimals.gui.qt_theme import current_theme
from lanimals.gui.views import SettingsView


class _FakeController:
    local_only = False
    selected_adapter: str | None = None
    use_domain = True
    https = False
    ip_url = "http://192.168.1.20:8787/"
    port = 8787
    language = "auto"

    def __init__(self) -> None:
        self.max_upload_size = "2GB"
        self.applied_settings: list[tuple[bool, str | None, str]] = []
        self.applied_ports: list[int | None] = []
        self.save_error: Exception | None = None

    def get_max_upload_size(self) -> str:
        return self.max_upload_size

    def apply_settings(
        self,
        *,
        local_only: bool,
        adapter_name: str | None,
        max_upload_size: str,
        use_domain: bool = True,
        https: bool = False,
        port: int | None = None,
    ) -> str:
        if self.save_error is not None:
            raise self.save_error
        self.applied_settings.append((local_only, adapter_name, max_upload_size))
        self.applied_ports.append(port)
        if port is not None:
            self.port = port
        self.use_domain = use_domain
        self.https = https
        self.local_only = local_only
        self.selected_adapter = adapter_name
        self.max_upload_size = max_upload_size
        return max_upload_size

    def get_lan_candidates(self) -> list[tuple[str, str]]:
        return [("Wi-Fi", "192.168.1.20")]

class _QueuedApp:
    def __init__(self) -> None:
        self.controller = _FakeController()
        self.language_changes: list[str] = []
        self.update_checks = 0
        self._pending: tuple[Callable[[], Any], Callable[[Any], None] | None, Callable[[Exception], None] | None] | None = None

    def run_controller_action(
        self,
        action: Callable[[], Any],
        *,
        on_success: Callable[[Any], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        self._pending = (action, on_success, on_error)

    def change_language(self, language: str) -> None:
        self.language_changes.append(language)

    def check_for_updates(self) -> None:
        self.update_checks += 1

    def finish_action(self) -> None:
        assert self._pending is not None
        action, on_success, on_error = self._pending
        self._pending = None
        try:
            result = action()
        except Exception as error:
            assert on_error is not None
            on_error(error)
        else:
            if on_success is not None:
                on_success(result)


@pytest.fixture(scope="module")
def qt_application() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_save_and_restart_applies_all_staged_settings_in_one_controller_action(qt_application: QApplication) -> None:
    app = _QueuedApp()
    view = SettingsView(app, current_theme())
    view.refresh_settings()

    # 没有改动时“保存并重启”不可点，避免无意义的重启。
    assert not view.save_restart_button.isEnabled()

    view.upload_entry.setText("1.5")
    view.adapter_menu.setCurrentIndex(1)
    assert view.save_restart_button.isEnabled()
    view._on_save_settings()

    assert app.controller.applied_settings == []
    assert app._pending is not None
    assert not view.upload_entry.isEnabled()
    assert not view.adapter_menu.isEnabled()
    assert not view.save_restart_button.isEnabled()

    app.finish_action()

    # 局域网访问已移到主页，保存设置时沿用控制器当前的访问模式。
    assert app.controller.applied_settings == [(False, "Wi-Fi", "1.5GB")]
    assert view.upload_entry.isEnabled()
    assert view.upload_error_label.text() == ""
    assert not view.save_restart_button.isEnabled()


def test_settings_page_no_longer_owns_the_lan_switch(qt_application: QApplication) -> None:
    app = _QueuedApp()
    app.controller.local_only = True
    view = SettingsView(app, current_theme())
    view.refresh_settings()

    assert not hasattr(view, "lan_switch")
    # 仅本机模式下网卡选择没有意义。
    assert not view.adapter_menu.isEnabled()


def test_invalid_upload_size_is_reported_without_saving(qt_application: QApplication) -> None:
    app = _QueuedApp()
    view = SettingsView(app, current_theme())
    view.refresh_settings()

    view.upload_entry.setText("abc")
    view._on_save_settings()

    assert app._pending is None
    assert view.upload_error_label.text() == t("gui.maxUploadSizeInvalid")


@pytest.mark.parametrize("button_name", ["save_restart_button", "clear_button"])
def test_bottom_buttons_are_compact_and_centered(qt_application: QApplication, button_name: str) -> None:
    """底部按钮按文字宽度收紧并居中；清除按钮的悬停底色也不能横跨整行。"""
    app = _QueuedApp()
    view = SettingsView(app, current_theme())
    view.resize(340, 394)
    view.show()
    try:
        qt_application.processEvents()

        button = getattr(view, button_name)
        # 清除按钮在滚动区域里，换算成设置页坐标再比较。
        center = button.mapTo(view, button.rect().center()).x()
        # 与字体无关：按钮宽度等于文字所需宽度（没有被拉伸到整行），且水平居中。
        # CI 的 Windows 镜像缺少字体，按页面宽度比例断言会因字宽不同而误报。
        # 字体缺失的 CI 上文字可能比窗口还宽，此时按钮收窄到可用宽度而不是溢出窗口。
        margins = button.parentWidget().layout().contentsMargins()
        available = button.parentWidget().width() - margins.left() - margins.right()
        assert button.width() == min(button.sizeHint().width(), available)
        assert abs(center - view.width() / 2) <= 2
    finally:
        view.hide()


def test_fixed_domain_toggle_is_staged_and_shows_backup_ip(qt_application: QApplication) -> None:
    app = _QueuedApp()
    view = SettingsView(app, current_theme())
    view.refresh_settings()

    assert view.domain_switch.isChecked()
    # 启用固定域名时，IP 作为备用地址显示在该设置下。
    assert not view.backup_ip_label.isHidden()
    assert view.backup_ip_label.text().endswith("192.168.1.20:8787")

    view.domain_switch.click()
    assert view.save_restart_button.isEnabled()
    view._on_save_settings()
    app.finish_action()

    assert app.controller.applied_settings == [(False, None, "2GB")]
    assert app.controller.use_domain is False
    assert not view.domain_switch.isChecked()
    assert view.backup_ip_label.isHidden()


def test_https_toggle_is_staged_and_saved_with_other_settings(qt_application: QApplication) -> None:
    app = _QueuedApp()
    view = SettingsView(app, current_theme())
    view.refresh_settings()

    assert not view.https_switch.isChecked()
    assert view.https_switch.accessibleName() == t("gui.https")
    assert not view.save_restart_button.isEnabled()

    view.https_switch.click()
    assert view.save_restart_button.isEnabled()
    assert app.controller.https is False
    view._on_save_settings()
    assert not view.https_switch.isEnabled()
    app.finish_action()

    assert app.controller.https is True
    assert view.https_switch.isChecked()
    assert view.https_switch.isEnabled()


def test_backup_ip_hides_the_scheme_for_https(qt_application: QApplication) -> None:
    app = _QueuedApp()
    app.controller.https = True
    app.controller.ip_url = "https://192.168.1.20:8787/"
    view = SettingsView(app, current_theme())
    view.refresh_settings()

    assert view.backup_ip_label.text().endswith("192.168.1.20:8787")
    assert "https" not in view.backup_ip_label.text()


def test_port_is_staged_validated_and_saved_with_other_settings(qt_application: QApplication) -> None:
    app = _QueuedApp()
    view = SettingsView(app, current_theme())
    view.refresh_settings()

    assert view.port_entry.text() == "8787"
    assert not view.save_restart_button.isEnabled()

    view.port_entry.setText("9000")
    assert view.save_restart_button.isEnabled()
    view._on_save_settings()
    assert not view.port_entry.isEnabled()
    app.finish_action()

    assert app.controller.applied_ports == [9000]
    assert view.port_entry.text() == "9000"
    assert view.port_entry.isEnabled()
    assert not view.save_restart_button.isEnabled()


@pytest.mark.parametrize("value", ["", "80", "1023", "65536", "0"])
def test_invalid_port_is_reported_without_saving(qt_application: QApplication, value: str) -> None:
    app = _QueuedApp()
    view = SettingsView(app, current_theme())
    view.refresh_settings()

    # 校验器会拦截部分输入；这里直接写入以覆盖保存时的范围检查。
    view.port_entry.setValidator(None)
    view.port_entry.setText(value)
    view._on_save_settings()

    assert app._pending is None
    assert view.upload_error_label.text() == t("gui.portInvalid")


def test_port_in_use_is_reported_and_form_stays_editable(qt_application: QApplication) -> None:
    from lanimals.gui.controller import PortUnavailableError

    app = _QueuedApp()
    app.controller.save_error = PortUnavailableError(9000)
    view = SettingsView(app, current_theme())
    view.refresh_settings()

    view.port_entry.setText("9000")
    view._on_save_settings()
    app.finish_action()

    assert view.upload_error_label.text() == t("gui.portInUse", port=9000)
    assert view.port_entry.isEnabled()
    assert view.save_restart_button.isEnabled()
    assert view.port_entry.text() == "9000"


def test_language_menu_lists_system_chinese_and_english(qt_application: QApplication) -> None:
    app = _QueuedApp()
    app.controller.language = "en"
    view = SettingsView(app, current_theme())
    view.refresh_settings()

    codes = [view.language_menu.itemData(index) for index in range(view.language_menu.count())]
    assert codes == ["auto", "zh-CN", "en"]
    assert view.language_menu.currentData() == "en"
    # 刷新表单不应被当作用户选择。
    assert app.language_changes == []

    view.language_menu.setCurrentIndex(view.language_menu.findData("zh-CN"))
    assert app.language_changes == ["zh-CN"]
    # 语言立即生效，不需要“保存并重启”。
    assert not view.save_restart_button.isEnabled()


def test_update_button_lives_in_the_about_section(qt_application: QApplication) -> None:
    from lanimals import __version__

    app = _QueuedApp()
    view = SettingsView(app, current_theme())
    assert view.version_label.text() == f"v{__version__}"
    assert view.scroll_area.widget().isAncestorOf(view.update_button)

    view.update_button.click()
    assert app.update_checks == 1


def test_settings_page_scrolls_when_content_is_taller_than_the_window(qt_application: QApplication) -> None:
    app = _QueuedApp()
    view = SettingsView(app, current_theme())
    view.resize(340, 394)
    view.show()
    try:
        view.refresh_settings()
        qt_application.processEvents()
        bar = view.scroll_area.verticalScrollBar()
        assert bar.maximum() > 0
        # 保存按钮固定在滚动区域外，滚到哪里都看得见。
        assert not view.scroll_area.widget().isAncestorOf(view.save_restart_button)
        assert view.scroll_area.horizontalScrollBar().maximum() == 0
    finally:
        view.hide()


def test_mouse_wheel_scrolls_the_page_instead_of_changing_a_dropdown(qt_application: QApplication) -> None:
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    app = _QueuedApp()
    view = SettingsView(app, current_theme())
    view.refresh_settings()
    before = view.language_menu.currentIndex()
    event = QWheelEvent(
        QPointF(5, 5),
        QPointF(5, 5),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    view.language_menu.wheelEvent(event)

    assert view.language_menu.currentIndex() == before
    assert not event.isAccepted()
    assert app.language_changes == []


def test_long_adapter_names_do_not_widen_the_settings_page(qt_application: QApplication) -> None:
    app = _QueuedApp()
    app.controller.get_lan_candidates = lambda: [
        ("vEthernet (Default Switch) with an unusually long adapter name", "192.168.137.1")
    ]
    view = SettingsView(app, current_theme())
    view.resize(340, 394)
    view.refresh_settings()
    view.show()
    try:
        qt_application.processEvents()
        content = view.scroll_area.widget()
        assert content.width() <= view.scroll_area.viewport().width()
        assert view.adapter_menu.minimumSizeHint().width() < 200
    finally:
        view.hide()
