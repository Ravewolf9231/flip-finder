# PyInstaller spec: builds dist/FlipFinder/ with two programs sharing one set of libraries.
#   FlipFinder.exe       the app (no console window)
#   flipfinder-cli.exe   command line, e.g. for Windows Task Scheduler: flipfinder-cli.exe run
# Build from the repository root:  pyinstaller packaging/flipfinder.spec
from pathlib import Path

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"
datas = [
    (str(SRC / "flipfinder" / "db" / "schema.sql"), "flipfinder/db"),
    (str(SRC / "flipfinder" / "db" / "seed.sql"), "flipfinder/db"),
    (str(SRC / "flipfinder" / "gui" / "icon.png"), "flipfinder/gui"),
] + [(str(f), "flipfinder/db/migrations") for f in sorted((SRC / "flipfinder" / "db" / "migrations").glob("*.sql"))]
hidden = ["keyring.backends.Windows", "win32ctypes.core"]
excludes = ["tkinter", "gi", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtQuick",
            "PySide6.QtQml", "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtPdf"]
icon = str(SRC / "flipfinder" / "gui" / "icon.ico")


def analysis(script):
    return Analysis([str(ROOT / "packaging" / script)], pathex=[str(SRC)], datas=datas, hiddenimports=hidden,
                    excludes=excludes, noarchive=False)


gui_a = analysis("launch_gui.py")
cli_a = analysis("launch_cli.py")

gui_exe = EXE(PYZ(gui_a.pure), gui_a.scripts, [], exclude_binaries=True, name="FlipFinder", icon=icon,
              console=False, upx=False)
cli_exe = EXE(PYZ(cli_a.pure), cli_a.scripts, [], exclude_binaries=True, name="flipfinder-cli", icon=icon,
              console=True, upx=False)

coll = COLLECT(gui_exe, gui_a.binaries, gui_a.datas, cli_exe, cli_a.binaries, cli_a.datas,
               name="FlipFinder", upx=False)
