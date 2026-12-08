"""把界面用到的位图交给 Qt，运行时不再需要 Pillow。

图标在打包时由 scripts/generate_assets.py 用 Pillow 预渲染成 PNG（与原先运行时
现场绘制的像素完全相同），这里只用 Qt 读取。PNG 是无损格式，读回的 RGBA 像素与
Pillow 生成的一致，所以界面观感不变，而打包版可以不带 Pillow。

预渲染文件缺失时（例如源码开发时删掉了资源），回退到 Pillow 现场绘制。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QImage, QPixmap

from lanimals.gui.theme import TEXT_MUTED

ASSETS_DIR = Path(__file__).resolve().parent / "assets"

# 界面实际用到的尺寸与颜色；generate_assets.py 按这里的清单预渲染。
APP_ICON_SIZES = (16, 28, 32, 64)
GEAR_ICON_SIZE = 16
GEAR_ICON_COLORS = tuple(dict.fromkeys(TEXT_MUTED))


def app_icon_asset(size: int) -> Path:
    return ASSETS_DIR / f"icon-{size}.png"


def gear_icon_asset(size: int, color: str) -> Path:
    return ASSETS_DIR / f"gear-{size}-{color.lstrip('#').lower()}.png"


def _qimage_from_pil(image) -> QImage:
    rgba = image.convert("RGBA")
    return QImage(
        rgba.tobytes("raw", "RGBA"), rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888
    ).copy()


def _load_rgba(path: Path) -> QImage | None:
    image = QImage(str(path))
    if image.isNull():
        return None
    return image.convertToFormat(QImage.Format.Format_RGBA8888)


def app_icon_image(size: int) -> QImage:
    """与窗口/任务栏同源的小猫图标。"""
    image = _load_rgba(app_icon_asset(size))
    if image is None:
        from lanimals.gui.theme import load_app_icon_image

        image = _qimage_from_pil(load_app_icon_image(size))
    return image


def gear_icon_image(size: int, color: str) -> QImage:
    image = _load_rgba(gear_icon_asset(size, color))
    if image is None:
        from lanimals.gui.theme import create_gear_image

        image = _qimage_from_pil(create_gear_image(size, color=color))
    return image


def app_icon_pixmap(size: int) -> QPixmap:
    return QPixmap.fromImage(app_icon_image(size))


def gear_icon_pixmap(size: int, color: str) -> QPixmap:
    return QPixmap.fromImage(gear_icon_image(size, color))


def qr_code_image(url: str, scale: int = 6, border: int = 2) -> QImage:
    """二维码：segno 直接输出 PNG，由 Qt 解码。"""
    from lanimals.network import qr_png_bytes

    image = QImage.fromData(qr_png_bytes(url, scale=scale, border=border), "PNG")
    if image.isNull():
        raise ValueError("无法解码二维码图像")
    return image.convertToFormat(QImage.Format.Format_RGBA8888)


def qr_code_pixmap(url: str, scale: int = 6, border: int = 2) -> QPixmap:
    return QPixmap.fromImage(qr_code_image(url, scale=scale, border=border))
