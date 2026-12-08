import re
import tomllib
from pathlib import Path


def test_wheel_package_data_includes_locale_json_files():
    project = Path(__file__).parents[1]
    with (project / "pyproject.toml").open("rb") as source:
        config = tomllib.load(source)

    package_data = config["tool"]["setuptools"]["package-data"]["lanimals"]
    assert "web/locales/*.json" in package_data

    package_discovery = config["tool"]["setuptools"]["packages"]["find"]
    assert package_discovery["include"] == ["lanimals*"]
    assert "data*" in package_discovery["exclude"]


def test_requirements_file_contains_every_runtime_dependency():
    project = Path(__file__).parents[1]
    with (project / "pyproject.toml").open("rb") as source:
        config = tomllib.load(source)

    def package_name(requirement: str) -> str:
        return re.split(r"[<>=!~\[]", requirement, maxsplit=1)[0].strip().lower()

    runtime = {package_name(item) for item in config["project"]["dependencies"]}
    requirements = {
        package_name(line)
        for line in (project / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert runtime <= requirements


def test_build_excludes_only_modules_the_app_never_imports():
    """打包时排除的模块必须确实没被 LANimals 源码直接导入，否则打包版会缺功能。"""
    import ast
    import importlib.util

    project = Path(__file__).parents[1]
    spec = importlib.util.spec_from_file_location("build_app", project / "scripts" / "build_app.py")
    build_app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_app)
    excluded = set(build_app.EXCLUDED_MODULES)

    imported: set[str] = set()
    for source in (project / "lanimals").rglob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
                imported.update(f"{node.module}.{alias.name}" for alias in node.names)

    clashes = {
        name for name in imported
        if any(name == ex or name.startswith(ex + ".") for ex in excluded)
    }
    assert not clashes
