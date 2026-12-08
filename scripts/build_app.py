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
# - Pillow：界面图标在打包时预渲染成 PNG（scripts/generate_assets.py），二维码由 Qt 解码，
#   打包版运行时不需要 Pillow。Web 端上传与预览图片由浏览器完成，也与 Pillow 无关。
# - PySide6.QtNetwork：桌面界面不用 Qt 网络栈（服务端是 uvicorn），排除后不再携带
#   Qt 自带的 OpenSSL 与 TLS 插件。
EXCLUDED_MODULES = [
    "uvloop",
    "watchfiles",
    "yaml",
    "dotenv",
    "PIL",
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


# 不会被 LANimals 加载的 Qt 插件：(插件子目录, 文件名中包含的关键字)。关键字为 None 表示整个目录。
# - imageformats：界面只读 PNG（Qt 内置）和窗口图标 icon.ico（保留 qico）。
# - iconengines：SVG 图标引擎，界面不用 SVG。
# - tls / networkinformation：Qt 网络栈的插件，已不打包 QtNetwork。
# - platformthemes 的 gtk3：界面全部自绘，不用 GTK 主题（Linux 上还会拖进约 40MB 系统库）。
# - platforms：Windows 只用 qwindows；Linux 只用 xcb / wayland；各平台都保留 offscreen
#   （发布流程的冒烟测试要用）。其余是嵌入式设备用的显示后端。
# - egldeviceintegrations / generic：嵌入式 EGLFS 与 evdev/tuio 输入，只给上面那些后端用。
UNUSED_QT_PLUGINS: list[tuple[str, str | None]] = [
    ("imageformats", "gif"),
    ("imageformats", "jpeg"),
    ("imageformats", "tiff"),
    ("imageformats", "webp"),
    ("imageformats", "svg"),
    ("imageformats", "icns"),
    ("imageformats", "pdf"),
    ("iconengines", None),
    ("tls", None),
    ("networkinformation", None),
    ("platformthemes", "gtk3"),
    ("platforms", "direct2d"),
    ("platforms", "linuxfb"),
    ("platforms", "vnc"),
    ("platforms", "vkkhrdisplay"),
    ("platforms", "eglfs"),
    ("platforms", "minimal"),
    ("egldeviceintegrations", None),
    ("generic", None),
]


def _unused_qt_plugin_files(app_dist: Path) -> list[Path]:
    # macOS 的 .app 里 Resources/ 与 Frameworks/ 互相用符号链接指向同一批文件，
    # 按真实路径去重，只删真实文件。
    found: dict[Path, Path] = {}
    for plugins_dir in app_dist.rglob("plugins"):
        if not plugins_dir.is_dir() or "PySide6" not in plugins_dir.as_posix():
            continue
        for subdir, keyword in UNUSED_QT_PLUGINS:
            folder = plugins_dir / subdir
            if not folder.is_dir():
                continue
            for item in folder.iterdir():
                if item.is_file() and (keyword is None or keyword in item.name.lower()):
                    found.setdefault(item.resolve(), item.resolve())
    return list(found.values())


def _remove_dangling_symlinks(app_dist: Path) -> None:
    for root, dirs, files in os.walk(app_dist):
        for name in dirs + files:
            path = Path(root) / name
            if path.is_symlink() and not path.exists():
                path.unlink()


def _resign_macos_bundle(app_dist: Path) -> None:
    """裁剪会改变 .app 内容，必须重新做 ad-hoc 签名，否则 macOS 会提示“已损坏”。"""
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(app_dist)], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app_dist)], check=True)
    print("[Sign] 已重新签名并校验 .app")


def _prune_linux_orphan_libs(app_dist: Path, removed: list[Path]) -> int:
    """删除只被已移除插件依赖的共享库（按 ELF 的 DT_NEEDED 依赖图计算，Linux）。

    其他任何仍保留的组件需要的库一律保留；没有任何文件声明依赖的库（可能被 dlopen）也保留。
    """
    internal = app_dist / "_internal"
    pool: dict[str, Path] = {}
    for folder in (internal, internal / "PySide6" / "Qt" / "lib"):
        if folder.is_dir():
            for item in folder.iterdir():
                if item.is_file() and not item.is_symlink() and _is_elf(item):
                    pool[item.name] = item

    def closure(roots: list[Path]) -> set[str]:
        seen: set[str] = set()
        stack = list(roots)
        while stack:
            for name in _elf_needed(stack.pop()):
                if name in pool and name not in seen:
                    seen.add(name)
                    stack.append(pool[name])
        return seen

    removed_set = set(removed)
    roots = [
        item for item in app_dist.rglob("*")
        if item.is_file() and not item.is_symlink() and item not in removed_set
        and item.name not in pool and _is_elf(item)
    ]
    needed_anywhere: set[str] = set()
    for item in [*roots, *pool.values(), *removed]:
        needed_anywhere |= _elf_needed(item)
    unreferenced = [pool[name] for name in pool if name not in needed_anywhere]
    keep = closure(roots + unreferenced) | {item.name for item in unreferenced}
    orphans = closure(removed) - keep
    for name in sorted(orphans):
        pool[name].unlink()
    return len(orphans)


def prune_bundle(app_dist: Path) -> None:
    """删除 PyInstaller 收集了、但 LANimals 运行时不会用到的 Qt 文件。"""
    removed = 0
    for candidate in list(app_dist.rglob("*")):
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

    plugins = _unused_qt_plugin_files(app_dist)
    if sys.platform.startswith("linux"):
        # 先算依赖再删插件，确保读得到被删插件的依赖表。
        orphan_count = _prune_linux_orphan_libs(app_dist, plugins)
        print(f"[Prune] 移除 {orphan_count} 个只被未用插件依赖的共享库")
    for plugin in plugins:
        plugin.unlink()
    _remove_dangling_symlinks(app_dist)
    print(f"[Prune] 移除 {len(plugins)} 个未使用的 Qt 插件")
    if sys.platform == "darwin":
        _resign_macos_bundle(app_dist)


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
