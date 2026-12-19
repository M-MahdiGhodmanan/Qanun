"""Build the Qanun one-file executable with PyInstaller."""

import PyInstaller.__main__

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