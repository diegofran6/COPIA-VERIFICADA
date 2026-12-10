"""Genera packaging/windows/version.txt (datos del .exe) y muestra la versión.

Uso: python packaging/escribir_version.py
Imprime líneas NOMBRE=..., VERSION=... para usarlas en GitHub Actions.
"""
import os
import sys

RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(RAIZ, "app"))
import app_info  # noqa: E402

partes = [int(x) for x in app_info.VERSION.split(".")] + [0, 0, 0]
v = tuple(partes[:4])

texto = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={v}, prodvers={v}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040A04B0', [
      StringStruct('CompanyName', {app_info.EMPRESA!r}),
      StringStruct('FileDescription', {app_info.NOMBRE!r}),
      StringStruct('FileVersion', {app_info.VERSION!r}),
      StringStruct('ProductName', {app_info.NOMBRE!r}),
      StringStruct('ProductVersion', {app_info.VERSION!r}),
      StringStruct('OriginalFilename', {app_info.EJECUTABLE + '.exe'!r})])]),
    VarFileInfo([VarStruct('Translation', [0x040A, 1200])])
  ]
)
"""
destino = os.path.join(RAIZ, "packaging", "windows", "version.txt")
os.makedirs(os.path.dirname(destino), exist_ok=True)
with open(destino, "w", encoding="utf-8") as f:
    f.write(texto)

sys.stdout.reconfigure(newline="\n")  # sin \r en Windows
print(f"NOMBRE={app_info.NOMBRE}")
print(f"VERSION={app_info.VERSION}")
print(f"IDENTIFICADOR={app_info.IDENTIFICADOR}")
print(f"EMPRESA={app_info.EMPRESA}")
print(f"EJECUTABLE={app_info.EJECUTABLE}")
