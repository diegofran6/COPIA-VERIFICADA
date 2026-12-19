#!/usr/bin/env python3
"""Copia Verificada — copia varios orígenes a varios destinos con verificación MD5
y reporte PDF (resumen, miniaturas de imágenes, 3 frames por video)."""

import csv
import errno
import hashlib
import json
import queue
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app_info  # noqa: E402
import registro  # noqa: E402

log = registro.log

AQUI = app_info.RECURSOS

BLOQUE = 8 * 1024 * 1024
IGNORAR = {".DS_Store", "Thumbs.db", "desktop.ini", ".Spotlight-V100", ".Trashes", ".fseventsd",
           ".TemporaryItems", "System Volume Information", "$RECYCLE.BIN", ".DocumentRevisions-V100"}
CONFIG = app_info.CONFIG

# ------------------------------------------------------------------ estado
E = {"estado": "listo", "mensaje": "", "archivo": "", "total_archivos": 0, "archivos_hechos": 0,
     "total_bytes": 0, "trabajo_total": 0, "trabajo_hecho": 0, "copiado": 0, "velocidad": 0, "restante": 0,
     "duracion": 0, "origenes": [], "destinos": [], "errores": [], "actividad": [], "reportes": [], "pdfs": [],
     "verificar": True, "etapas": False, "etapa": 1, "pausa": "",
     "e1": {"estado": "espera", "hecho": 0, "total": 0}, "e2": {"estado": "no", "hecho": 0, "total": 0}}
LOCK = threading.Lock()
CANCELAR = threading.Event()
ULTIMO_PING = [time.time()]
ACTIVIDAD = deque(maxlen=40)


def set_e(**kw):
    with LOCK:
        E.update(kw)


def actividad(nombre, estado, ok=None):
    (log.warning if ok is False else log.info)(f"{nombre}: {estado}")
    ACTIVIDAD.appendleft({"n": nombre, "e": estado, "ok": ok})
    set_e(actividad=list(ACTIVIDAD)[:12])


class Cancelado(Exception):
    pass


def legible(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {u}".replace(".", ",")
        n /= 1024
    return f"{n:.1f} PB".replace(".", ",")


# ------------------------------------------------------------------ motor
def es_oculto(n):
    return n.startswith(".") or n in IGNORAR


def listar(origen):
    out = []
    for raiz, carpetas, nombres in os.walk(origen):
        carpetas[:] = sorted(c for c in carpetas if not es_oculto(c))
        for n in sorted(nombres):
            if es_oculto(n) or n.endswith(".copiando"):
                continue
            r = os.path.join(raiz, n)
            if os.path.isfile(r) and not os.path.islink(r):
                out.append(os.path.relpath(r, origen))
    return out


HASH = ["md5"]          # algoritmo de la copia en curso: "md5" o "xxh64"
NOMBRE_HASH = {"md5": "MD5", "xxh64": "xxHash64"}


def nuevo_hash():
    if HASH[0] == "xxh64":
        import xxhash
        return xxhash.xxh64()
    return hashlib.md5()


def hay_xxhash():
    try:
        import xxhash  # noqa: F401
        return True
    except ImportError:
        return False


def hash_archivo(ruta, progreso):
    h = nuevo_hash()
    with open(ruta, "rb") as f:
        while True:
            if CANCELAR.is_set():
                raise Cancelado()
            d = f.read(BLOQUE)
            if not d:
                break
            h.update(d)
            progreso(len(d))
    return h.hexdigest()


def copiar(src, dsts, progreso):
    h = nuevo_hash()
    tmps = [d + ".copiando" for d in dsts]
    for d in dsts:
        os.makedirs(os.path.dirname(d), exist_ok=True)
    salidas = [open(t, "wb") for t in tmps]
    try:
        with open(src, "rb") as f:
            while True:
                if CANCELAR.is_set():
                    raise Cancelado()
                d = f.read(BLOQUE)
                if not d:
                    break
                h.update(d)
                for s in salidas:
                    s.write(d)
                progreso(len(d), copia=True)
        for s in salidas:
            s.flush()
            os.fsync(s.fileno())
    except BaseException:
        for s in salidas:
            s.close()
        for t in tmps:
            try:
                os.remove(t)
            except OSError:
                pass
        raise
    for s in salidas:
        s.close()
    for t, d in zip(tmps, dsts):
        os.replace(t, d)
        try:
            shutil.copystat(src, d)
        except OSError:
            pass
    return h.hexdigest()


def nombre_volumen(ruta):
    r = ruta.rstrip("/\\")
    return os.path.basename(r) or r or "/"


# ------------------------------------------------------------------ copia en dos etapas
EN_CURSO = ("escaneando", "copiando", "pausado", "reporte")


def raiz_de(ruta):
    """Punto de montaje del disco que contiene la ruta (/Volumes/X, E:\\ o /)."""
    r = os.path.abspath(ruta)
    while not os.path.ismount(r):
        padre = os.path.dirname(r)
        if padre == r:
            break
        r = padre
    return r


def archivo_pendiente():
    return os.path.join(os.path.dirname(CONFIG), "copia_pendiente.json")


def guardar_pendiente(datos):
    try:
        os.makedirs(os.path.dirname(archivo_pendiente()), exist_ok=True)
        with open(archivo_pendiente(), "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False)
    except OSError:
        log.exception("No se pudo guardar la copia pendiente")


def leer_pendiente():
    try:
        with open(archivo_pendiente(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def borrar_pendiente():
    try:
        os.remove(archivo_pendiente())
    except OSError:
        pass


def esperar_discos(raices, cuales):
    """Pausa la copia hasta que vuelvan los discos desconectados."""
    nombres = ", ".join(nombre_volumen(r) for r in cuales)
    msg = f"{nombres} se desconectó · copia en pausa. Reconéctalo y sigue sola desde el último archivo verificado."
    log.warning(msg)
    actividad(nombres, "desconectado · en pausa", False)
    notificar(app_info.NOMBRE, f"{nombres} se desconectó. La copia está en pausa.")
    set_e(estado="pausado", pausa=msg)
    while True:
        if CANCELAR.is_set():
            raise Cancelado()
        if all(os.path.isdir(r) for r in raices):
            time.sleep(3)  # que el sistema termine de montarlo
            if all(os.path.isdir(r) for r in raices):
                break
        time.sleep(1.5)
    actividad(nombres, "volvió · sigo copiando", True)
    set_e(estado="copiando", pausa="")


def con_pausa(raices, accion, al_reintentar):
    """Ejecuta accion(); si falla porque un disco desapareció, espera y la repite."""
    while True:
        try:
            return accion()
        except (Cancelado, KeyboardInterrupt):
            raise
        except OSError:
            caidos = [r for r in raices if not os.path.isdir(r)]
            if not caidos:
                raise
            al_reintentar()
            esperar_discos(raices, caidos)


def c4_id(datos):
    """Identificador C4 (SMPTE ST 2114) que usa la cadena de ASC MHL."""
    n = int.from_bytes(hashlib.sha512(datos).digest(), "big")
    alfa = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    t = ""
    while n:
        n, r = divmod(n, 58)
        t = alfa[r] + t
    return "c4" + t.rjust(88, "1")


def escribir_mhl(base, filas, algoritmo):
    """Agrega una generación ASC MHL v2 en base/ascmhl con los archivos verificados de esta tarjeta."""
    from xml.sax.saxutils import escape, quoteattr
    carpeta = os.path.join(base, "ascmhl")
    os.makedirs(carpeta, exist_ok=True)
    previas = sorted(f for f in os.listdir(carpeta) if f.endswith(".mhl"))
    ya = set()
    for f in previas:
        try:
            with open(os.path.join(carpeta, f), encoding="utf-8") as fh:
                ya |= set(re.findall(r"<path[^>]*>([^<]*)</path>", fh.read()))
        except OSError:
            pass
    ahora = datetime.now().astimezone()
    fecha = ahora.isoformat(timespec="seconds")
    gen = len(previas) + 1
    from datetime import timezone
    nombre = f"{gen:04d}_{os.path.basename(os.path.normpath(base))}_{ahora.astimezone(timezone.utc).strftime('%Y-%m-%d_%H%M%S')}Z.mhl"
    filas_xml = []
    for rel, tam, ck in filas:
        rel_mhl = rel.replace(os.sep, "/")
        ruta = os.path.join(base, rel)
        try:
            mod = datetime.fromtimestamp(os.path.getmtime(ruta)).astimezone().isoformat(timespec="seconds")
        except OSError:
            mod = fecha
        accion = "verified" if escape(rel_mhl) in ya else "original"
        filas_xml.append(f'    <hash>\n      <path size="{tam}" lastmodificationdate="{mod}">{escape(rel_mhl)}</path>\n'
                         f'      <{algoritmo} action="{accion}" hashdate="{fecha}">{ck}</{algoritmo}>\n    </hash>')
    ignorar = [".DS_Store", "ascmhl", "ascmhl/", "_reporte_*.csv", "_checksums_*", "*.copiando"]
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<hashlist version="2.0" xmlns="urn:ASC:MHL:v2.0">\n'
           '  <creatorinfo>\n'
           f'    <creationdate>{fecha}</creationdate>\n'
           f'    <hostname>{escape(platform.node() or "Clonex")}</hostname>\n'
           f'    <tool version={quoteattr(app_info.VERSION)}>{escape(app_info.NOMBRE)}</tool>\n'
           '  </creatorinfo>\n  <processinfo>\n    <process>transfer</process>\n    <ignore>\n'
           + "".join(f"      <pattern>{escape(x)}</pattern>\n" for x in ignorar) +
           '    </ignore>\n  </processinfo>\n  <hashes>\n' + "\n".join(filas_xml) + '\n  </hashes>\n</hashlist>\n')
    datos = xml.encode("utf-8")
    with open(os.path.join(carpeta, nombre), "wb") as f:
        f.write(datos)
    # cadena: ascmhl_chain.xml con el C4 de cada generación
    entradas = []
    for k, f in enumerate(previas + [nombre], 1):
        with open(os.path.join(carpeta, f), "rb") as fh:
            entradas.append(f'  <hashlist sequencenr="{k}">\n    <path>{escape(f)}</path>\n    <c4>{c4_id(fh.read())}</c4>\n  </hashlist>')
    with open(os.path.join(carpeta, "ascmhl_chain.xml"), "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<ascmhldirectory xmlns="urn:ASC:MHL:DIRECTORY:v2.0">\n'
                + "\n".join(entradas) + "\n</ascmhldirectory>\n")
    return os.path.join(carpeta, nombre)


def trabajo(origenes, destinos, verificar, subcarpeta, hacer_pdf, rutas=None, proyecto=None, algoritmo="md5", mhl=False):
    try:
        CANCELAR.clear()
        if algoritmo not in NOMBRE_HASH or (algoritmo == "xxh64" and not hay_xxhash()):
            algoritmo = "md5"
        HASH[0] = algoritmo
        ACTIVIDAD.clear()
        origenes = [os.path.abspath(o.rstrip("/") or "/") for o in origenes]
        destinos = [os.path.abspath(d.rstrip("/") or "/") for d in destinos]
        for o in origenes:
            if not os.path.isdir(o):
                raise ValueError(f"El origen no está conectado: {o}")
            if o == "/":
                raise ValueError("No se puede usar el disco del sistema completo como origen.")
            for d in destinos:
                if os.path.commonpath([o, d]) == o:
                    raise ValueError(f"El destino no puede estar dentro del origen:\n{d}")
                if o == d:
                    raise ValueError(f"Un disco no puede ser origen y destino a la vez:\n{o}")
        for d in destinos:
            if not os.path.isdir(raiz_de(d)):
                raise ValueError(f"El destino no está conectado: {d}")

        # Dos etapas: con proyecto y más de un disco, la Copia 1 (SSD) primero y de ahí los respaldos
        etapas = bool(proyecto and rutas and len(destinos) > 1)
        d1 = [0] if etapas else list(range(len(destinos)))
        d2 = list(range(1, len(destinos))) if etapas else []
        guardar_pendiente({"origenes": origenes, "destinos": destinos, "verificar": verificar, "subcarpeta": subcarpeta,
                           "pdf": hacer_pdf, "rutas": rutas, "proyecto": proyecto,
                           "algoritmo": algoritmo, "mhl": mhl,
                           "fecha": datetime.now().isoformat(timespec="seconds")})

        nombres, usados = [], {}
        for o in origenes:
            n = nombre_volumen(o)
            usados[n] = usados.get(n, 0) + 1
            nombres.append(n if usados[n] == 1 else f"{n}_{usados[n]}")

        info_o = [{"nombre": n, "ruta": o, "archivos": 0, "bytes": 0, "hecho": 0, "trabajo": 0, "estado": "escaneando"}
                  for n, o in zip(nombres, origenes)]
        info_d = [{"nombre": nombre_volumen(d), "ruta": d, "etapa": (2 if j in d2 else 1)} for j, d in enumerate(destinos)]
        e1 = {"estado": "espera", "hecho": 0, "total": 0}
        e2 = {"estado": "espera" if etapas else "no", "hecho": 0, "total": 0}
        set_e(estado="escaneando", mensaje="Escaneando orígenes…", errores=[], reportes=[], pdfs=[], archivo="",
              trabajo_hecho=0, copiado=0, archivos_hechos=0, velocidad=0, restante=0, duracion=0, pausa="",
              origenes=info_o, destinos=info_d, actividad=[], verificar=verificar, etapas=etapas, etapa=1,
              algoritmo=algoritmo, mhl=mhl, miniaturas=[],
              e1=dict(e1), e2=dict(e2))

        listas = []
        for i, o in enumerate(origenes):
            arch = listar(o)
            tam = {r: os.path.getsize(os.path.join(o, r)) for r in arch}
            listas.append((arch, tam))
            tb_i = sum(tam.values())
            info_o[i].update(archivos=len(arch), bytes=tb_i, trabajo=tb_i * (1 + (len(d1) if verificar else 0)),
                             estado="espera")
            set_e(origenes=[dict(x) for x in info_o])
        tb = sum(x["bytes"] for x in info_o)
        ta = sum(x["archivos"] for x in info_o)
        e1["total"] = tb * (1 + (len(d1) if verificar else 0))
        e2["total"] = tb * (1 + (len(d2) if verificar else 0)) if etapas else 0
        trabajo_total = e1["total"] + e2["total"]

        for d, inf in zip(destinos, info_d):
            os.makedirs(d, exist_ok=True)
            u = shutil.disk_usage(d)
            inf.update(libre=u.free, total=u.total)
            if u.free < tb:
                raise ValueError(f"No hay espacio en {inf['nombre']}\nLibre: {legible(u.free)} · Necesario: {legible(tb)}")

        if rutas:
            bases = [[os.path.join(d, *rutas[i]["ruta_rel"].split("/")) for d in destinos] for i in range(len(origenes))]
        else:
            bases = [[os.path.join(d, nombres[i]) if subcarpeta else d for d in destinos] for i in range(len(origenes))]
        raices_d = [raiz_de(d) for d in destinos]

        inicio = time.time()
        e1["estado"] = "act"
        set_e(estado="copiando", mensaje="", total_archivos=ta, total_bytes=tb, trabajo_total=trabajo_total,
              destinos=[dict(x) for x in info_d], e1=dict(e1))
        hechos = [0, 0]            # trabajo, bytes copiados
        archivo_actual = [0]       # trabajo contado del archivo en curso (se descuenta si se reintenta)
        etapa_actual = [e1]
        actual = [0]

        def prog(n, copia=False):
            hechos[0] += n
            archivo_actual[0] += n
            etapa_actual[0]["hecho"] += n
            if copia and etapa_actual[0] is e1:   # "copiado" = lo leído de las tarjetas
                hechos[1] += n
            if etapa_actual[0] is e1:
                info_o[actual[0]]["hecho"] += n
            t = time.time() - inicio
            vel = hechos[0] / t if t > 0 else 0
            rest = (trabajo_total - hechos[0]) / vel if vel > 0 else 0
            set_e(trabajo_hecho=hechos[0], copiado=hechos[1], velocidad=vel, restante=rest,
                  origenes=[dict(x) for x in info_o], e1=dict(e1), e2=dict(e2))

        def deshacer_archivo():
            n = archivo_actual[0]
            hechos[0] -= n
            etapa_actual[0]["hecho"] -= n
            if etapa_actual[0] is e1:
                info_o[actual[0]]["hecho"] -= n
            archivo_actual[0] = 0

        def procesar(src, dsts, idx, ck_esperado, raices):
            """Copia src a los destinos idx y verifica. Devuelve (checksum, {idx: estado})."""
            # Nunca escribir si un disco no está montado: en Mac se crearía la carpeta en el disco interno
            if any(not os.path.isdir(r) for r in raices):
                raise OSError(errno.ENOENT, "disco desconectado")
            est = {j: "" for j in idx}
            pend = []
            for j in idx:
                dst = dsts[j]
                if (os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(src)
                        and abs(os.path.getmtime(dst) - os.path.getmtime(src)) < 2):
                    est[j] = "YA EXISTIA"
                else:
                    pend.append(j)
            tam = os.path.getsize(src)
            ck = ""
            if pend:
                ck = copiar(src, [dsts[j] for j in pend], prog)
                for j in pend:
                    est[j] = "COPIADO"
            else:
                prog(tam, copia=True)
            if verificar or ck_esperado:
                if not ck:
                    ck = hash_archivo(src, lambda n: None)
                if ck_esperado and ck != ck_esperado:
                    raise ValueError("el archivo en la Copia 1 ya no coincide con el de la tarjeta")
                for j in idx:
                    if not verificar:
                        continue
                    if hash_archivo(dsts[j], prog) == ck:
                        est[j] += " OK"
                    else:
                        est[j] = "ERROR DE CHECKSUM"
            return ck, est

        errores, n_hechos = [], 0
        resultados = [dict() for _ in origenes]   # rel -> [tam, ck, [estado por destino]]

        def correr_etapa(num, idx, fuente_de):
            nonlocal n_hechos
            for i, o in enumerate(origenes):
                actual[0] = i
                arch, tamanos = listas[i]
                fuente = fuente_de(i)
                if num == 1:
                    info_o[i]["estado"] = "copiando"
                set_e(origenes=[dict(x) for x in info_o], etapa=num)
                raices = [raiz_de(fuente)] + [raices_d[j] for j in idx]
                for rel in arch:
                    src = os.path.join(fuente, rel)
                    dsts = [os.path.join(b, rel) for b in bases[i]]
                    fila = resultados[i].setdefault(rel, [tamanos[rel], "", [""] * len(destinos)])
                    etiqueta = f"{nombres[i]}/{rel}"
                    set_e(archivo=(f"Etapa 2 · " if num == 2 else "") + etiqueta, archivos_hechos=n_hechos)
                    actividad(os.path.basename(rel), "respaldando" if num == 2 else "copiando")
                    archivo_actual[0] = 0
                    try:
                        ck, est = con_pausa(raices, lambda: procesar(src, dsts, idx, fila[1] if num == 2 else "", raices),
                                            deshacer_archivo)
                        fila[1] = ck or fila[1]
                        for j, s in est.items():
                            fila[2][j] = s
                            if "ERROR" in s:
                                errores.append(f"{etiqueta} → {info_d[j]['nombre']}: checksum no coincide")
                                log.error(errores[-1])
                    except Cancelado:
                        raise
                    except Exception as ex:  # noqa: BLE001
                        errores.append(f"{etiqueta}: {ex}")
                        log.exception(errores[-1])
                        for j in idx:
                            if "OK" not in fila[2][j]:
                                fila[2][j] = f"ERROR: {ex}"
                    bien = not any("ERROR" in fila[2][j] for j in idx)
                    if ACTIVIDAD:
                        ACTIVIDAD.popleft()
                    hecho_txt = (f"{len(idx)}/{len(idx)} verificado" if verificar else "copiado")
                    actividad(os.path.basename(rel), ((f"respaldo {hecho_txt}" if num == 2 else hecho_txt) if bien else "ERROR"),
                              bien)
                    if num == 1 and bien and os.path.splitext(rel)[1].lower() in VIDEO_MINI:
                        clave = f"{nombres[i]}/{rel}"
                        with LOCK:
                            E.setdefault("miniaturas", []).append({"clave": clave, "clip": os.path.basename(rel),
                                                                   "tarjeta": nombres[i], "url": None, "lista": False})
                        MINI_COLA.put((dsts[d1[0]], origenes[i], clave))
                    if num == len([1] + ([2] if etapas else [])):
                        n_hechos += 1
                    set_e(errores=list(errores), archivos_hechos=n_hechos)
                if num == 1:
                    info_o[i]["estado"] = "ok" if not any(e.startswith(nombres[i] + "/") for e in errores) else "error"
                    info_o[i]["hecho"] = info_o[i]["trabajo"]
                    set_e(origenes=[dict(x) for x in info_o])

        # ---- Etapa 1: tarjeta → Copia 1 (o a todos los destinos si no hay etapas)
        correr_etapa(1, d1, lambda i: origenes[i])
        err1 = len(errores)
        e1.update(estado="error" if err1 else "ok", hecho=e1["total"])
        set_e(e1=dict(e1))

        # ---- Etapa 2: Copia 1 → respaldos, solo si la Etapa 1 salió limpia
        if etapas:
            if err1:
                e2["estado"] = "pausa"
                actividad("Etapa 2", "en pausa: la Etapa 1 tuvo errores", False)
            else:
                e2["estado"] = "act"
                etapa_actual[0] = e2
                set_e(e2=dict(e2), etapa=2)
                actividad("Etapa 2", "Copia 1 → respaldos", None)
                correr_etapa(2, d2, lambda i: bases[i][0])
                e2.update(estado="error" if len(errores) > err1 else "ok", hecho=e2["total"])
            set_e(e2=dict(e2))

        dur = time.time() - inicio
        sello = datetime.now().strftime("%Y%m%d_%H%M%S")
        fecha = datetime.now().strftime("%d/%m/%Y %H:%M")
        set_e(archivo="", mensaje="Escribiendo reportes…", duracion=dur, restante=0)
        hechos_d = d1 + (d2 if e2["estado"] in ("ok", "error") else [])

        # CSV + MD5 por origen en cada destino que recibió la copia
        reportes, por_origen = [], []
        for i, o in enumerate(origenes):
            arch, tamanos = listas[i]
            filas = [(rel, *resultados[i].get(rel, [tamanos[rel], "", [""] * len(destinos)])) for rel in arch]
            por_origen.append({"nombre": nombres[i], "ruta": o, "bases": bases[i], "archivos": [(r, tamanos[r]) for r in arch],
                               "resultados": [(rel, t, ck, est) for rel, t, ck, est in filas]})
            for j in hechos_d:
                b = bases[i][j]
                if not os.path.isdir(raices_d[j]):
                    actividad(info_d[j]["nombre"], "desconectado: sin reporte CSV", False)
                    continue
                try:
                    os.makedirs(b, exist_ok=True)
                    rp = os.path.join(b, f"_reporte_{nombres[i]}_{sello}.csv")
                    with open(rp, "w", newline="", encoding="utf-8") as f:
                        w = csv.writer(f)
                        w.writerow(["archivo", "bytes", algoritmo, "estado"])
                        for rel, t, ck, est in filas:
                            w.writerow([rel, t, ck, est[j]])
                    if verificar:
                        with open(os.path.join(b, f"_checksums_{nombres[i]}_{sello}.{algoritmo}"), "w", encoding="utf-8") as f:
                            for rel, _, ck, _ in filas:
                                f.write(f"{ck}  {rel}\n")
                    reportes.append(rp)
                    buenos = [(rel, t, ck) for rel, t, ck, est in filas if ck and "OK" in est[j]]
                    if mhl and verificar and buenos:
                        escribir_mhl(b, buenos, algoritmo)
                except OSError:
                    log.exception(f"No se pudo escribir el reporte en {b}")
            # lista para formatear: verificada en la Copia 1 y en al menos un respaldo (2 copias completas)
            copias_ok = sum(1 for j in hechos_d if filas and all("OK" in est[j] for _, _, _, est in filas))
            info_o[i].update(copias_ok=copias_ok,
                             formatear=bool(verificar and copias_ok >= 2
                                            and not any(e.startswith(nombres[i] + "/") for e in errores)))
            if info_o[i]["formatear"]:
                actividad(nombres[i], "✓ lista para formatear", True)
        set_e(origenes=[dict(x) for x in info_o])

        # metadata de cada clip, leída de la Copia 1 (ALE, XML de Sony, cabeceras de audio, ffprobe)
        metas = []
        for i, po in enumerate(por_origen):
            set_e(mensaje=f"Leyendo metadata · {nombres[i]}…")
            try:
                import medios
                metas.append(medios.metadatos_tarjeta(bases[i][hechos_d[0]], [r for r, _ in po["archivos"]]))
            except Exception:  # noqa: BLE001
                log.exception(f"No se pudo leer la metadata de {nombres[i]}")
                metas.append({})

        pdfs = []
        if hacer_pdf:
            set_e(estado="reporte", mensaje="Generando reporte PDF…")
            try:
                import reporte
                for j in hechos_d:
                    try:
                        info_d[j]["libre"] = shutil.disk_usage(destinos[j]).free
                    except OSError:
                        pass
                datos = {
                    "fecha": fecha, "verificar": verificar, "algoritmo": NOMBRE_HASH[algoritmo], "errores": errores, "duracion": dur,
                    "velocidad": tb / dur if dur > 0 else 0, "total_archivos": ta, "total_bytes": tb,
                    "destinos": [info_d[j] for j in hechos_d],
                    "origenes": [{"nombre": p["nombre"], "ruta": p["ruta"], "archivos": p["archivos"],
                                  "resultados": [(r, t, ck, [est[j] for j in hechos_d]) for r, t, ck, est in p["resultados"]],
                                  "base_medios": p["bases"][hechos_d[0]], "meta": metas[k]}
                                 for k, p in enumerate(por_origen)],
                }
                salidas = []
                for j in hechos_d:
                    d = destinos[j]
                    if not os.path.isdir(raices_d[j]):
                        continue
                    if proyecto:
                        carp = os.path.join(d, proyecto["nombre"], "REPORTES")
                        os.makedirs(carp, exist_ok=True)
                        salidas.append(os.path.join(carp, f"_Reporte_{proyecto.get('dia_txt', 'DIA')}_{sello}.pdf"))
                    else:
                        salidas.append(os.path.join(d, f"_Reporte_copia_{sello}.pdf"))
                pdfs = reporte.generar_pdf(datos, salidas, lambda t: set_e(mensaje=t))
            except Exception as ex:  # noqa: BLE001
                log.exception(f"No se pudo crear el PDF: {ex}")
                actividad("Reporte PDF", "no se pudo crear", False)

        if proyecto and rutas:
            try:
                reg = leer_registro(proyecto["nombre"])
                ahora = datetime.now().isoformat(timespec="seconds")
                for i, po in enumerate(por_origen):
                    m = rutas[i]
                    reg["copias"] = [c for c in reg["copias"] if c.get("ruta_rel") != m["ruta_rel"]]
                    reg["copias"].append({
                        "fecha": ahora, "dia": int(proyecto.get("dia", 0)), "apartado": m.get("apartado"),
                        "carpeta": m.get("carpeta"), "ruta_rel": m["ruta_rel"], "origen": po["nombre"],
                        "marca": m.get("marca", ""), "modelo": m.get("modelo"),
                        "archivos": len(po["archivos"]), "bytes": sum(t for _, t in po["archivos"]),
                        "clips": sum(1 for r, _ in po["archivos"] if os.path.splitext(r)[1].lower() in MEDIOS),
                        "errores": sum(1 for e in errores if e.startswith(po["nombre"] + "/")),
                        "destinos": [info_d[j]["nombre"] for j in hechos_d],
                        "respaldos": e2["estado"], "formatear": info_o[i].get("formatear", False),
                        "algoritmo": algoritmo,
                        "miniaturas": {r: nombre_miniatura(os.path.join(bases[i][hechos_d[0]], r)) for r, _ in po["archivos"]
                                       if os.path.splitext(r)[1].lower() in VIDEO_MINI},
                        "clips_meta": {r: {k: v for k, v in mm.items() if k not in ("fuente",)}
                                       for r, mm in (metas[i] if i < len(metas) else {}).items()}})
                guardar_registro(proyecto["nombre"], reg)
            except Exception:  # noqa: BLE001
                log.exception("No se pudo guardar el registro del proyecto")

        n_resp = len(d2)
        if etapas and err1:
            msg = (f"La Etapa 1 terminó con {err1} error(es). Los respaldos (Etapa 2) no empezaron: "
                   "revisa la actividad y vuelve a intentar. NO formatees las tarjetas.")
        elif errores:
            msg = f"Terminó con {len(errores)} error(es). NO formatees las tarjetas."
        elif etapas:
            msg = (f"Etapas 1 y 2 verificadas con {NOMBRE_HASH[algoritmo]}: {ta} archivos, {legible(tb)} en la Copia 1 y "
                   f"{n_resp} respaldo{'s' if n_resp > 1 else ''}. Tarjetas listas para formatear.")
        elif verificar and len(hechos_d) >= 2:
            msg = (f"Todo verificado con {NOMBRE_HASH[algoritmo]}: {ta} archivos, {legible(tb)} en {len(hechos_d)} discos. "
                   "Tarjetas listas para formatear.")
        elif verificar:
            msg = (f"Verificado con {NOMBRE_HASH[algoritmo]}: {ta} archivos, {legible(tb)}. Hay una sola copia: "
                   "haz un respaldo antes de formatear las tarjetas.")
        else:
            msg = f"Copia completa (sin verificar): {ta} archivos, {legible(tb)}."
        borrar_pendiente()
        set_e(estado="terminado", mensaje=msg, reportes=reportes, pdfs=pdfs, trabajo_hecho=trabajo_total,
              archivos_hechos=ta, archivo="")
        notificar(app_info.NOMBRE, msg)
        log.info(f"Terminado: {msg}")
    except Cancelado:
        log.info("Copia cancelada")
        borrar_pendiente()
        set_e(estado="cancelado", mensaje="Copia cancelada. Si la vuelves a iniciar, retoma donde quedó.", archivo="",
              pausa="")
    except Exception as ex:  # noqa: BLE001
        log.exception("La copia se detuvo por un error")
        set_e(estado="error", mensaje=str(ex), archivo="", pausa="")


# ------------------------------------------------------------------ macOS
VENTANA = [None]


def elegir_carpeta(prompt, varias=False):
    if VENTANA[0] is not None:
        try:
            import webview
            tipo = getattr(webview, "FOLDER_DIALOG", None)
            try:
                tipo = webview.FileDialog.FOLDER
            except AttributeError:
                pass
            log.info(f"Diálogo: {prompt}")
            r = VENTANA[0].create_file_dialog(tipo, directory=app_info.carpeta_discos(), allow_multiple=varias)
            if app_info.ES_WINDOWS:
                return [str(x).rstrip("\\/") + "\\" for x in (r or [])]
            return [str(x).rstrip("/") + "/" for x in (r or [])]
        except Exception:  # noqa: BLE001
            pass
    if sys.platform != "darwin":
        return []
    if varias:
        script = (f'set l to choose folder with prompt "{prompt}" default location "/Volumes" '
                  'with multiple selections allowed\n'
                  'set o to ""\nrepeat with f in l\nset o to o & POSIX path of f & linefeed\nend repeat\nreturn o')
    else:
        script = f'POSIX path of (choose folder with prompt "{prompt}" default location "/Volumes")'
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
        return [x for x in r.stdout.splitlines() if x.strip()]
    except Exception:  # noqa: BLE001
        return []


def notificar(titulo, texto):
    if sys.platform == "darwin":
        t = texto.replace('"', "'")
        subprocess.run(["osascript", "-e", f'display notification "{t}" with title "{titulo}" sound name "Glass"'],
                       capture_output=True)


def _discos_windows():
    import ctypes
    import string
    out = []
    k32 = ctypes.windll.kernel32
    mascara = k32.GetLogicalDrives()
    sistema = (os.environ.get("SystemDrive") or "C:").upper()
    for i, letra in enumerate(string.ascii_uppercase):
        if not mascara & (1 << i):
            continue
        raiz = f"{letra}:\\"
        if f"{letra}:" == sistema or k32.GetDriveTypeW(raiz) not in (2, 3):  # 2 extraíble, 3 fijo
            continue
        nombre = ctypes.create_unicode_buffer(261)
        k32.GetVolumeInformationW(raiz, nombre, 261, None, None, None, None, 0)
        try:
            u = shutil.disk_usage(raiz)
        except OSError:
            continue
        etiqueta = nombre.value or "Disco local"
        out.append({"nombre": f"{etiqueta} ({letra}:)", "ruta": raiz, "libre": u.free, "total": u.total,
                    "usado": u.total - u.free})
    return out


def discos():
    if app_info.ES_WINDOWS:
        try:
            return _discos_windows()
        except Exception:  # noqa: BLE001
            return []
    out = []
    base = "/Volumes"
    if os.path.isdir(base):
        for n in sorted(os.listdir(base)):
            p = os.path.join(base, n)
            if n.startswith(".") or os.path.islink(p) or not os.path.isdir(p):
                continue
            try:
                u = shutil.disk_usage(p)
                out.append({"nombre": n, "ruta": p, "libre": u.free, "total": u.total, "usado": u.total - u.free})
            except OSError:
                pass
    return out


# ------------------------------------------------------------------ miniaturas e íconos
MINI_COLA = queue.Queue()
VIDEO_MINI = {".mxf", ".mov", ".mp4", ".mts", ".avi", ".m4v"}
_ALE = {}
_ICONOS = {}


def dir_miniaturas():
    d = os.path.join(os.path.dirname(CONFIG), "miniaturas")
    os.makedirs(d, exist_ok=True)
    return d


def nombre_miniatura(ruta):
    return hashlib.md5(os.path.abspath(ruta).encode("utf-8")).hexdigest()[:20] + ".jpg"


def _meta_ale(tarjeta, ruta):
    import medios
    if tarjeta not in _ALE:
        ales = {}
        for d, _, fs in os.walk(tarjeta):
            for f in fs:
                if f.lower().endswith(".ale"):
                    ales.update(medios.leer_ale(os.path.join(d, f)))
        _ALE[tarjeta] = ales
    fila = _ALE[tarjeta].get(os.path.splitext(os.path.basename(ruta))[0])
    return medios._arri_desde_ale(fila) if fila else {}


def hacer_miniatura(ruta, tarjeta):
    """Un frame (45 % del clip) en JPG, con prioridad baja para no frenar la copia."""
    ff = app_info.ejecutable("ffmpeg")
    if not ff:
        return None
    nombre = nombre_miniatura(ruta)
    out = os.path.join(dir_miniaturas(), nombre)
    if os.path.exists(out):
        return nombre
    import medios
    m = _meta_ale(tarjeta, ruta) if tarjeta else {}
    dur = m.get("dur") or medios.video_ffprobe(ruta).get("dur") or 2
    vf = "scale=480:-2"
    if "LOG" in str(m.get("gamma", "")).upper():  # LOG-C plano → look aproximado solo para la miniatura
        vf = "eq=contrast=1.38:brightness=-0.04:saturation=1.45:gamma=0.92," + vf
    extra = {}
    if app_info.ES_WINDOWS:
        extra["creationflags"] = 0x00004000 | 0x08000000  # BELOW_NORMAL_PRIORITY, sin ventana
    else:
        extra["preexec_fn"] = lambda: os.nice(10)
    subprocess.run([ff, "-v", "error", "-y", "-ss", f"{dur * 0.45:.2f}", "-i", ruta, "-frames:v", "1",
                    "-vf", vf, "-q:v", "4", out], capture_output=True, timeout=120, **extra)
    return nombre if os.path.exists(out) else None


def _trabajador_miniaturas():
    while True:
        ruta, tarjeta, clave = MINI_COLA.get()
        try:
            nombre = hacer_miniatura(ruta, tarjeta)
        except Exception:  # noqa: BLE001
            log.exception(f"Miniatura de {ruta}")
            nombre = None
        with LOCK:
            for x in E.get("miniaturas", []):
                if x["clave"] == clave:
                    x["url"] = f"/miniatura/{nombre}" if nombre else None
                    x["lista"] = True


def icono_volumen(ruta):
    """Ícono real del disco en macOS (el mismo del Finder), como PNG."""
    if sys.platform != "darwin":
        return None
    if ruta in _ICONOS:
        return _ICONOS[ruta]
    png = None
    try:
        from AppKit import NSBitmapImageRep, NSPNGFileType, NSWorkspace
        img = NSWorkspace.sharedWorkspace().iconForFile_(ruta)
        img.setSize_((128, 128))
        rep = NSBitmapImageRep.imageRepWithData_(img.TIFFRepresentation())
        png = bytes(rep.representationUsingType_properties_(NSPNGFileType, None))
    except Exception:  # noqa: BLE001
        log.exception("Ícono del disco")
    _ICONOS[ruta] = png
    return png


# ------------------------------------------------------------------ proyectos
MEDIOS = {".mxf", ".mov", ".mp4", ".ari", ".r3d", ".braw", ".crm", ".mts", ".wav", ".bwf"}
RE_TARJETA = re.compile(r"^TARJETA_(\d+)$")


def dir_registros():
    d = os.path.join(os.path.dirname(CONFIG), "proyectos")
    os.makedirs(d, exist_ok=True)
    return d


def archivo_registro(nombre):
    seguro = re.sub(r"[^A-Za-z0-9_.-]", "_", str(nombre))[:120] or "PROYECTO"
    return os.path.join(dir_registros(), seguro + ".json")


def leer_registro(nombre):
    try:
        with open(archivo_registro(nombre), encoding="utf-8") as f:
            r = json.load(f)
            r.setdefault("copias", [])
            return r
    except (OSError, ValueError):
        return {"nombre": nombre, "copias": []}


def guardar_registro(nombre, reg):
    tmp = archivo_registro(nombre) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(reg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, archivo_registro(nombre))


def portadas(cs, n=3):
    """Hasta n miniaturas repartidas entre las tarjetas del proyecto (la más reciente primero)."""
    listas = [[m for m in sorted((c.get("miniaturas") or {}).values())
               if os.path.exists(os.path.join(dir_miniaturas(), m))] for c in reversed(cs)]
    out, k = [], 0
    while len(out) < n and any(k < len(l) for l in listas):
        out += [l[k] for l in listas if k < len(l)]
        k += 1
    return [f"/miniatura/{m}" for m in out[:n]]


def stats_proyectos():
    out = {}
    for f in os.listdir(dir_registros()):
        if not f.endswith(".json"):
            continue
        try:
            with open(os.path.join(dir_registros(), f), encoding="utf-8") as fh:
                reg = json.load(fh)
        except (OSError, ValueError):
            continue
        cs = reg.get("copias", [])
        if not cs:
            continue
        out[reg.get("nombre", f[:-5])] = {
            "tarjetas": len(cs), "bytes": sum(c.get("bytes", 0) for c in cs), "clips": sum(c.get("clips", 0) for c in cs),
            "errores": sum(c.get("errores", 0) for c in cs), "dia": max(c.get("dia", 0) for c in cs) + 1,
            "ultima": max(c.get("fecha", "") for c in cs),
            "portadas": portadas(cs)}
    return out


def muestra_tarjeta(origen):
    """Primer archivo, uno del medio y el último: sirven para reconocer una tarjeta ya copiada."""
    arch = listar(origen)
    elegidos = list(dict.fromkeys([arch[0], arch[len(arch) // 2], arch[-1]])) if arch else []
    return [(r, os.path.getsize(os.path.join(origen, r))) for r in elegidos], arch


def es_misma_tarjeta(carpeta, muestra):
    """La carpeta ya tiene los primeros archivos de esta tarjeta (copia retomada)."""
    return bool(muestra) and all(os.path.isfile(os.path.join(carpeta, r)) and os.path.getsize(os.path.join(carpeta, r)) == t
                                 for r, t in muestra)


def detectar_tarjeta(data):
    import camaras
    ruta = str(data.get("ruta", ""))
    proy = data.get("proyecto") or {}
    dia = int(data.get("dia", 0) or 0)
    destinos = [d for d in data.get("destinos", []) if os.path.isdir(d)]
    ocupadas = set(data.get("ocupadas", []))
    if not os.path.isdir(ruta):
        return {"error": "La tarjeta no está disponible"}
    det = camaras.detectar(ruta)
    aps = proy.get("apartados", [])
    det["opciones"] = [a["nombre"] for a in aps]
    forzado = data.get("apartado")
    idx = camaras.elegir_apartado(det, aps)
    if forzado in det["opciones"]:
        ap, det["duda"] = forzado, False
    elif len(idx) == 1:
        ap = aps[idx[0]]["nombre"]
        det["duda"] = det["confianza"] == "baja"
    else:
        ap, det["duda"] = None, True
        if len(idx) > 1:
            det["motivo"] = f"{det['marca']} puede ir en " + " o ".join(aps[i]["nombre"] for i in idx)
        elif det["marca"] and aps:
            det["motivo"] = f"{det['marca']}{' ' + det['modelo'] if det.get('modelo') else ''} no está en ningún apartado"
    det["apartado"] = ap
    if not ap or not proy.get("nombre"):
        return det
    muestra, _ = muestra_tarjeta(ruta)
    padre = camaras.ruta_tarjeta(proy, ap, dia, "").rstrip("/")
    existentes = set()
    for d in destinos:
        try:
            existentes |= {n for n in os.listdir(os.path.join(d, *padre.split("/")))
                           if os.path.isdir(os.path.join(d, *padre.split("/"), n))}
        except OSError:
            pass
    # ¿ya está copiada (o a medias) en alguna carpeta de este día?
    for n in sorted(existentes):
        if any(es_misma_tarjeta(os.path.join(d, *padre.split("/"), n), muestra) for d in destinos):
            det.update(carpeta=n, ruta_rel=f"{padre}/{n}", ya_existe=True)
            return det
    usados = existentes | {o.rsplit("/", 1)[-1] for o in ocupadas if o.startswith(padre + "/")}
    if det["marca"] in ("ARRI", "RED") and not det.get("rollo"):
        det["rollo"] = re.sub(r"[^A-Za-z0-9_-]", "_", os.path.basename(os.path.normpath(ruta))).upper() or None
    if det.get("rollo") and det["marca"] in ("ARRI", "RED"):
        carpeta, k = det["rollo"], 2
        while carpeta in usados:
            carpeta, k = f"{det['rollo']}_{k}", k + 1
    else:
        nums = [int(m.group(1)) for m in (RE_TARJETA.match(n) for n in usados) if m]
        carpeta = f"TARJETA_{(max(nums) if nums else 0) + 1:02d}"
    det.update(carpeta=carpeta, ruta_rel=f"{padre}/{carpeta}", ya_existe=False)
    return det


def crear_carpetas(rutas_discos, carpetas):
    """Crea la estructura del proyecto en cada disco elegido. Solo en discos conectados y rutas relativas limpias."""
    validos = {os.path.normpath(d["ruta"]) for d in discos()}
    limpias = []
    for c in carpetas:
        partes = [p for p in str(c).replace("\\", "/").split("/") if p]
        if partes and all(p not in (".", "..") and ":" not in p for p in partes):
            limpias.append(os.path.join(*partes))
    hechos, errores = [], []
    for raiz in rutas_discos:
        raiz = os.path.normpath(str(raiz))
        if raiz not in validos:
            errores.append(f"{nombre_volumen(raiz)}: no está conectado")
            continue
        try:
            for c in limpias:
                os.makedirs(os.path.join(raiz, c), exist_ok=True)
            hechos.append(nombre_volumen(raiz))
            log.info(f"Estructura creada en {raiz}: {len(limpias)} carpetas")
        except OSError as e:
            errores.append(f"{nombre_volumen(raiz)}: {e.strerror or e}")
            log.exception(f"No se pudo crear la estructura en {raiz}")
    return {"ok": not errores, "discos": hechos, "errores": errores, "carpetas": len(limpias)}


def leer_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return {}


def guardar_config(c):
    try:
        os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
        actual = leer_config()
        actual.update(c)
        with open(CONFIG, "w", encoding="utf-8") as f:
            json.dump(actual, f)
    except OSError:
        pass


# ------------------------------------------------------------------ servidor
def html():
    with open(os.path.join(AQUI, "ui.html"), encoding="utf-8") as f:
        return f.read().replace("{{NOMBRE}}", app_info.NOMBRE)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _binario(self, datos, tipo):
        self.send_response(200)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(datos)))
        self.send_header("Cache-Control", "max-age=3600")
        self.end_headers()
        self.wfile.write(datos)

    def _json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        ULTIMO_PING[0] = time.time()
        if self.path == "/":
            b = html().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif self.path == "/estado":
            with LOCK:
                e = dict(E)
            e["xxhash"] = hay_xxhash()
            if e["estado"] not in EN_CURSO:
                p = leer_pendiente()
                if p:
                    e["pendiente"] = {"fecha": p.get("fecha", ""), "proyecto": (p.get("proyecto") or {}).get("nombre"),
                                      "dia_txt": (p.get("proyecto") or {}).get("dia_txt"),
                                      "origenes": [{"nombre": nombre_volumen(o), "ruta": o, "conectado": os.path.isdir(o)}
                                                   for o in p.get("origenes", [])],
                                      "destinos": [{"nombre": nombre_volumen(d), "ruta": d, "conectado": os.path.isdir(raiz_de(d))}
                                                   for d in p.get("destinos", [])]}
            self._json(e)
        elif self.path == "/proyectos_stats":
            self._json(stats_proyectos())
        elif self.path.startswith("/registro?"):
            q = parse_qs(urlparse(self.path).query)
            self._json(leer_registro((q.get("nombre") or [""])[0]))
        elif self.path.startswith("/miniatura/") or self.path.startswith("/img/"):
            nombre = os.path.basename(urlparse(self.path).path)
            carpeta = dir_miniaturas() if self.path.startswith("/miniatura/") else os.path.join(AQUI, "img")
            ruta = os.path.join(carpeta, nombre)
            if re.fullmatch(r"[\w.-]+\.(jpg|png)", nombre) and os.path.isfile(ruta):
                with open(ruta, "rb") as f:
                    self._binario(f.read(), "image/jpeg" if nombre.endswith(".jpg") else "image/png")
            else:
                self._json({}, 404)
        elif self.path.startswith("/icono?"):
            ruta = (parse_qs(urlparse(self.path).query).get("r") or [""])[0]
            png = icono_volumen(ruta) if ruta and os.path.isdir(ruta) else None
            if png:
                self._binario(png, "image/png")
            else:
                self._json({}, 404)
        elif self.path == "/discos":
            self._json(discos())
        elif self.path == "/config":
            self._json(leer_config())
        elif self.path.startswith("/fuentes/"):
            nombre = os.path.basename(self.path)
            ruta = os.path.join(AQUI, "fuentes", nombre)
            if nombre.endswith(".woff2") and os.path.isfile(ruta):
                with open(ruta, "rb") as f:
                    b = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "font/woff2")
                self.send_header("Content-Length", str(len(b)))
                self.send_header("Cache-Control", "max-age=86400")
                self.end_headers()
                self.wfile.write(b)
            else:
                self._json({}, 404)
        else:
            self._json({}, 404)

    def do_POST(self):
        ULTIMO_PING[0] = time.time()
        n = int(self.headers.get("Content-Length", 0))
        data = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/elegir":
            rutas = elegir_carpeta(data.get("prompt", "Elige una carpeta"), data.get("varias", False))
            self._json({"rutas": rutas})
        elif self.path == "/detectar":
            try:
                self._json(detectar_tarjeta(data))
            except Exception as ex:  # noqa: BLE001
                log.exception("Detección de cámara")
                self._json({"error": str(ex)})
        elif self.path == "/crear_carpetas":
            self._json(crear_carpetas(data.get("discos", []), data.get("carpetas", [])))
        elif self.path == "/info":
            out = []
            for r in data.get("rutas", []):
                try:
                    u = shutil.disk_usage(r)
                    out.append({"ruta": r, "nombre": nombre_volumen(r), "libre": u.free, "total": u.total})
                except OSError:
                    out.append({"ruta": r, "nombre": nombre_volumen(r), "libre": 0, "total": 0})
            self._json(out)
        elif self.path == "/iniciar":
            if E["estado"] in EN_CURSO:
                return self._json({"ok": False, "error": "Ya hay una copia en curso"})
            os_ = [o.strip() for o in data.get("origenes", []) if o.strip()]
            ds = [d.strip() for d in data.get("destinos", []) if d.strip()]
            if not os_ or not ds:
                return self._json({"ok": False, "error": "Elige al menos un origen y un destino"})
            log.info(f"Iniciar copia · orígenes: {os_} · destinos: {ds} · verificar: {data.get('verificar', True)} "
                     f"· PDF: {data.get('pdf', True)}")
            rutas = data.get("rutas") or None
            if rutas and (len(rutas) != len(os_) or any(".." in str(r.get("ruta_rel", "")).split("/") or
                                                         not r.get("ruta_rel") for r in rutas)):
                return self._json({"ok": False, "error": "Las carpetas del proyecto no son válidas"})
            set_e(estado="escaneando", mensaje="Preparando…")
            threading.Thread(target=trabajo, args=(os_, ds, data.get("verificar", True), data.get("subcarpeta", True),
                                                   data.get("pdf", True), rutas, data.get("proyecto") or None,
                                                   data.get("algoritmo", "md5"), bool(data.get("mhl", False))),
                             daemon=True).start()
            self._json({"ok": True})
        elif self.path == "/retomar":
            p = leer_pendiente()
            if E["estado"] in EN_CURSO:
                return self._json({"ok": False, "error": "Ya hay una copia en curso"})
            if not p:
                return self._json({"ok": False, "error": "No hay ninguna copia para retomar"})
            faltan = [nombre_volumen(o) for o in p["origenes"] if not os.path.isdir(o)]
            faltan += [nombre_volumen(d) for d in p["destinos"] if not os.path.isdir(raiz_de(d))]
            if faltan:
                return self._json({"ok": False, "error": "Conecta primero: " + ", ".join(faltan)})
            log.info(f"Retomar copia interrumpida del {p.get('fecha')}")
            set_e(estado="escaneando", mensaje="Retomando…")
            threading.Thread(target=trabajo, args=(p["origenes"], p["destinos"], p.get("verificar", True),
                                                   p.get("subcarpeta", True), p.get("pdf", True), p.get("rutas"),
                                                   p.get("proyecto"), p.get("algoritmo", "md5"), bool(p.get("mhl"))),
                             daemon=True).start()
            self._json({"ok": True, "proyecto": (p.get("proyecto") or {}).get("nombre"),
                        "dia": (p.get("proyecto") or {}).get("dia")})
        elif self.path == "/descartar_pendiente":
            if E["estado"] not in EN_CURSO:
                borrar_pendiente()
            self._json({"ok": True})
        elif self.path == "/reiniciar":
            if E["estado"] not in EN_CURSO:
                set_e(estado="listo", mensaje="", origenes=[], destinos=[], errores=[], actividad=[], pdfs=[],
                      reportes=[], trabajo_hecho=0, trabajo_total=0, archivos_hechos=0, total_archivos=0)
            self._json({"ok": True})
        elif self.path == "/cancelar":
            CANCELAR.set()
            self._json({"ok": True})
        elif self.path == "/config":
            guardar_config(data)
            self._json({"ok": True})
        elif self.path == "/abrir":
            p = data.get("ruta", "")
            if os.path.exists(p):
                if app_info.ES_MAC:
                    subprocess.run(["open", "-R", p] if data.get("mostrar") else ["open", p])
                elif app_info.ES_WINDOWS:
                    if data.get("mostrar"):
                        subprocess.run(["explorer", "/select,", os.path.normpath(p)])
                    else:
                        os.startfile(p)  # noqa: S606
            self._json({"ok": True})
        elif self.path == "/salir":
            self._json({"ok": True})
            threading.Thread(target=lambda: (time.sleep(0.3), os._exit(0)), daemon=True).start()
        else:
            self._json({}, 404)


def vigilante():
    while True:
        time.sleep(10)
        ocupado = E["estado"] in EN_CURSO
        if not ocupado and time.time() - ULTIMO_PING[0] > 45:
            os._exit(0)


def traer_config_anterior():
    """Primera vez como Clonex: copia la configuración de la 2.0 (tema, últimas carpetas)."""
    vieja = os.path.join(app_info.DATOS_ANTERIOR, "config.json")
    if not os.path.exists(CONFIG) and os.path.exists(vieja):
        try:
            os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
            shutil.copy2(vieja, CONFIG)
            log.info(f"Configuración traída de {vieja}")
        except OSError:
            log.exception("No se pudo traer la configuración anterior")


def main():
    registro.configurar()
    threading.Thread(target=_trabajador_miniaturas, daemon=True).start()
    traer_config_anterior()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    if sys.platform == "darwin":
        try:
            subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
        except Exception:  # noqa: BLE001
            pass
    elif app_info.ES_WINDOWS:
        try:  # evita que Windows se suspenda mientras la app está abierta
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
        except Exception:  # noqa: BLE001
            pass
    log.info(f"Servidor local en {url}")
    print(url, flush=True)
    if "--sin-navegador" in sys.argv:
        threading.Thread(target=vigilante, daemon=True).start()
        srv.serve_forever()
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if abrir_ventana_nativa(url):
        os._exit(0)
    threading.Thread(target=vigilante, daemon=True).start()
    if not abrir_ventana_chromium(url):
        webbrowser.open(url)
    while True:
        time.sleep(3600)


def abrir_ventana_nativa(url):
    try:
        import webview
    except Exception:  # noqa: BLE001
        return False
    icono = app_info.ruta_icono()
    if app_info.ES_MAC and not app_info.EMPAQUETADA:  # empaquetada, el .app ya trae nombre e ícono
        try:
            from Foundation import NSBundle
            info = NSBundle.mainBundle().localizedInfoDictionary() or NSBundle.mainBundle().infoDictionary()
            info["CFBundleName"] = app_info.NOMBRE
            from AppKit import NSApplication, NSImage
            img = NSImage.alloc().initWithContentsOfFile_(icono) if icono else None
            if img:
                NSApplication.sharedApplication().setApplicationIconImage_(img)
        except Exception:  # noqa: BLE001
            pass
    try:
        tema = leer_config().get("tema", "oscuro")
        VENTANA[0] = webview.create_window(app_info.NOMBRE, url, width=1240, height=900, min_size=(1000, 760),
                                           background_color="#F4F6FA" if tema == "claro" else "#0B0F17")

        def al_cerrar():
            if E["estado"] in EN_CURSO:
                return bool(VENTANA[0].create_confirmation_dialog(
                    "Copia en curso", "Hay una copia en curso. ¿Cerrar y cancelarla?"))
            return True
        try:
            VENTANA[0].events.closing += al_cerrar
        except Exception:  # noqa: BLE001
            pass
        webview.start()
        CANCELAR.set()
        return True
    except Exception:  # noqa: BLE001
        VENTANA[0] = None
        return False


def abrir_ventana_chromium(url):
    if sys.platform != "darwin":
        return False
    perfil = os.path.join(app_info.DATOS, "navegador")
    for app in ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium"):
        for base in ("/Applications", os.path.expanduser("~/Applications")):
            if os.path.isdir(os.path.join(base, app + ".app")):
                subprocess.Popen(["open", "-na", os.path.join(base, app + ".app"), "--args",
                                  f"--app={url}", f"--user-data-dir={perfil}",
                                  "--window-size=1240,900", "--no-first-run"])
                return True
    return False


if __name__ == "__main__":
    main()
