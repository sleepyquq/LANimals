"""生成 LANimals 猫咪图标资产 (PNG 与 Windows ICO)。"""

from __future__ import annotations

import sys
from pathlib import Path

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from lanimals.gui.theme import create_cat_logo_image


def generate_icon(assets_dir: Path) -> None:
    assets_dir.mkdir(parents=True, exist_ok=True)
    img = create_cat_logo_image(256)

    png_path = assets_dir / "icon.png"
    ico_path = assets_dir / "icon.ico"

    img.save(png_path, format="PNG")
    img.save(ico_path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"Generated {png_path} and {ico_path}")
    generate_rendered_icons(assets_dir)


def generate_rendered_icons(assets_dir: Path) -> None:
    """预渲染界面用到的小图标，让运行时只用 Qt 读取 PNG、不再依赖 Pillow。

    像素与原先运行时现场绘制的结果完全一致（同样的 Pillow 绘制与缩放，PNG 无损保存）。
    """
    from lanimals.gui.icons import (
        APP_ICON_SIZES,
        GEAR_ICON_COLORS,
        GEAR_ICON_SIZE,
        app_icon_asset,
        gear_icon_asset,
    )
    from lanimals.gui.theme import create_gear_image, load_app_icon_image

    for size in APP_ICON_SIZES:
        load_app_icon_image(size).save(app_icon_asset(size), format="PNG")
    for color in GEAR_ICON_COLORS:
        create_gear_image(GEAR_ICON_SIZE, color=color).save(gear_icon_asset(GEAR_ICON_SIZE, color), format="PNG")
    print(f"Pre-rendered {len(APP_ICON_SIZES) + len(GEAR_ICON_COLORS)} UI icons in {assets_dir}")


if __name__ == "__main__":
    generate_icon(project_root / "lanimals" / "gui" / "assets")
