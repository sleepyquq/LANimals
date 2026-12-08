"""LANimals Qt 主页与固定设置页。"""

from __future__ import annotations

import logging
import webbrowser
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QFont, QIcon, QImage, QIntValidator, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QApplication,
    QComboBox,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from lanimals import __version__
from lanimals.config import MAX_PORT, parse_size, validate_port
from lanimals.gui.i18n import button_text, t
from lanimals.gui.qt_theme import QtTheme, mono_font, ui_font
from lanimals.gui.theme import create_gear_image, load_app_icon_image
from lanimals.gui.widgets import AnimatedToggle, ClickableLabel, WarmComboBox
from lanimals.network import qr_pil_image

if TYPE_CHECKING:
    from lanimals.gui.app import LANimalsApp


logger = logging.getLogger("lanimals.views")


def _pixmap_from_pil(image) -> QPixmap:
    """复制像素数据，避免 Qt 图像继续引用会被回收的 Pillow 缓冲区。"""
    rgba = image.convert("RGBA")
    qimage = QImage(
        rgba.tobytes("raw", "RGBA"),
        rgba.width,
        rgba.height,
        rgba.width * 4,
        QImage.Format.Format_RGBA8888,
    ).copy()
    return QPixmap.fromImage(qimage)


def _card_style(theme: QtTheme) -> str:
    # 限定到卡片自身，不能把背景/边框样式继承给内部文字和输入控件。
    return f"""
        QFrame#settings-card {{
            background: {theme.card};
            border: 1px solid {theme.card_border};
            border-radius: 10px;
        }}
    """


def _scroll_style(theme: QtTheme) -> str:
    # 只给滚动区域自身和内容容器去底色，不能把透明背景继承给卡片和输入控件。
    return f"""
        QScrollArea#settings-scroll, QWidget#settings-content {{
            background: transparent;
            border: none;
        }}
        QScrollArea#settings-scroll QScrollBar:vertical {{
            background: transparent;
            width: 6px;
            margin: 2px 0 2px 0;
        }}
        QScrollArea#settings-scroll QScrollBar::handle:vertical {{
            background: {theme.card_border};
            border-radius: 3px;
            min-height: 28px;
        }}
        QScrollArea#settings-scroll QScrollBar::handle:vertical:hover {{
            background: {theme.secondary_hover};
        }}
        QScrollArea#settings-scroll QScrollBar::add-line:vertical,
        QScrollArea#settings-scroll QScrollBar::sub-line:vertical {{
            height: 0;
        }}
        QScrollArea#settings-scroll QScrollBar::add-page:vertical,
        QScrollArea#settings-scroll QScrollBar::sub-page:vertical {{
            background: transparent;
        }}
    """


def _combo_style(theme: QtTheme) -> str:
    return f"""
        QComboBox {{
            background: {theme.entry_background};
            border: 1px solid {theme.entry_border};
            border-radius: 7px;
            color: {theme.text_main};
            padding: 0 26px 0 10px;
        }}
        QComboBox:hover {{ border-color: {theme.secondary_hover}; }}
        QComboBox:disabled {{ color: {theme.text_subtle}; }}
        QComboBox::drop-down {{ border: none; width: 24px; }}
        QComboBox QAbstractItemView {{
            background: {theme.card};
            border: 1px solid {theme.card_border};
            color: {theme.text_main};
            selection-background-color: {theme.secondary_hover};
            outline: none;
        }}
    """


def _entry_style(theme: QtTheme) -> str:
    return f"""
        QLineEdit {{
            background: {theme.entry_background};
            border: 1px solid {theme.entry_border};
            border-radius: 7px;
            color: {theme.text_main};
            padding: 0 8px;
        }}
        QLineEdit:focus {{ border-color: {theme.accent}; }}
        QLineEdit:disabled {{ color: {theme.text_subtle}; }}
    """


def _secondary_button_style(theme: QtTheme) -> str:
    return f"""
        QPushButton {{
            background: {theme.secondary_button};
            border: none;
            border-radius: 7px;
            color: {theme.secondary_text};
            min-height: 28px;
            padding: 0 14px;
            font-size: 12px;
            font-weight: 600;
        }}
        QPushButton:hover {{ background: {theme.secondary_hover}; }}
    """


def _settings_field_label(text: str, parent: QWidget, theme: QtTheme) -> QLabel:
    """创建设置项标题，避免字段标签和页面标题争夺视觉层级。"""
    label = QLabel(text, parent)
    label.setFont(ui_font(10, QFont.Weight.Medium))
    label.setStyleSheet(f"color: {theme.text_main};")
    return label


def _button_style(theme: QtTheme, background: str, hover: str, text: str) -> str:
    return f"""
        QPushButton {{
            background: {background};
            border: none;
            border-radius: 8px;
            color: {text};
            min-height: 34px;
            font-size: 12px;
            font-weight: 600;
        }}
        QPushButton:hover {{ background: {hover}; }}
        QPushButton:pressed {{ background: {hover}; }}
    """


class MainView(QWidget):
    """扫码主页：保留地址、二维码和设置入口，窗口本身不参与任何显隐动画。"""

    def __init__(self, app: LANimalsApp, theme: QtTheme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.app = app
        self.theme = theme
        self._current_url = ""
        self._lan_pending = False
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 6, 20, 20)
        layout.setSpacing(0)

        header = QHBoxLayout()
        header.setSpacing(8)
        cat_icon = QLabel(self)
        cat_icon.setPixmap(_pixmap_from_pil(load_app_icon_image(28)))
        cat_icon.setFixedSize(28, 28)
        header.addWidget(cat_icon)

        brand = QLabel("LANimals", self)
        brand.setFont(ui_font(15, QFont.Weight.DemiBold))
        brand.setStyleSheet(f"color: {self.theme.text_main};")
        header.addWidget(brand)

        # 局域网访问开关：开 = 局域网内设备可加入，关 = 仅本机；切换后立即重启服务生效。
        self.lan_switch = AnimatedToggle(self.theme, self)
        self.lan_switch.setToolTip(t("gui.lanAccess"))
        self.lan_switch.setAccessibleName(t("gui.lanAccess"))
        self.lan_switch.toggled.connect(self._on_lan_access_toggle)
        header.addWidget(self.lan_switch, alignment=Qt.AlignmentFlag.AlignVCenter)
        header.addStretch(1)
        layout.addLayout(header)

        layout.addStretch(1)
        self.qr_box = QFrame(self)
        self.qr_box.setFixedSize(184, 184)
        self._set_qr_box_background("#ffffff")
        qr_layout = QVBoxLayout(self.qr_box)
        qr_layout.setContentsMargins(8, 8, 8, 8)
        self.qr_label = QLabel(self.qr_box)
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setStyleSheet("background: transparent;")
        qr_layout.addWidget(self.qr_label)
        layout.addWidget(self.qr_box, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)

        link_row = QHBoxLayout()
        link_row.setSpacing(6)
        self.link_label = ClickableLabel(self)
        self.link_label.setFont(mono_font(10))
        self.link_label.setStyleSheet(f"color: {self.theme.link};")
        self.link_label.setText("http://127.0.0.1:8787/")
        self.link_label.clicked.connect(self._on_link_click)
        self.link_label.installEventFilter(self)
        link_row.addWidget(self.link_label)

        gear = QToolButton(self)
        gear.setIcon(QIcon(_pixmap_from_pil(create_gear_image(16, color=self.theme.text_muted))))
        gear.setIconSize(gear.iconSize())
        gear.setToolTip(t("gui.settingsTitle"))
        gear.setCursor(Qt.CursorShape.PointingHandCursor)
        gear.setFixedSize(24, 24)
        gear.setStyleSheet(
            f"""
            QToolButton {{ border: none; background: transparent; border-radius: 6px; }}
            QToolButton:hover {{ background: {self.theme.top_control_hover}; }}
            """
        )
        gear.clicked.connect(self.app.show_settings)
        link_row.addWidget(gear)
        link_row_widget = QWidget(self)
        link_row_widget.setLayout(link_row)
        layout.addWidget(link_row_widget, alignment=Qt.AlignmentFlag.AlignHCenter)

        self.toast = QLabel("", self)
        self.toast.setMinimumHeight(16)
        self.toast.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.toast.setStyleSheet(f"color: {self.theme.text_subtle}; font-size: 10px;")
        layout.addWidget(self.toast)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API 命名
        if watched is self.link_label:
            if event.type() == QEvent.Type.Enter:
                self.link_label.setStyleSheet(f"color: {self.theme.link_hover};")
            elif event.type() == QEvent.Type.Leave:
                self.link_label.setStyleSheet(f"color: {self.theme.link};")
        return super().eventFilter(watched, event)

    def update_data(
        self, join_url: str, is_running: bool, local_only: bool = False, *, starting: bool = False
    ) -> None:
        self._current_url = join_url
        if not self._lan_pending:
            self.lan_switch.set_state(not local_only, animated=False, emit=False)
        self.link_label.setText(join_url or "http://127.0.0.1:8787/")
        if join_url and (is_running or starting):
            # 服务仍在后台启动时地址已确定，先显示二维码，不必等 Uvicorn 就绪。
            self._render_qr_code(join_url)
        elif self._lan_pending:
            # 拨杆触发的重启会先停后启，保留原二维码，避免瞬间闪现“已停止”。
            return
        else:
            self.qr_label.clear()
            self._set_qr_box_background(self.theme.secondary_button)
            self.qr_label.setText(t("gui.statusStopped"))
            self.qr_label.setStyleSheet(f"background: transparent; color: {self.theme.text_muted}; font-size: 12px;")

    def _on_lan_access_toggle(self, is_lan_on: bool) -> None:
        self._lan_pending = True
        self.lan_switch.setEnabled(False)
        self.app.run_controller_action(
            lambda: self.app.controller.set_local_only(not is_lan_on),
            on_success=lambda _result: self._finish_lan_access_toggle(),
            on_error=lambda error: self._fail_lan_access_toggle(is_lan_on, error),
        )

    def _finish_lan_access_toggle(self) -> None:
        self._lan_pending = False
        self.lan_switch.setEnabled(True)
        self.lan_switch.set_state(not self.app.controller.local_only, animated=False, emit=False)

    def _fail_lan_access_toggle(self, attempted: bool, error: Exception) -> None:
        logger.warning("切换局域网访问失败: %s", error)
        self._lan_pending = False
        self.lan_switch.setEnabled(True)
        self.lan_switch.set_state(not attempted, animated=True, emit=False)
        self.toast.setText(t("gui.lanAccessFailed"))
        self.app.schedule_toast_clear(self.toast)

    def _set_qr_box_background(self, color: str) -> None:
        self.qr_box.setStyleSheet(f"background: {color}; border: none; border-radius: 12px;")

    def _render_qr_code(self, url: str) -> None:
        # 二维码必须在白底上才能被手机稳定识别。
        self._set_qr_box_background("#ffffff")
        self.qr_label.setText("")
        self.qr_label.setStyleSheet("background: transparent;")
        try:
            image = qr_pil_image(url, scale=4, border=1)
            self.qr_label.setPixmap(_pixmap_from_pil(image).scaled(
                168,
                168,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))
        except Exception as error:
            logger.warning("生成二维码失败: %s", error)
            self.qr_label.setText(t("errors.invalidResponse"))
            self.qr_label.setStyleSheet(f"color: {self.theme.text_muted}; font-size: 11px;")

    def _on_link_click(self) -> None:
        if not self._current_url:
            return
        try:
            webbrowser.open(self._current_url)
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(self._current_url)
            self.toast.setText(t("gui.copied"))
            self.app.schedule_toast_clear(self.toast)
        except Exception as error:
            logger.debug("打开或复制访问地址失败: %s", error)


class SettingsView(QWidget):
    """设置页：各分组放在可上下滚动的区域里，“保存并重启”固定在底部始终可见。"""

    def __init__(self, app: LANimalsApp, theme: QtTheme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.app = app
        self.theme = theme
        self._adapter_map: dict[str, str | None] = {}
        self._refreshing = False
        self._has_unsaved_changes = False
        self._save_pending = False
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 内容超出窗口高度时可上下滚动；横向永不滚动。
        self.scroll_area = QScrollArea(self)
        self.scroll_area.setObjectName("settings-scroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll_area.setStyleSheet(_scroll_style(self.theme))
        self.scroll_area.viewport().setAutoFillBackground(False)
        content = QWidget(self.scroll_area)
        content.setObjectName("settings-content")
        # 宽度始终跟随窗口：字体偏宽或网卡名很长时压缩控件，而不是让内容溢出被裁掉。
        content.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.scroll_area.setWidget(content)
        outer.addWidget(self.scroll_area, 1)

        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 6, 10, 10)
        layout.setSpacing(0)

        # 网络：局域网访问开关已在主页，这里保留网卡、端口、固定域名与 HTTPS。
        layout.addWidget(self._section_caption(t("gui.sectionNetwork"), content))
        net_card, net_rows = self._card(content)
        self.adapter_menu = WarmComboBox(self.theme, net_card)
        self.adapter_menu.setFixedHeight(30)
        self.adapter_menu.setMinimumWidth(120)
        # 网卡名可能很长：不按最长选项撑宽，超出部分省略显示。
        self.adapter_menu.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.adapter_menu.setMinimumContentsLength(8)
        self.adapter_menu.setCursor(Qt.CursorShape.PointingHandCursor)
        self.adapter_menu.setStyleSheet(_combo_style(self.theme))
        self.adapter_menu.currentTextChanged.connect(self._on_adapter_selected)
        self._add_row(net_rows, net_card, t("gui.networkAdapter"), self.adapter_menu, stretch_control=True)

        # 端口：换端口后访问地址和二维码随之变化，保存时会先检查端口是否空闲。
        self.port_entry = QLineEdit(net_card)
        self.port_entry.setPlaceholderText("8787")
        self.port_entry.setFixedSize(72, 30)
        self.port_entry.setMaxLength(5)
        self.port_entry.setValidator(QIntValidator(0, MAX_PORT, self.port_entry))
        self.port_entry.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.port_entry.setStyleSheet(_entry_style(self.theme))
        self.port_entry.textChanged.connect(self._on_setting_edited)
        self._add_row(net_rows, net_card, t("gui.port"), self.port_entry)

        # 固定域名：开启时主页展示 lanimals.local，IP 作为备用地址显示在本行标题下。
        self.domain_switch = AnimatedToggle(self.theme, net_card)
        self.domain_switch.setAccessibleName(t("gui.fixedDomain"))
        self.domain_switch.toggled.connect(self._on_domain_toggled)
        self.backup_ip_label = ClickableLabel(net_card)
        self.backup_ip_label.setStyleSheet(f"color: {self.theme.text_muted}; font-size: 10px;")
        self.backup_ip_label.clicked.connect(self._on_backup_ip_click)
        self._add_row(
            net_rows,
            net_card,
            t("gui.fixedDomain"),
            self.domain_switch,
            subtitle=self.backup_ip_label,
        )
        # HTTPS：加密局域网流量；首次访问浏览器会提示自签名证书。
        self.https_switch = AnimatedToggle(self.theme, net_card)
        self.https_switch.setAccessibleName(t("gui.https"))
        self.https_switch.toggled.connect(self._on_https_toggled)
        https_hint = QLabel(t("gui.httpsHint"), net_card)
        https_hint.setStyleSheet(f"color: {self.theme.text_muted}; font-size: 10px;")
        self._add_row(net_rows, net_card, t("gui.https"), self.https_switch, subtitle=https_hint)
        layout.addWidget(net_card)
        layout.addSpacing(14)

        # 群聊：上传上限与密码。
        layout.addWidget(self._section_caption(t("gui.sectionChat"), content))
        chat_card, chat_rows = self._card(content)
        upload_control = QWidget(chat_card)
        upload_layout = QHBoxLayout(upload_control)
        upload_layout.setContentsMargins(0, 0, 0, 0)
        upload_layout.setSpacing(6)
        self.upload_entry = QLineEdit(upload_control)
        self.upload_entry.setPlaceholderText("2")
        self.upload_entry.setFixedSize(58, 30)
        self.upload_entry.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.upload_entry.setStyleSheet(_entry_style(self.theme))
        self.upload_entry.textChanged.connect(self._on_setting_edited)
        unit = QLabel("GB", upload_control)
        unit.setStyleSheet(f"color: {self.theme.text_muted}; font-size: 11px;")
        upload_layout.addWidget(self.upload_entry)
        upload_layout.addWidget(unit)
        self._add_row(chat_rows, chat_card, t("gui.maxUploadSize"), upload_control)

        self.password_button = QPushButton(button_text("gui.modify"), chat_card)
        self.password_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.password_button.setStyleSheet(_secondary_button_style(self.theme))
        self.password_button.clicked.connect(self._on_change_password)
        self._add_row(chat_rows, chat_card, t("gui.roomPassword"), self.password_button)
        layout.addWidget(chat_card)
        layout.addSpacing(14)

        # 通用：控制面板界面语言，选择后立即生效，不重启服务。
        layout.addWidget(self._section_caption(t("gui.sectionGeneral"), content))
        general_card, general_rows = self._card(content)
        self.language_menu = WarmComboBox(self.theme, general_card)
        self.language_menu.setFixedHeight(30)
        self.language_menu.setMinimumWidth(120)
        self.language_menu.setCursor(Qt.CursorShape.PointingHandCursor)
        self.language_menu.setStyleSheet(_combo_style(self.theme))
        # 语言名称用各自的母语书写，选错语言时也能认出来。
        for code, label in (("auto", t("gui.languageSystem")), ("zh-CN", "简体中文"), ("en", "English")):
            self.language_menu.addItem(label, code)
        self.language_menu.currentIndexChanged.connect(self._on_language_selected)
        self._add_row(general_rows, general_card, t("gui.language"), self.language_menu)
        layout.addWidget(general_card)
        layout.addSpacing(14)

        # 关于：版本号与“检查更新”。只有点击按钮时才会访问 GitHub。
        layout.addWidget(self._section_caption(t("gui.sectionAbout"), content))
        about_card, about_rows = self._card(content)
        self.version_label = QLabel(f"v{__version__}", about_card)
        self.version_label.setStyleSheet(f"color: {self.theme.text_muted}; font-size: 10px;")
        self.update_button = QPushButton(about_card)
        self.update_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_button.setStyleSheet(
            _secondary_button_style(self.theme)
            + f"QPushButton:disabled {{ color: {self.theme.text_subtle}; }}"
        )
        self.update_button.clicked.connect(lambda: self.app.check_for_updates())
        self._add_row(about_rows, about_card, t("gui.version"), self.update_button, subtitle=self.version_label)
        layout.addWidget(about_card)
        layout.addSpacing(10)

        # 危险操作弱化为文字按钮放在最下方，不再用大面积红色抢占页面。
        self.clear_button = QPushButton(button_text("gui.clearData"), content)
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.setStyleSheet(
            f"""
            QPushButton {{
                background: transparent;
                border: none;
                border-radius: 8px;
                color: {self.theme.danger};
                min-height: 30px;
                padding: 0 14px;
                font-size: 12px;
            }}
            QPushButton:hover {{ background: {self.theme.secondary_button}; }}
            """
        )
        self.clear_button.clicked.connect(self._on_clear_data)
        # 按文字宽度居中，悬停底色只覆盖文字区域。
        layout.addWidget(self.clear_button, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)

        # 底部固定区：错误提示与“保存并重启”，滚到哪里都能看见。
        footer = QWidget(self)
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(16, 0, 16, 12)
        footer_layout.setSpacing(0)
        self.upload_error_label = QLabel("", footer)
        self.upload_error_label.setMinimumHeight(18)
        self.upload_error_label.setWordWrap(True)
        self.upload_error_label.setContentsMargins(4, 2, 4, 2)
        self.upload_error_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.upload_error_label.setStyleSheet(f"color: {self.theme.danger}; font-size: 10px;")
        footer_layout.addWidget(self.upload_error_label)

        self.save_restart_button = QPushButton(button_text("gui.saveAndRestart"), footer)
        self.save_restart_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_restart_button.setStyleSheet(
            _button_style(self.theme, self.theme.accent, self.theme.accent_hover, "#ffffff")
            + f"""
            QPushButton {{ padding: 0 28px; }}
            QPushButton:disabled {{
                background: {self.theme.secondary_button};
                color: {self.theme.text_subtle};
            }}
            """
        )
        self.save_restart_button.clicked.connect(self._on_save_settings)
        # 按文字宽度收紧并居中。
        footer_layout.addWidget(self.save_restart_button, alignment=Qt.AlignmentFlag.AlignHCenter)
        outer.addWidget(footer)

    def _section_caption(self, text: str, parent: QWidget) -> QLabel:
        caption = QLabel(text, parent)
        caption.setFont(ui_font(9, QFont.Weight.DemiBold))
        caption.setContentsMargins(6, 0, 0, 6)
        caption.setStyleSheet(f"color: {self.theme.text_muted};")
        return caption

    def _card(self, parent: QWidget) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame(parent)
        card.setObjectName("settings-card")
        card.setStyleSheet(_card_style(self.theme))
        rows = QVBoxLayout(card)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        return card, rows

    def _add_row(
        self,
        rows: QVBoxLayout,
        card: QFrame,
        label_text: str,
        control: QWidget,
        *,
        stretch_control: bool = False,
        subtitle: QWidget | None = None,
    ) -> None:
        """设置项统一为“左侧名称、右侧控件”的单行，行间以细分隔线区分。"""
        if rows.count():
            divider = QFrame(card)
            divider.setFixedHeight(1)
            divider.setStyleSheet(f"background: {self.theme.card_border}; margin-left: 14px;")
            rows.addWidget(divider)
        row = QWidget(card)
        row.setFixedHeight(48)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(14, 0, 10, 0)
        row_layout.setSpacing(12)
        if subtitle is None:
            row_layout.addWidget(_settings_field_label(label_text, row, self.theme))
        else:
            text_column = QVBoxLayout()
            text_column.setContentsMargins(0, 0, 0, 0)
            text_column.setSpacing(1)
            text_column.addStretch(1)
            text_column.addWidget(_settings_field_label(label_text, row, self.theme))
            text_column.addWidget(subtitle)
            text_column.addStretch(1)
            row_layout.addLayout(text_column)
        if stretch_control:
            row_layout.addWidget(control, 1)
        else:
            row_layout.addStretch(1)
            row_layout.addWidget(control)
        rows.addWidget(row)

    def refresh_settings(self, *, force: bool = False) -> None:
        """用已保存的控制器状态刷新表单，不覆盖用户尚未保存的草稿。"""
        if self._has_unsaved_changes and not force:
            return
        self._refreshing = True
        try:
            try:
                size = self.app.controller.get_max_upload_size()
                gb_value = parse_size(size) / (1024 * 1024 * 1024)
                self.upload_entry.setText(f"{gb_value:g}")
                self.upload_error_label.clear()
            except Exception as error:
                logger.debug("读取上传上限失败: %s", error)
            self.port_entry.setText(str(self.app.controller.port))

            auto_text = t("gui.autoDetect")
            self._adapter_map = {auto_text: None}
            choices = [auto_text]
            for adapter, ip_address in self.app.controller.get_lan_candidates():
                label = f"{adapter} ({ip_address})"
                self._adapter_map[label] = adapter
                choices.append(label)

            self.adapter_menu.blockSignals(True)
            self.adapter_menu.clear()
            self.adapter_menu.addItems(choices)
            selected = next(
                (label for label, adapter in self._adapter_map.items() if adapter == self.app.controller.selected_adapter),
                auto_text,
            )
            self.adapter_menu.setCurrentText(selected)
            self.adapter_menu.blockSignals(False)
            self._select_language(self.app.controller.language)
            self.domain_switch.set_state(self.app.controller.use_domain, animated=False, emit=False)
            self.https_switch.set_state(self.app.controller.https, animated=False, emit=False)
            self._update_backup_ip_label()
            self._has_unsaved_changes = False
            self._set_settings_controls_enabled(not self._save_pending)
        finally:
            self._refreshing = False

    def _select_language(self, code: str) -> None:
        index = self.language_menu.findData(code)
        self.language_menu.blockSignals(True)
        self.language_menu.setCurrentIndex(max(0, index))
        self.language_menu.blockSignals(False)

    def export_draft(self) -> dict[str, object] | None:
        """切换语言会重建页面；先导出尚未保存的改动，重建后原样还原。"""
        if not self._has_unsaved_changes:
            return None
        return {
            "adapter": self._adapter_map.get(self.adapter_menu.currentText()),
            "port": self.port_entry.text(),
            "upload": self.upload_entry.text(),
            "use_domain": self.domain_switch.isChecked(),
            "https": self.https_switch.isChecked(),
        }

    def import_draft(self, draft: dict[str, object]) -> None:
        self._refreshing = True
        try:
            label = next(
                (label for label, adapter in self._adapter_map.items() if adapter == draft["adapter"]),
                None,
            )
            if label is not None:
                self.adapter_menu.setCurrentText(label)
            self.port_entry.setText(str(draft["port"]))
            self.upload_entry.setText(str(draft["upload"]))
            self.domain_switch.set_state(bool(draft["use_domain"]), animated=False, emit=False)
            self.https_switch.set_state(bool(draft["https"]), animated=False, emit=False)
        finally:
            self._refreshing = False
        self._mark_settings_dirty()

    def _on_language_selected(self, index: int) -> None:
        if self._refreshing or self._save_pending:
            return
        code = self.language_menu.itemData(index)
        if code and code != self.app.controller.language:
            self.app.change_language(code)

    def _on_adapter_selected(self, choice: str) -> None:
        if self._refreshing or self._save_pending:
            return
        self._mark_settings_dirty()

    def _on_domain_toggled(self, _checked: bool) -> None:
        if self._refreshing or self._save_pending:
            return
        self._mark_settings_dirty()

    def _on_https_toggled(self, _checked: bool) -> None:
        if self._refreshing or self._save_pending:
            return
        self._mark_settings_dirty()

    def _update_backup_ip_label(self) -> None:
        """只在启用固定域名时显示备用 IP；关闭时主页本身就展示 IP。"""
        address = self.app.controller.ip_url.split("://", 1)[-1].rstrip("/")
        self.backup_ip_label.setText(t("gui.backupIp", address=address))
        self.backup_ip_label.setHidden(not self.app.controller.use_domain)

    def _on_backup_ip_click(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.app.controller.ip_url)
        self.backup_ip_label.setText(t("gui.copied"))
        QTimer.singleShot(1500, self._update_backup_ip_label)

    def _on_setting_edited(self, _value: str) -> None:
        if self._refreshing or self._save_pending:
            return
        self.upload_error_label.clear()
        self._mark_settings_dirty()

    def _mark_settings_dirty(self) -> None:
        self._has_unsaved_changes = True
        self.save_restart_button.setEnabled(not self._save_pending)

    def _set_settings_controls_enabled(self, enabled: bool) -> None:
        """保存/重启期间冻结所有会影响同一份主机配置的字段；没有改动时不可保存。"""
        self.adapter_menu.setEnabled(enabled and not self.app.controller.local_only)
        self.port_entry.setEnabled(enabled)
        self.domain_switch.setEnabled(enabled)
        self.https_switch.setEnabled(enabled)
        self.upload_entry.setEnabled(enabled)
        self.language_menu.setEnabled(enabled)
        self.save_restart_button.setEnabled(enabled and self._has_unsaved_changes)

    def _on_save_settings(self) -> None:
        if self._refreshing or self._save_pending:
            return
        value = self.upload_entry.text().strip()
        try:
            number = float(value)
        except ValueError:
            self.upload_error_label.setText(t("gui.maxUploadSizeInvalid"))
            return
        if not 0.1 <= number <= 512:
            self.upload_error_label.setText(t("gui.maxUploadSizeInvalid"))
            return
        try:
            port = validate_port(int(self.port_entry.text().strip()))
        except ValueError:
            self.upload_error_label.setText(t("gui.portInvalid"))
            return

        self._save_pending = True
        self._set_settings_controls_enabled(False)
        self.save_restart_button.setText(button_text("gui.savingAndRestarting"))
        adapter_name = self._adapter_map.get(self.adapter_menu.currentText())
        use_domain = self.domain_switch.isChecked()
        https = self.https_switch.isChecked()
        self.app.run_controller_action(
            lambda: self.app.controller.apply_settings(
                local_only=self.app.controller.local_only,
                adapter_name=adapter_name,
                max_upload_size=f"{number:g}GB",
                use_domain=use_domain,
                https=https,
                port=port,
            ),
            on_success=self._finish_settings_save,
            on_error=self._handle_settings_save_error,
        )

    def _finish_settings_save(self, _saved_size: str) -> None:
        self._save_pending = False
        self.save_restart_button.setText(button_text("gui.saveAndRestart"))
        self.refresh_settings(force=True)

    def _handle_settings_save_error(self, error: Exception) -> None:
        self._save_pending = False
        logger.warning("保存并重启设置失败: %s", error)
        self.save_restart_button.setText(button_text("gui.saveAndRestart"))
        if getattr(error, "code", "") == "portInUse":
            self.upload_error_label.setText(t("gui.portInUse", port=getattr(error, "port", "")))
        else:
            self.upload_error_label.setText(t("gui.settingsSaveFailed"))
        self._set_settings_controls_enabled(True)

    def _on_change_password(self) -> None:
        self.app.show_change_password_dialog()

    def _on_clear_data(self) -> None:
        self.app.show_clear_data_dialog()
