# PyInstaller recipe for the Windows app (one folder, not one file: it starts faster and is flagged by
# antivirus tools far less often). Run from the repository root after building the UI:
#   uv run --group exe pyinstaller --noconfirm packaging/windows/cullmate.spec
import tomllib
from importlib.metadata import distributions
from pathlib import Path

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules, copy_metadata, get_package_paths
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

ROOT = Path(SPECPATH).parents[1]
PKG = ROOT / "src" / "cullmate"
version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
numbers = (*map(int, version.split(".")), 0)
if not (PKG / "web" / "index.html").exists():
    raise SystemExit("build the UI first: cd frontend && npm ci && npm run build")


def licence_texts() -> Path:
    """One file with the licence of every Python package in the build environment, to ship with the app."""
    out = Path(workpath) / "THIRD-PARTY-LICENSES.txt"
    parts = []
    for d in sorted(distributions(), key=lambda d: d.metadata["Name"].lower()):
        name = d.metadata["Name"]
        if name == "cullmate":
            continue
        kind = d.metadata.get("License-Expression") or (d.metadata.get("License") or "see below").splitlines()[0][:100]
        texts = [f for f in d.files or [] if f.name.upper().startswith(("LICEN", "COPYING", "NOTICE", "THIRDPARTY"))]
        body = "\n\n".join(f.locate().read_text(encoding="utf-8", errors="replace").strip() for f in texts if f.locate().is_file())
        parts.append(f"{'=' * 90}\n{name} {d.version} ({kind})\n\n{body}\n")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(parts), encoding="utf-8")
    return out


# UTF-8 as the code page of the process: C libraries then open every file name (a Hindi folder, "Jos\u00e9" as user name)
MANIFEST = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges>
    <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
  </requestedPrivileges></security></trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1"><application>
    <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/>
  </application></compatibility>
  <application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>
    <activeCodePage xmlns="http://schemas.microsoft.com/SMI/2019/WindowsSettings">UTF-8</activeCodePage>
    <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
  </windowsSettings></application>
  <dependency><dependentAssembly>
    <assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" version="6.0.0.0" processorArchitecture="*"
      publicKeyToken="6595b64144ccf1df" language="*"/>
  </dependentAssembly></dependency>
</assembly>
"""

a = Analysis(
    [str(ROOT / "packaging" / "windows" / "entry.py")],
    pathex=[str(ROOT / "src")],
    datas=[
        (str(PKG / "web"), "cullmate/web"),
        (str(PKG / "retouch" / "data"), "cullmate/retouch/data"),
        (str(ROOT / "LICENSE"), "."),
        (str(licence_texts()), "."),
        *copy_metadata("cullmate"),
    ],
    # loaded by file name at run time, so PyInstaller cannot see them
    binaries=collect_dynamic_libs("mediapipe")
    + [(str(f), "jpeglib/cjpeglib") for f in (Path(get_package_paths("jpeglib")[1]) / "cjpeglib").glob("*.pyd")],
    hiddenimports=collect_submodules("cullmate") + collect_submodules("jpeglib") + ["mediapipe.tasks.c"],
    excludes=["IPython", "pytest", "torch", "tensorflow", "PyInstaller", "setuptools", "pip"],
)
# OpenCV's video decoder (27 MB): cullmate never opens videos with it
a.binaries = [b for b in a.binaries if "opencv_videoio_ffmpeg" not in b[0]]
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="cullmate",
    icon=str(ROOT / "packaging" / "windows" / "cullmate.ico"),
    console=True,   # the window says cullmate is running; closing it stops cullmate. Also the command line tool.
    upx=False,
    manifest=MANIFEST,
    version=VSVersionInfo(
        ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("CompanyName", "cullmate"),
                StringStruct("FileDescription", "cullmate"),
                StringStruct("FileVersion", version),
                StringStruct("ProductName", "cullmate"),
                StringStruct("ProductVersion", version),
                StringStruct("LegalCopyright", "MIT License"),
                StringStruct("OriginalFilename", "cullmate.exe"),
            ])]),
            VarFileInfo([VarStruct("Translation", [1033, 1200])]),
        ],
    ),
)
coll = COLLECT(exe, a.binaries, a.datas, name="cullmate", upx=False)
