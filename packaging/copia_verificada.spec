# Receta de PyInstaller para Mac (.app) y Windows (carpeta con .exe).
# Uso: pyinstaller packaging/copia_verificada.spec  (desde la raíz del repo)
# ffmpeg/ffprobe se buscan en build/ffmpeg/ (los deja ahí el flujo de GitHub).
import os
import sys

RAIZ = os.path.abspath(os.path.join(SPECPATH, ".."))
APP = os.path.join(RAIZ, "app")
ASSETS = os.path.join(RAIZ, "assets")
sys.path.insert(0, APP)
import app_info  # noqa: E402

ES_MAC = sys.platform == "darwin"
ES_WIN = sys.platform.startswith("win")
EXT = ".exe" if ES_WIN else ""

binarios = []
for nombre in ("ffmpeg", "ffprobe"):
    p = os.path.join(RAIZ, "build", "ffmpeg", nombre + EXT)
    if os.path.exists(p):
        binarios.append((p, "bin"))
    else:
        print(f"AVISO: no se encontró {p}; la app usará el ffmpeg del sistema si existe")

datos = [(os.path.join(APP, "ui.html"), "."), (os.path.join(APP, "fuentes"), "fuentes"), (os.path.join(APP, "img"), "img")]
licencias = os.path.join(RAIZ, "packaging", "licencias")
if os.path.isdir(licencias):
    datos.append((licencias, "licencias"))
datos.append((os.path.join(ASSETS, "icono.icns" if ES_MAC else "icono.ico"), "."))

ocultos = ["reporte", "app_info", "registro", "camaras", "medios", "xxhash"]
if ES_MAC:
    ocultos += ["AVFoundation", "CoreMedia", "Quartz", "Foundation", "AppKit", "webview.platforms.cocoa"]
if ES_WIN:
    ocultos += ["webview.platforms.winforms", "webview.platforms.edgechromium", "clr"]

a = Analysis(
    [os.path.join(APP, "copia.py")],
    pathex=[APP],
    binaries=binarios,
    datas=datos,
    hiddenimports=ocultos,
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)

icono = os.path.join(ASSETS, "icono.icns" if ES_MAC else "icono.ico")
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=app_info.EJECUTABLE,
    console=False,
    icon=icono,
    target_arch=os.environ.get("ARQUITECTURA") or None,
    version=os.path.join(SPECPATH, "windows", "version.txt") if ES_WIN else None,
)
coll = COLLECT(exe, a.binaries, a.datas, name=app_info.EJECUTABLE)

if ES_MAC:
    app = BUNDLE(
        coll,
        name=f"{app_info.NOMBRE}.app",
        icon=icono,
        bundle_identifier=app_info.IDENTIFICADOR,
        version=app_info.VERSION,
        info_plist={
            "CFBundleName": app_info.NOMBRE,
            "CFBundleDisplayName": app_info.NOMBRE,
            "CFBundleShortVersionString": app_info.VERSION,
            "CFBundleVersion": app_info.VERSION,
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
            "NSHumanReadableCopyright": f"© {app_info.EMPRESA}",
        },
    )
