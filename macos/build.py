"""Build an unsigned, script-free local macOS package from a production-only uv environment."""
import argparse
import hashlib
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
ID = "org.patentagent.desktop"
MODULES = set("agent compat engine models patent_agent patent_mcp reporting retrieval storage tools viz".split())
FILES = {"server.py", "mcp_server.py", "mcp_http_server.py", "LICENSE", "LICENSE-PatentSmelter.md"}


def check_tree(root):
    root = root.resolve(strict=True)
    for path in root.rglob("*"):
        if path.is_symlink():
            if path.readlink().is_absolute() or not path.resolve(strict=True).is_relative_to(root):
                raise ValueError(f"External symlink in package: {path.name}")


def copy_app(dest):
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
    for name in filter(None, names):
        rel = Path(name)
        if not (name in FILES or (rel.parts[0] in MODULES and rel.suffix == ".py")
                or (rel.parent == Path("knowledge") and rel.suffix in {".json", ".txt"})):
            continue
        src = ROOT / rel
        if src.resolve(strict=True) != src:
            raise ValueError(f"Linked source: {name}")
        (dest / rel.parent).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest / rel)
    shutil.copyfile(ROOT / "macos/desktop.py", dest / "desktop.py")
    frontend = ROOT / "frontend/dist"
    if not (frontend / "index.html").is_file() or frontend.resolve() != frontend:
        raise ValueError("Build frontend first")
    check_tree(frontend)
    for file in frontend.rglob("*"):
        if file.is_file() and (file.suffix not in {".js", ".css", ".html", ".svg", ".png", ".ico", ".woff2"}
                               or file.is_symlink()):
            raise ValueError(f"Unexpected frontend asset: {file.name}")
    shutil.copytree(frontend, dest / "frontend/dist")


def copy_runtime(runtime, dest):
    interpreter = runtime / "bin/python"
    base = Path(subprocess.check_output([interpreter, "-IB", "-c",
                "import sys; assert sys.version_info[:2]==(3,13);print(sys.base_prefix)"], text=True).strip())
    site = runtime / "lib/python3.13/site-packages"
    if not (site / "mcp").is_dir() or any(site.glob("*pytest*")) or any(site.glob("*editable*")):
        raise ValueError("Use uv sync --frozen --extra mcp --no-dev --no-install-project")
    check_tree(site)
    (dest / "bin").mkdir(parents=True)
    shutil.copy2(interpreter.resolve(), dest / "bin/python3.13")
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "site-packages", "*.pth",
                                  "_virtualenv.py", "pip", "pip-*.dist-info")
    shutil.copytree(base / "lib", dest / "lib", symlinks=True, ignore=ignore)
    shutil.copytree(site, dest / "lib/python3.13/site-packages", symlinks=True, ignore=ignore)


def build(runtime, output):
    if sys.platform != "darwin":
        raise RuntimeError("Requires macOS")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pa-package-") as directory:
        root = Path(directory) / "root"
        contents = root / "PatentAgent.app/Contents"
        executable = contents / "MacOS/PatentAgent"
        executable.parent.mkdir(parents=True)
        plist = dict(CFBundleIdentifier=ID, CFBundleName="PatentAgent", CFBundlePackageType="APPL",
                     CFBundleExecutable="PatentAgent", CFBundleVersion=version,
                     CFBundleShortVersionString=version, NSHighResolutionCapable=True)
        (contents / "Info.plist").write_bytes(plistlib.dumps(plist))
        subprocess.run(["swiftc", "-module-cache-path", str(Path(directory) / "modules"),
                        str(ROOT / "macos/Launcher.swift"), "-o", executable], check=True)
        copy_app(contents / "Resources/app")
        copy_runtime(runtime, contents / "Resources/python")
        check_tree(contents)
        subprocess.run(["pkgbuild", "--root", root, "--install-location", "/Applications",
                        "--identifier", ID, "--version", version, "--ownership", "recommended",
                        output], check=True)
    with output.open("rb") as stream:
        print(platform.machine(), version, output, hashlib.file_digest(stream, "sha256").hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/PatentAgent.pkg")
    args = parser.parse_args()
    build(args.runtime.resolve(), args.output.resolve())
