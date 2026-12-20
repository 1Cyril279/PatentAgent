"""Run with a Windows x64 uv-managed Python and a synced project venv."""
from pathlib import Path
import subprocess
import sys
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
BUILD.mkdir(exist_ok=True)
runtime = BUILD / "runtime.zip"


def tree(z, base, prefix, skip=()):
    for path in base.rglob("*"):
        rel = path.relative_to(base)
        if set(rel.parts).intersection(skip) or "__pycache__" in rel.parts:
            continue
        if path.is_file() and path.suffix != ".pyc":
            z.write(path, prefix + rel.as_posix())


if sys.platform != "win32" or sys.prefix == sys.base_prefix or sys.maxsize < 2**32:
    sys.exit("Use a dedicated Windows x64 virtual environment")
packages = Path(sys.prefix) / "Lib/site-packages"
if "--reuse-runtime" not in sys.argv:
    if (packages / "pytest").exists():
        sys.exit("Use uv sync --frozen --extra mcp --no-dev --no-install-project")
    with zipfile.ZipFile(runtime, "w", zipfile.ZIP_DEFLATED, compresslevel=2) as z:
        tree(z, Path(sys.base_prefix), "python/", ("site-packages", "Scripts", "include", "libs"))
        tree(z, packages, "python/Lib/site-packages/")
if "--runtime-only" in sys.argv:
    sys.exit(0)
if not (ROOT / "frontend/dist/index.html").is_file():
    sys.exit("Build frontend first")

version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
with zipfile.ZipFile(BUILD / "app.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for name in subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0"):
        if name.split("/")[0] in {
            "agent", "compat", "engine", "models", "patent_agent", "reporting", "retrieval",
            "storage", "tools", "viz", "knowledge", "samples", "server.py",
            "LICENSE", "LICENSE-PatentSmelter.md",
        }:
            z.write(ROOT / name, name)
    tree(z, ROOT / "frontend/dist", "frontend/dist/")
    z.write(ROOT / "windows/desktop.py", "desktop.py")
    z.writestr("version.txt", version)
    required = {
        "server.py", "frontend/dist/index.html", "storage/columnar.py", "tools/runtime.py",
        "engine/adapters/staging.py", "retrieval/sharded.py",
    }
    if missing := required.difference(z.namelist()):
        sys.exit(f"Missing runtime modules or assets: {sorted(missing)}")

out = ROOT / "dist" / f"PatentAgent-V{version}-win-x64.exe"
out.parent.mkdir(exist_ok=True)
subprocess.run([
    r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe",
    "/nologo", "/platform:x64", "/target:winexe", "/codepage:65001",
    "/r:System.IO.Compression.dll", "/r:System.IO.Compression.FileSystem.dll",
    "/resource:runtime.zip,runtime", "/resource:app.zip,app",
    f"/out:{out}", str(ROOT / "windows/Setup.cs"),
], cwd=BUILD, check=True)
print(out)
