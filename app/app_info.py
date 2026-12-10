"""Datos de la app en un solo lugar: nombre, identificador, versión y rutas.

Para cambiar el nombre de la app, edita NOMBRE (y, antes de la primera venta,
IDENTIFICADOR y CARPETA_DATOS). El instalador toma estos valores al compilar.
"""
import os
import sys

NOMBRE = "Clonex"
IDENTIFICADOR = "com.pandapost.clonex"
# Nombre del ejecutable y del archivo de registro (sin espacios)
EJECUTABLE = "Clonex"
VERSION = "2.1.0"
EMPRESA = "Panda Post"
# Nombre de la carpeta de datos (sin espacios).
CARPETA_DATOS = "Clonex"
# Carpeta de la versión 2.0 (Copia Verificada), para traer su configuración.
CARPETA_DATOS_ANTERIOR = "CopiaVerificada"

ES_MAC = sys.platform == "darwin"
ES_WINDOWS = sys.platform.startswith("win")
EMPAQUETADA = getattr(sys, "frozen", False)

# Carpeta donde están ui.html, el ícono y los binarios incluidos (ffmpeg).
if EMPAQUETADA:
    RECURSOS = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
else:
    RECURSOS = os.path.dirname(os.path.abspath(__file__))
    _assets = os.path.join(os.path.dirname(RECURSOS), "assets")

BIN = os.path.join(RECURSOS, "bin")


def _carpeta_datos():
    if ES_MAC:
        base = os.path.expanduser("~/Library/Application Support")
    elif ES_WINDOWS:
        base = os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, CARPETA_DATOS)


DATOS = _carpeta_datos()
DATOS_ANTERIOR = os.path.join(os.path.dirname(DATOS), CARPETA_DATOS_ANTERIOR)
CONFIG = os.path.join(DATOS, "config.json")


def _carpeta_logs():
    if ES_MAC:
        return os.path.expanduser(f"~/Library/Logs/{CARPETA_DATOS}")
    if ES_WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or DATOS
        return os.path.join(base, CARPETA_DATOS, "Logs")
    return os.path.join(DATOS, "logs")


LOGS = _carpeta_logs()


def ruta_icono():
    nombre = "icono.icns" if ES_MAC else "icono.ico"
    for base in (RECURSOS, globals().get("_assets", "")):
        p = os.path.join(base, nombre)
        if base and os.path.exists(p):
            return p
    return None


def carpeta_discos():
    """Dónde abrir los diálogos para elegir discos."""
    if ES_MAC:
        return "/Volumes"
    return ""


def ejecutable(nombre):
    """Busca un binario: primero el incluido en la app, luego el sistema."""
    import shutil
    archivo = nombre + (".exe" if ES_WINDOWS else "")
    candidatos = [os.path.join(BIN, archivo)]
    if ES_MAC:
        candidatos += [f"/opt/homebrew/bin/{nombre}", f"/usr/local/bin/{nombre}"]
    candidatos.append(shutil.which(nombre) or "")
    for c in candidatos:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None
