"""Build both portable packages from the same app sources."""

import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.2.0"
NAME = f"thinksmart-light-manager-{VERSION}"
PYTHON = "3.14.10"
COMPONENTS = {
    "core": "c281a45a6f32d09f5964c6c46e9438ac11a578949ae50b486f8a7e3077190171",
    "exe": "020fe726f23828d705fea820613f7f6806d94a25fa765ad1cd3edd6d4c8a118a",
    "lib": "b1af18657af9de511c8c66dfc5ab8e89965c95339cc759c3d0733a8eab6a14fc",
    "tcltk": "9642593510b188aa35dcdf1995cbe2b3c3c07446a0ac1dd0c1d1958bf25526f5",
}
APP_FILES = ("start.py", "manager.py", "backend.py", "simulate.py", "logo.png", "logo.ico")
ANDROID_BRIDGE = ("bridge.py", "android.html")


def copy_files(folder, dest, names):
    dest.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copy2(folder / name, dest / name)


def zip_folder(folder, output):
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for file in sorted(folder.rglob("*")):
            if file.is_file():
                archive.write(file, file.relative_to(folder.parent))


def cli_source():
    bundled = ROOT / "backend" / "thinksmart-led.py"
    return bundled if bundled.is_file() else ROOT.parent / "thinksmart-led" / "thinksmart-led.py"


def windows_source():
    bundled = ROOT / "windows" / "light-check.c"
    return bundled if bundled.is_file() else ROOT.parent / "thinksmart-led" / "windows-acceptance" / bundled.name


def build_ubuntu(stage):
    folder = stage / f"{NAME}-ubuntu-x86_64"
    copy_files(ROOT / "linux", folder, ("thinksmart-light-manager", "thinksmart-light-manager.desktop", "install-user"))
    copy_files(ROOT / "app", folder / "app", APP_FILES + ANDROID_BRIDGE)
    shutil.copy2(cli_source(), folder / "app" / "thinksmart-led.py")
    shutil.copy2(ROOT / "README.md", folder)
    copy_files(ROOT / "docs", folder / "docs", ("Wiki.md",))
    archive = ROOT / "dist" / (folder.name + ".tar.gz")
    with tarfile.open(archive, "w:gz") as output:
        output.add(folder, arcname=folder.name)
    return archive


def build_windows(stage, resource, zig, msi_dir):
    folder = stage / f"{NAME}-windows-x86_64"
    copy_files(ROOT / "app", folder / "app", APP_FILES)
    shutil.copy2(ROOT / "README.md", folder)
    copy_files(ROOT / "docs", folder / "docs", ("Wiki.md",))
    runtime = folder / "runtime"
    runtime.mkdir()
    base = f"https://www.python.org/ftp/python/{PYTHON}/amd64"
    for name, sha in COMPONENTS.items():
        msi = msi_dir / (name + ".msi")
        if not msi.is_file():
            with urllib.request.urlopen(f"{base}/{msi.name}", timeout=30) as response:
                payload = response.read()
            if hashlib.sha256(payload).hexdigest() != sha:
                raise ValueError(f"SHA-256 mismatch for {msi}")
            msi.write_bytes(payload)
        if hashlib.sha256(msi.read_bytes()).hexdigest() != sha:
            raise ValueError(f"SHA-256 mismatch for {msi}")
        subprocess.run(["msiextract", "-C", str(runtime), str(msi)], stdout=subprocess.DEVNULL, check=True)
    for path in ("libs", "Lib/test", "Lib/ensurepip", "Lib/idlelib", "tcl/nmake"):
        shutil.rmtree(runtime / path, ignore_errors=True)
    for path in runtime.rglob("__pycache__"):
        shutil.rmtree(path)
    subprocess.run([
        zig, "cc", "-target", "x86_64-windows-gnu", "-municode", "-Wl,--subsystem,windows",
        "-O2", "-s", str(ROOT / "windows/launcher.c"), str(resource),
        "-o", str(folder / "ThinkSmart 灯带管理.exe"),
    ], check=True)
    subprocess.run([
        zig, "cc", "-target", "x86_64-windows-gnu", "-O2", "-s",
        str(windows_source()), "-lhid", "-lsetupapi",
        "-o", str(folder / "app" / "light-native.exe"),
    ], check=True)
    archive = ROOT / "dist" / (folder.name + ".zip")
    zip_folder(folder, archive)
    return archive


def build_source(stage):
    folder = stage / f"{NAME}-source"
    copy_files(ROOT, folder, ("README.md",))
    copy_files(ROOT / "app", folder / "app", APP_FILES + ANDROID_BRIDGE)
    for name in ("linux", "windows", "tools", "android"):
        shutil.copytree(ROOT / name, folder / name, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
    copy_files(ROOT / "docs", folder / "docs", ("Wiki.md",))
    copy_files(cli_source().parent, folder / "backend", ("thinksmart-led.py",))
    shutil.copy2(windows_source(), folder / "windows" / "light-check.c")
    archive = ROOT / "dist" / (folder.name + ".zip")
    zip_folder(folder, archive)
    return archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zig", default="zig")
    parser.add_argument("--msi-dir", type=Path, help="Use an existing folder as the optional MSI download cache.")
    args = parser.parse_args()
    (ROOT / "dist").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="thinksmart-build-") as directory:
        stage = Path(directory)
        msi_dir = (args.msi_dir or stage / "msi").resolve()
        msi_dir.mkdir(parents=True, exist_ok=True)
        resource = stage / "launcher.res"
        subprocess.run([sys.executable, str(ROOT / "tools/draw-logo.py"), str(resource)], check=True)
        archives = [build_ubuntu(stage), build_windows(stage, resource, args.zig, msi_dir), build_source(stage)]
    apk = ROOT / "dist" / f"{NAME}-android.apk"
    if apk.is_file():
        archives.append(apk)
    sums = ""
    for archive in archives:
        sha = hashlib.sha256(archive.read_bytes()).hexdigest()
        sums += f"{sha}  {archive.name}\n"
        print(f"{archive.stat().st_size:>12}  {sha}  {archive.name}")
    (ROOT / "dist" / "SHA256SUMS.txt").write_text(sums, encoding="ascii")


if __name__ == "__main__":
    main()
