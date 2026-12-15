"""Detección de cámara o grabadora por los archivos de una tarjeta.

Solo lee nombres de archivo y cabeceras pequeñas: nunca recorre el material completo.
Devuelve marca, modelo, nombre de rollo y qué tan segura es la detección.
"""
import os
import re
import struct

LIMITE_ARCHIVOS = 4000
PROFUNDIDAD = 6

VIDEO = {".mxf", ".mov", ".mp4", ".ari", ".r3d", ".braw", ".crm", ".mts", ".avi", ".dng"}
AUDIO = {".wav", ".bwf"}

RE_ARRI = re.compile(r"^([A-Z]_?\d{3,4})C\d{3}_\d{6}_", re.I)  # A014C019_261213_R1AB · A_0001C001_261116_134554_p1IBS
RE_RED = re.compile(r"^([A-Z]\d{3})_C\d{3}_", re.I)              # A001_C003_0612AB
RE_ROLLO = re.compile(r"^([A-Z]\d{3})(?:[_R]|$)", re.I)          # A014 / A014R1AB / A_0003 no

SONY_MODELOS = [("FX30", "FX30"), ("FX3", "FX3"), ("FX6", "FX6"), ("FX9", "FX9"), ("FR7", "FR7"),
                ("MPC-3628", "Venice 2"), ("MPC-3610", "Venice"), ("MPC-2610", "Burano"), ("VENICE", "Venice"),
                ("ILCE-7SM3", "A7S III"), ("ILCE-1", "A1")]


def _escanear(raiz):
    archivos, carpetas = [], []
    raiz = os.path.abspath(raiz)
    base = raiz.count(os.sep)
    for d, subs, fs in os.walk(raiz):
        if d.count(os.sep) - base >= PROFUNDIDAD:
            subs[:] = []
        subs[:] = [s for s in subs if not s.startswith(".")]
        carpetas.extend(os.path.join(d, s) for s in subs)
        for f in fs:
            if not f.startswith("."):
                archivos.append(os.path.join(d, f))
        if len(archivos) > LIMITE_ARCHIVOS:
            break
    return archivos, carpetas


def _cabecera(ruta, n=262144):
    try:
        with open(ruta, "rb") as f:
            return f.read(n)
    except OSError:
        return b""


def _leer_ale(ruta):
    """ALE de ARRI: columnas separadas por tabulador entre 'Column' y 'Data'."""
    try:
        with open(ruta, encoding="utf-8", errors="replace") as f:
            lineas = f.read().splitlines()
        i = lineas.index("Column")
        cols = lineas[i + 1].split("\t")
        j = lineas.index("Data")
        fila = lineas[j + 1].split("\t")
        return {c.strip().lower(): v.strip() for c, v in zip(cols, fila)}
    except (OSError, ValueError, IndexError):
        return {}


def _bext(ruta):
    """Originator del chunk bext (BWF) y TAPE del iXML, si existen."""
    datos = _cabecera(ruta, 1024 * 1024)
    if datos[:4] != b"RIFF" or datos[8:12] != b"WAVE":
        return "", ""
    pos, orig, cinta = 12, "", ""
    while pos + 8 <= len(datos):
        cid, tam = datos[pos:pos + 4], struct.unpack("<I", datos[pos + 4:pos + 8])[0]
        cuerpo = datos[pos + 8:pos + 8 + tam]
        if cid == b"bext":
            orig = cuerpo[256:288].split(b"\0")[0].decode("latin-1", "replace").strip()
        elif cid == b"iXML":
            m = re.search(rb"<TAPE>([^<]*)</TAPE>", cuerpo)
            if m:
                cinta = m.group(1).decode("utf-8", "replace").strip()
        elif cid == b"data":
            break
        pos += 8 + tam + (tam & 1)
    return orig, cinta


def _modelo_audio(orig):
    o = orig.upper()
    for clave, marca in (("SOUND DEVICES", "Sound Devices"), ("SOUNDDEVICES", "Sound Devices"), ("ZOOM", "Zoom"),
                         ("ZAXCOM", "Zaxcom"), ("AATON", "Aaton"), ("TASCAM", "Tascam"), ("DEITY", "Deity")):
        if clave in o:
            modelo = re.sub(clave, "", o, flags=re.I).strip(" -_") or None
            return marca, (modelo.title() if modelo and modelo.isalpha() else modelo)
    for pref, marca in (("MIXPRE", "Sound Devices"), ("8", "Sound Devices"), ("F8", "Zoom"), ("F6", "Zoom")):
        if o.startswith(pref):
            return marca, orig.strip()
    return (orig.strip(), None) if orig.strip() else ("", None)


def detectar(raiz):
    """Devuelve dict: marca, modelo, rollo, tipo (video/audio), confianza (alta/media/baja), motivo."""
    archivos, carpetas = _escanear(raiz)
    ext = {}
    for a in archivos:
        e = os.path.splitext(a)[1].lower()
        ext.setdefault(e, []).append(a)
    nombres_c = [os.path.basename(c).upper() for c in carpetas]
    n_video = sum(len(v) for e, v in ext.items() if e in VIDEO)
    n_audio = sum(len(v) for e, v in ext.items() if e in AUDIO)
    r = {"marca": "", "modelo": None, "rollo": None, "tipo": "video", "confianza": "baja", "motivo": "",
         "clips": n_video + n_audio}

    # --- RED
    if ".r3d" in ext or any(n.endswith((".RDM", ".RDC")) for n in nombres_c):
        r.update(marca="RED", confianza="alta", motivo="archivos .R3D")
        for c in carpetas + ext.get(".r3d", []):
            m = RE_RED.match(os.path.basename(c))
            if m:
                r["rollo"] = m.group(1).upper()
                break
        return r

    # --- ARRI (ARRIRAW .ari, o MXF con nombre de clip ARRI / ALE / cabecera ARRI)
    mxf = ext.get(".mxf", [])
    ale = ext.get(".ale", [])
    nombres_arri = [os.path.basename(a) for a in mxf + ext.get(".ari", []) + ext.get(".mov", []) if RE_ARRI.match(os.path.basename(a))]
    es_arri = bool(ext.get(".ari")) or bool(nombres_arri)
    datos_ale = _leer_ale(ale[0]) if ale else {}
    if not es_arri and datos_ale and "arri" in " ".join(datos_ale.values()).lower():
        es_arri = True
    if not es_arri and mxf and b"ARRI" in _cabecera(mxf[0]):
        es_arri = True
    if es_arri:
        r.update(marca="ARRI", confianza="alta", motivo="clips ARRI")
        for k in ("camera_model", "camera model", "cameramodel"):
            if datos_ale.get(k):
                r["modelo"] = datos_ale[k]
                break
        if nombres_arri:
            r["rollo"] = RE_ARRI.match(nombres_arri[0]).group(1).upper()
        else:
            for k in ("reel_name", "reel name", "tape", "reel"):
                if datos_ale.get(k):
                    m = RE_ROLLO.match(datos_ale[k])
                    r["rollo"] = (m.group(1) if m else datos_ale[k]).upper()
                    break
        if not r["rollo"]:
            r["confianza"] = "media"
            r["motivo"] = "ARRI sin nombre de rollo claro"
        return r

    # --- Sony (XDROOT / M4ROOT, XML con modelName)
    if any(n in ("XDROOT", "M4ROOT") for n in nombres_c) or any(a.upper().endswith("M01.XML") for a in ext.get(".xml", [])):
        r.update(marca="Sony", confianza="alta", motivo="estructura de tarjeta Sony")
        for x in ext.get(".xml", [])[:20]:
            m = re.search(rb'modelName="([^"]+)"', _cabecera(x, 65536))
            if m:
                cod = m.group(1).decode("latin-1")
                r["modelo"] = next((n for k, n in SONY_MODELOS if k in cod.upper()), cod)
                break
        return r

    # --- Blackmagic / Canon
    if ".braw" in ext:
        r.update(marca="Blackmagic", confianza="alta", motivo="archivos .braw")
        return r
    if ".crm" in ext or any(n == "CONTENTS" for n in nombres_c) and mxf and b"Canon" in _cabecera(mxf[0]):
        r.update(marca="Canon", confianza="alta", motivo="tarjeta Canon")
        return r

    # --- Audio
    if n_audio and n_audio >= n_video:
        r.update(tipo="audio", confianza="media", motivo="archivos WAV")
        for w in (ext.get(".wav", []) + ext.get(".bwf", []))[:5]:
            orig, cinta = _bext(w)
            marca, modelo = _modelo_audio(orig)
            if marca:
                r.update(marca=marca, modelo=modelo, confianza="alta", motivo=f"WAV de {orig}")
                break
        return r

    # --- MXF / MOV de otra marca
    if mxf:
        cab = _cabecera(mxf[0])
        for clave, marca in ((b"Sony", "Sony"), (b"Canon", "Canon"), (b"Panasonic", "Panasonic")):
            if clave in cab:
                r.update(marca=marca, confianza="media", motivo="cabecera MXF")
                return r
    r["motivo"] = "no reconocí la cámara" if n_video else "no encontré clips de video ni audio"
    return r


# ------------------------------------------------------------ asignación al proyecto
def _palabras(t):
    return set(re.findall(r"[a-z0-9]+", (t or "").lower().replace("-", "")))


def elegir_apartado(det, apartados):
    """Índices de los apartados que coinciden con la cámara detectada (lista vacía = no hay)."""
    if det["tipo"] == "audio":
        con_marca = [i for i, a in enumerate(apartados) if a.get("audio")
                     and any(det["marca"] and det["marca"].lower() in c.lower() for c in a.get("camaras", []))]
        if con_marca:
            return con_marca
        return [i for i, a in enumerate(apartados) if a.get("audio")]
    marca = det["marca"].lower()
    if not marca:
        return []
    puntos = []
    for i, a in enumerate(apartados):
        if a.get("audio"):
            continue
        mejor = 0
        for c in a.get("camaras", []):
            cl = c.lower()
            if not re.search(rf"\b{re.escape(marca)}\b", cl):
                continue
            p = 1
            if det.get("modelo") and _palabras(det["modelo"]) - {"arri", "alexa", "sony", "red"} <= _palabras(c):
                p = 2
            mejor = max(mejor, p)
        if mejor:
            puntos.append((mejor, i))
    if not puntos:
        return []
    tope = max(p for p, _ in puntos)
    return [i for p, i in puntos if p == tope]


def ruta_tarjeta(proy, apartado, dia_idx, carpeta):
    dia = f"{proy.get('fmt') or 'DIA_'}{dia_idx + 1:02d}"
    if proy.get("orden") == "dat":
        return "/".join([proy["nombre"], dia, apartado, carpeta])
    return "/".join([proy["nombre"], apartado, dia, carpeta])
