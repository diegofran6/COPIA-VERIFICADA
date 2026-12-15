#!/usr/bin/env python3
"""Copia Verificada — copia varios orígenes a varios destinos con verificación MD5
y reporte PDF (resumen, miniaturas de imágenes, 3 frames por video)."""

import csv
import hashlib
import json
import os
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
     "verificar": True}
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


def hash_archivo(ruta, progreso):
    h = hashlib.md5()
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
    h = hashlib.md5()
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


def trabajo(origenes, destinos, verificar, subcarpeta, hacer_pdf, rutas=None, proyecto=None):
    try:
        CANCELAR.clear()
        ACTIVIDAD.clear()
        origenes = [os.path.abspath(o.rstrip("/") or "/") for o in origenes]
        destinos = [os.path.abspath(d.rstrip("/") or "/") for d in destinos]
        for o in origenes:
            if not os.path.isdir(o):
                raise ValueError(f"El origen no existe: {o}")
            if o == "/":
                raise ValueError("No se puede usar el disco del sistema completo como origen.")
            for d in destinos:
                if os.path.commonpath([o, d]) == o:
                    raise ValueError(f"El destino no puede estar dentro del origen:\n{d}")
                if os.path.commonpath([o, d]) == d and o != d:
                    pass  # origen dentro del destino: permitido
                if o == d:
                    raise ValueError(f"Un disco no puede ser origen y destino a la vez:\n{o}")

        # nombres de carpeta únicos por origen
        nombres, usados = [], {}
        for o in origenes:
            n = nombre_volumen(o)
            usados[n] = usados.get(n, 0) + 1
            nombres.append(n if usados[n] == 1 else f"{n}_{usados[n]}")
        if not subcarpeta and len(origenes) > 1:
            pass  # se mezclan en la raíz del destino

        info_o = [{"nombre": n, "ruta": o, "archivos": 0, "bytes": 0, "hecho": 0, "trabajo": 0, "estado": "escaneando"}
                  for n, o in zip(nombres, origenes)]
        info_d = [{"nombre": nombre_volumen(d), "ruta": d} for d in destinos]
        set_e(estado="escaneando", mensaje="Escaneando orígenes…", errores=[], reportes=[], pdfs=[], archivo="",
              trabajo_hecho=0, copiado=0, archivos_hechos=0, velocidad=0, restante=0, duracion=0,
              origenes=info_o, destinos=info_d, actividad=[], verificar=verificar)

        listas = []
        for i, o in enumerate(origenes):
            arch = listar(o)
            tam = {r: os.path.getsize(os.path.join(o, r)) for r in arch}
            listas.append((arch, tam))
            info_o[i].update(archivos=len(arch), bytes=sum(tam.values()),
                             trabajo=sum(tam.values()) * (1 + (len(destinos) if verificar else 0)), estado="espera")
            set_e(origenes=[dict(x) for x in info_o])
        tb = sum(x["bytes"] for x in info_o)
        ta = sum(x["archivos"] for x in info_o)
        trabajo_total = sum(x["trabajo"] for x in info_o)

        for d, inf in zip(destinos, info_d):
            os.makedirs(d, exist_ok=True)
            u = shutil.disk_usage(d)
            inf.update(libre=u.free, total=u.total)
            if u.free < tb:
                raise ValueError(f"No hay espacio en {inf['nombre']}\nLibre: {legible(u.free)} · Necesario: {legible(tb)}")

        inicio = time.time()
        set_e(estado="copiando", mensaje="", total_archivos=ta, total_bytes=tb, trabajo_total=trabajo_total,
              destinos=[dict(x) for x in info_d])
        hechos = [0, 0]  # trabajo, bytes copiados
        actual = [0]

        def prog(n, copia=False):
            hechos[0] += n
            if copia:
                hechos[1] += n
            info_o[actual[0]]["hecho"] += n
            t = time.time() - inicio
            vel = hechos[0] / t if t > 0 else 0
            rest = (trabajo_total - hechos[0]) / vel if vel > 0 else 0
            set_e(trabajo_hecho=hechos[0], copiado=hechos[1], velocidad=vel, restante=rest,
                  origenes=[dict(x) for x in info_o])

        errores, n_hechos, por_origen = [], 0, []
        for i, o in enumerate(origenes):
            actual[0] = i
            info_o[i]["estado"] = "copiando"
            arch, tamanos = listas[i]
            if rutas:
                bases = [os.path.join(d, *rutas[i]["ruta_rel"].split("/")) for d in destinos]
            else:
                bases = [os.path.join(d, nombres[i]) if subcarpeta else d for d in destinos]
            resultados = []
            for rel in arch:
                src = os.path.join(o, rel)
                tam = tamanos[rel]
                dsts = [os.path.join(b, rel) for b in bases]
                est = [""] * len(destinos)
                set_e(archivo=f"{nombres[i]}/{rel}", archivos_hechos=n_hechos)
                actividad(os.path.basename(rel), "copiando")
                pend = []
                for j, dst in enumerate(dsts):
                    if (os.path.exists(dst) and os.path.getsize(dst) == tam
                            and abs(os.path.getmtime(dst) - os.path.getmtime(src)) < 2):
                        est[j] = "YA EXISTIA"
                    else:
                        pend.append(j)
                ck = ""
                try:
                    if pend:
                        ck = copiar(src, [dsts[j] for j in pend], prog)
                        for j in pend:
                            est[j] = "COPIADO"
                    else:
                        prog(tam, copia=True)
                    if verificar:
                        if not ck:
                            ck = hash_archivo(src, lambda n: None)
                        for j, dst in enumerate(dsts):
                            if hash_archivo(dst, prog) == ck:
                                est[j] += " OK"
                            else:
                                est[j] = "ERROR DE CHECKSUM"
                                errores.append(f"{nombres[i]}/{rel} → {info_d[j]['nombre']}: checksum no coincide")
                                log.error(errores[-1])
                except Cancelado:
                    raise
                except Exception as ex:  # noqa: BLE001
                    errores.append(f"{nombres[i]}/{rel}: {ex}")
                    log.exception(errores[-1])
                    est = [s if s and "ERROR" not in s else f"ERROR: {ex}" for s in est]
                bien = not any("ERROR" in s for s in est)
                ACTIVIDAD.popleft()
                actividad(os.path.basename(rel),
                          (f"{len(destinos)}/{len(destinos)} verificado" if verificar else "copiado") if bien else "ERROR",
                          bien)
                resultados.append((rel, tam, ck, est))
                n_hechos += 1
                set_e(errores=list(errores), archivos_hechos=n_hechos)
            info_o[i]["estado"] = "ok" if not any(e.startswith(nombres[i] + "/") for e in errores) else "error"
            info_o[i]["hecho"] = info_o[i]["trabajo"]
            set_e(origenes=[dict(x) for x in info_o])
            por_origen.append({"nombre": nombres[i], "ruta": o, "bases": bases, "resultados": resultados,
                               "archivos": [(r, tamanos[r]) for r in arch]})

        dur = time.time() - inicio
        sello = datetime.now().strftime("%Y%m%d_%H%M%S")
        fecha = datetime.now().strftime("%d/%m/%Y %H:%M")
        set_e(archivo="", mensaje="Escribiendo reportes…", duracion=dur, restante=0)

        # CSV + MD5 por origen en cada destino
        reportes = []
        for po in por_origen:
            for j, b in enumerate(po["bases"]):
                os.makedirs(b, exist_ok=True)
                rp = os.path.join(b, f"_reporte_{po['nombre']}_{sello}.csv")
                with open(rp, "w", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    w.writerow(["archivo", "bytes", "md5", "estado"])
                    for rel, tam, ck, est in po["resultados"]:
                        w.writerow([rel, tam, ck, est[j]])
                if verificar:
                    with open(os.path.join(b, f"_checksums_{po['nombre']}_{sello}.md5"), "w", encoding="utf-8") as f:
                        for rel, _, ck, _ in po["resultados"]:
                            f.write(f"{ck}  {rel}\n")
                reportes.append(rp)

        pdfs = []
        if hacer_pdf:
            set_e(estado="reporte", mensaje="Generando reporte PDF…")
            try:
                import reporte
                for d in info_d:
                    try:
                        d["libre"] = shutil.disk_usage(d["ruta"]).free
                    except OSError:
                        pass
                datos = {
                    "fecha": fecha, "verificar": verificar, "errores": errores, "duracion": dur,
                    "velocidad": tb / dur if dur > 0 else 0, "total_archivos": ta, "total_bytes": tb,
                    "destinos": info_d,
                    "origenes": [{"nombre": p["nombre"], "ruta": p["ruta"], "archivos": p["archivos"],
                                  "resultados": p["resultados"], "base_medios": p["bases"][0]} for p in por_origen],
                }
                if proyecto:
                    salidas = []
                    for d in destinos:
                        carp = os.path.join(d, proyecto["nombre"], "REPORTES")
                        os.makedirs(carp, exist_ok=True)
                        salidas.append(os.path.join(carp, f"_Reporte_{proyecto.get('dia_txt', 'DIA')}_{sello}.pdf"))
                else:
                    salidas = [os.path.join(d, f"_Reporte_copia_{sello}.pdf") for d in destinos]
                pdfs = reporte.generar_pdf(datos, salidas, lambda t: set_e(mensaje=t))
            except Exception as ex:  # noqa: BLE001
                errores_pdf = f"No se pudo crear el PDF: {ex}"
                log.exception(errores_pdf)
                set_e(mensaje=errores_pdf)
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
                        "destinos": [x["nombre"] for x in info_d]})
                guardar_registro(proyecto["nombre"], reg)
            except Exception:  # noqa: BLE001
                log.exception("No se pudo guardar el registro del proyecto")

        if errores:
            msg = f"Terminó con {len(errores)} error(es). NO formatees los orígenes."
        elif verificar:
            msg = f"Todo verificado: {ta} archivos, {legible(tb)}. Los orígenes se pueden liberar."
        else:
            msg = f"Copia completa (sin verificar): {ta} archivos, {legible(tb)}."
        set_e(estado="terminado", mensaje=msg, reportes=reportes, pdfs=pdfs, trabajo_hecho=trabajo_total,
              archivos_hechos=ta)
        notificar(app_info.NOMBRE, msg)
        log.info(f"Terminado: {msg}")
    except Cancelado:
        log.info("Copia cancelada")
        set_e(estado="cancelado", mensaje="Copia cancelada. Si la vuelves a iniciar, retoma donde quedó.", archivo="")
    except Exception as ex:  # noqa: BLE001
        log.exception("La copia se detuvo por un error")
        set_e(estado="error", mensaje=str(ex), archivo="")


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
            "ultima": max(c.get("fecha", "") for c in cs)}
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
                self._json(dict(E))
        elif self.path == "/proyectos_stats":
            self._json(stats_proyectos())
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
            if E["estado"] in ("escaneando", "copiando", "reporte"):
                return self._json({"ok": False, "error": "Ya hay una copia en curso"})
            os_ = [o.strip() for o in data.get("origenes", []) if o.strip()]
            ds = [d.strip() for d in data.get("destinos", []) if d.strip()]
            if not os_ or not ds:
                return self._json({"ok": False, "error": "Elige al menos un origen y un destino"})
            log.info(f"Iniciar copia · orígenes: {os_} · destinos: {ds} · verificar: {data.get('verificar', True)} "
                     f"· PDF: {data.get('pdf', True)}")
            set_e(estado="escaneando", mensaje="Preparando…")
            rutas = data.get("rutas") or None
            if rutas and (len(rutas) != len(os_) or any(".." in str(r.get("ruta_rel", "")).split("/") or
                                                         not r.get("ruta_rel") for r in rutas)):
                return self._json({"ok": False, "error": "Las carpetas del proyecto no son válidas"})
            threading.Thread(target=trabajo, args=(os_, ds, data.get("verificar", True), data.get("subcarpeta", True),
                                                   data.get("pdf", True), rutas, data.get("proyecto") or None),
                             daemon=True).start()
            self._json({"ok": True})
        elif self.path == "/reiniciar":
            if E["estado"] not in ("escaneando", "copiando", "reporte"):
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
        ocupado = E["estado"] in ("escaneando", "copiando", "reporte")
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
            if E["estado"] in ("escaneando", "copiando", "reporte"):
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
