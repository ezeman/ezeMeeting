# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec — build ด้วย:  pyinstaller --noconfirm MeetingMinutesAI.spec
from PyInstaller.utils.hooks import collect_all

datas, binaries, hiddenimports = [], [], []
# แพ็กเกจที่มี DLL / ไฟล์ข้อมูลแนบมา ต้อง collect ให้ครบ ไม่งั้น .exe จะหาไม่เจอ
for pkg in ["customtkinter", "faster_whisper", "ctranslate2", "av", "onnxruntime",
            "tokenizers", "sounddevice", "_sounddevice_data", "soundfile", "_soundfile_data", "docx"]:
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception as e:  # แพ็กเกจบางตัวอาจไม่มีในบางเวอร์ชัน
        print(f"[spec] skip {pkg}: {e}")

a = Analysis(
    ["app.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["matplotlib", "pandas", "scipy", "torch", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MeetingMinutesAI",
    debug=False,
    strip=False,
    upx=False,
    console=False,          # เปลี่ยนเป็น True ชั่วคราวถ้าต้องการดู error ตอน debug
    icon="icon.ico" if __import__("os").path.exists("icon.ico") else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="MeetingMinutesAI",
)
