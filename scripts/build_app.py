"""LANimals 跨平台一键打包脚本 (PyInstaller)。

支持 Windows (.exe / 便携绿色目录)、macOS (.app) 和 Linux (独立二进制包)。
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

# 打包版用不到、但会被依赖顺带拉进来的模块（只影响打包体积，不影响源码运行）：
# - uvloop / watchfiles / yaml / dotenv：uvicorn[standard] 的可选加速与热重载组件，
#   缺失时 uvicorn 自动回退到标准 asyncio 事件循环，桌面版从不使用热重载或 YAML 日志配置。
# - Pillow 的 AVIF / WebP / 字体 / 色彩管理扩展：我们只用 PIL 画图标、读 PNG 二维码。
#   注意：Web 端上传与预览图片由浏览器完成，与这里的 Pillow 解码器无关。
# - PySide6.QtNetwork：桌面界面不用 Qt 网络栈（服务端是 uvicorn），排除后不再携带
#   Qt 自带的 OpenSSL 与 TLS 插件。
EXCLUDED_MODULES = [
    "uvloop",
    "watchfiles",
    "yaml",
    "dotenv",
    "PIL._avif",
    "PIL._webp",
    "PIL._imagingft",
    "PIL._imagingcms",
    "PIL._imagingtk",
    "PIL.ImageQt",
    "PySide6.QtNetwork",
    "tkinter",
]


def _elf_needed(path: Path) -> set[str]:
    """读取 ELF 文件的 DT_NEEDED 依赖名（Linux）。"""
    try:
        output = subprocess.run(
            ["readelf", "-d", str(path)], capture_output=True, text=True, check=False
        ).stdout
    except FileNotFoundError:
        return set()
    names = set()
    for line in output.splitlines():
        if "(NEEDED)" in line and "[" in line:
            names.add(line.rsplit("[", 1)[1].rstrip("]"))
    return names


def _is_elf(path: Path) -> bool:
    try:
        with path.open("rb") as source:
            return source.read(4) == b"\x7fELF"
    except OSError:
        return False


def _prune_linux_gtk_theme(internal: Path) -> None:
    """去掉 Qt 的 GTK3 主题插件，以及只有它才需要的 GTK/cairo/pango 等系统库。

    LANimals 的界面全部自绘（qt_theme.py），不依赖 GTK 主题；这个插件却会把约 40MB
    系统库拉进发布包。只删除“仅被 GTK 插件依赖”的库，其他组件仍需要的一律保留。
    """
    plugin = internal / "PySide6" / "Qt" / "plugins" / "platformthemes" / "libqgtk3.so"
    if not plugin.exists():
        return
    top_level = {p.name: p for p in internal.iterdir() if p.is_file() and _is_elf(p)}

    def closure(roots: list[Path]) -> set[str]:
        seen: set[str] = set()
        stack = list(roots)
        while stack:
            for name in _elf_needed(stack.pop()):
                if name in top_level and name not in seen:
                    seen.add(name)
                    stack.append(top_level[name])
        return seen

    others = [
        p for p in internal.parent.rglob("*")
        if p.is_file() and p != plugin and p.name not in top_level and _is_elf(p)
    ]
    # 顶层库本身也可能被 dlopen（没人 NEEDED 它们），这些一律视为仍需要。
    needed_anywhere = set().union(*(_elf_needed(p) for p in top_level.values())) | set().union(
        *(_elf_needed(p) for p in others)
    ) | _elf_needed(plugin)
    unreferenced = [top_level[n] for n in top_level if n not in needed_anywhere]
    keep = closure(others + unreferenced) | {p.name for p in unreferenced}
    removable = closure([plugin]) - keep
    plugin.unlink()
    for name in sorted(removable):
        top_level[name].unlink()
    print(f"[Prune] 移除 GTK3 主题插件及 {len(removable)} 个仅它需要的系统库")


def prune_bundle(app_dist: Path) -> None:
    """删除 PyInstaller 收集了、但 LANimals 运行时不会用到的 Qt 文件。"""
    removed = 0
    for candidate in app_dist.rglob("*"):
        if candidate.is_symlink() or not candidate.exists():
            continue
        relative = candidate.as_posix()
        # Qt 自带的翻译只会被 QTranslator 加载，LANimals 的界面文案由 gui/i18n.py 提供。
        if candidate.is_dir() and candidate.name == "translations" and "PySide6" in relative:
            shutil.rmtree(candidate)
            removed += 1
        # Windows 的软件 OpenGL 渲染器（约 20MB）；Qt Widgets 界面不使用 OpenGL。
        elif candidate.is_file() and candidate.name == "opengl32sw.dll":
            candidate.unlink()
            removed += 1
    print(f"[Prune] 移除 {removed} 个未使用的 Qt 资源")
    if sys.platform.startswith("linux"):
        _prune_linux_gtk_theme(app_dist / "_internal")


def main() -> int:
    parser = argparse.ArgumentParser(description="LANimals build tool")
    parser.add_argument(
        "--mode",
        choices=["onedir", "onefile"],
        default="onedir",
        help="打包模式：onedir (便携绿色文件夹，秒开推荐) 或 onefile (单文件版)",
    )
    args = parser.parse_args()

    project_root = Path(__file__).resolve().parent.parent
    os.chdir(project_root)
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    print("=== [1/4] 生成高分辨率图标资产 ===")
    from scripts.generate_assets import generate_icon

    assets_dir = project_root / "lanimals" / "gui" / "assets"
    generate_icon(assets_dir)

    print(f"\n=== [2/4] 配置 PyInstaller 打包参数 (平台: {platform.system()}) ===")
    path_sep = ";" if sys.platform == "win32" else ":"

    # 包含 Web 静态前端资源与 GUI 图标
    web_data = f"lanimals/web{path_sep}lanimals/web"
    assets_data = f"lanimals/gui/assets{path_sep}lanimals/gui/assets"

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--name=LANimals",
        "--noconsole",
        "--clean",
        "--noconfirm",
        f"--add-data={web_data}",
        f"--add-data={assets_data}",
        "--hidden-import=uvicorn.logging",
        "--hidden-import=uvicorn.loops",
        "--hidden-import=uvicorn.loops.auto",
        "--hidden-import=uvicorn.protocols",
        "--hidden-import=uvicorn.protocols.http",
        "--hidden-import=uvicorn.protocols.http.auto",
        "--hidden-import=uvicorn.protocols.websockets",
        "--hidden-import=uvicorn.protocols.websockets.auto",
        "--hidden-import=uvicorn.lifespan",
        "--hidden-import=uvicorn.lifespan.on",
    ]
    cmd += [f"--exclude-module={name}" for name in EXCLUDED_MODULES]
    if sys.platform.startswith("linux"):
        # 去掉调试符号；macOS 不剥离（会破坏代码签名），Windows 无此需要。
        cmd.append("--strip")

    if args.mode == "onefile":
        cmd.append("--onefile")
    else:
        cmd.append("--onedir")

    if sys.platform == "win32":
        ico_file = assets_dir / "icon.ico"
        if ico_file.exists():
            cmd.append(f"--icon={ico_file}")
    elif sys.platform == "darwin":
        png_file = assets_dir / "icon.png"
        if png_file.exists():
            cmd.append(f"--icon={png_file}")

    cmd.append("lanimals/__main__.py")

    print("执行命令:", " ".join(cmd))
    print("\n=== [3/4] 开始构建打包 ===")
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print("❌ 打包构建失败！", file=sys.stderr)
        return result.returncode

    print("\n=== [4/4] 整理输出产物 ===")
    dist_dir = project_root / "dist"
    if args.mode == "onedir":
        # macOS 的 --windowed onedir 产物是 .app 包；Windows/Linux 才是同名目录。
        app_dist = dist_dir / ("LANimals.app" if sys.platform == "darwin" else "LANimals")
        if app_dist.exists():
            prune_bundle(app_dist)
            # 拷贝说明文档
            documentation_dir = app_dist / "Contents" / "Resources" if sys.platform == "darwin" else app_dist
            for doc in ["README.zh-CN.md", "README.md"]:
                doc_path = project_root / doc
                if doc_path.exists():
                    shutil.copy2(doc_path, documentation_dir / doc)
            print(f"[OK] 便携绿色版构建完成！目录位置: {app_dist.resolve()}")
            if sys.platform == "win32":
                print(f"[Run] 双击运行: {app_dist / 'LANimals.exe'}")
    else:
        print(f"[OK] 单文件版构建完成！产物位置: {dist_dir.resolve()}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
