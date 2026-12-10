"""Archivo de registro (log) de la app.

Mac:     ~/Library/Logs/<CARPETA_DATOS>/<ejecutable>.log
Windows: %LOCALAPPDATA%\\<CARPETA_DATOS>\\Logs\\<ejecutable>.log
Rota a los 2 MB y guarda los últimos 5 archivos.
"""
import logging
import os
import platform
import sys
import threading
from logging.handlers import RotatingFileHandler

import app_info

log = logging.getLogger(app_info.EJECUTABLE)
ARCHIVO = os.path.join(app_info.LOGS, f"{app_info.EJECUTABLE.lower()}.log")


def configurar():
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    formato = logging.Formatter("%(asctime)s  %(levelname)-7s %(threadName)s  %(message)s")
    try:
        os.makedirs(app_info.LOGS, exist_ok=True)
        h = RotatingFileHandler(ARCHIVO, maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8")
        h.setFormatter(formato)
        log.addHandler(h)
    except OSError:
        pass
    if not app_info.EMPAQUETADA:
        c = logging.StreamHandler(sys.stderr)
        c.setFormatter(formato)
        log.addHandler(c)

    def sin_atrapar(tipo, valor, tb):
        log.critical("Error no controlado", exc_info=(tipo, valor, tb))

    def sin_atrapar_hilo(args):
        log.critical(f"Error no controlado en el hilo {args.thread.name if args.thread else '?'}",
                     exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = sin_atrapar
    threading.excepthook = sin_atrapar_hilo

    log.info("=" * 60)
    log.info(f"{app_info.NOMBRE} {app_info.VERSION} · {platform.system()} {platform.release()} "
             f"({platform.machine()}) · Python {platform.python_version()}")
    log.info(f"Empaquetada: {app_info.EMPAQUETADA} · recursos: {app_info.RECURSOS}")
    log.info(f"Datos: {app_info.DATOS}")
    log.info(f"ffmpeg: {app_info.ejecutable('ffmpeg') or 'NO ENCONTRADO'} · "
             f"ffprobe: {app_info.ejecutable('ffprobe') or 'NO ENCONTRADO'}")
    return log
