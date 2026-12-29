# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

spec_root = Path(SPECPATH).resolve()
scripts_dir = spec_root / "scripts"

hidden_imports = [
    "version",
    "auto_sync_metrics",
    "run_pipeline",
    "file_organizer",
    "generate_reports",
    "map_quartile",
    "process_splitter",
    "scopus_fetch",
    "search_papers",
    "upload_to_supabase",
    "supabase",
    "ttkbootstrap",
]

# รวม submodule ของ supabase/postgrest หากมี
for pkg in ("supabase", "postgrest"):
  try:
    hidden_imports.extend(collect_submodules(pkg))
  except Exception:
    pass

a = Analysis(
    [str(scripts_dir / "gui_app.py")],
    pathex=[str(spec_root), str(scripts_dir)],
    binaries=[],
    datas=[
        (str(scripts_dir / "version.py"), "scripts"),
    ],
    hiddenimports=sorted(set(hidden_imports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Scopus Sync",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)