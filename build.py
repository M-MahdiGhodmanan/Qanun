r"""Build the Qanun one-file executable with PyInstaller.

Run inside the project virtual environment after installing requirements:
    .\.venv\Scripts\python.exe build.py

The SQL schema and image assets are bundled as data files because the frozen
application resolves them relative to its own package/bundle directory.
Output is written to ``dist/Qanun.exe`` (and a generated ``Qanun.spec``).
"""

# PyInstaller is a build-time dependency only; the GUI itself uses PySide6.
import PyInstaller.__main__

# --onefile with --windowed produces a single GUI executable and no console.
# --add-data uses ';' as the source/destination separator on Windows.
PyInstaller.__main__.run([
    "main.py",
    "--name", "Qanun",
    "--onefile",
    "--windowed",
    "--noupx",
    "--icon", "assets/qanun.ico",
    "--add-data", "schema.sql;.",
    "--add-data", "assets;assets",
    "--noconfirm",
    "--clean",
])