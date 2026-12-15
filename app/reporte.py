"""Reporte PDF de Copia Verificada: resumen, miniaturas de imágenes y 3 frames por video."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import OrderedDict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app_info  # noqa: E402

VIDEO = {".mov", ".mp4", ".m4v", ".mxf", ".avi", ".mts", ".m2ts", ".mkv", ".webm", ".mpg",
         ".mpeg", ".3gp", ".r3d", ".braw", ".ari", ".crm", ".insv", ".lrv"}
IMAGEN = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".heif", ".webp", ".gif", ".bmp",
          ".exr", ".dpx", ".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf", ".orf", ".rw2", ".psd", ".tga"}
SECUENCIA_MIN = 5
RE_FRAME = re.compile(r"^(.*?)(\d{3,})(\.[^.]+)$")


def legible(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {u}".replace(".", ",")
        n /= 1024
    return f"{n:.1f} PB".replace(".", ",")


def duracion_txt(s):
    s = int(round(s or 0))
    h, m, x = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{x:02d}" if h else f"{m}:{x:02d}"


# ------------------------------------------------------------------ clasificar
def clasificar(archivos):
    """archivos: lista de (rel, bytes). Devuelve videos, imagenes, secuencias, otros."""
    grupos = OrderedDict()
    sueltos = []
    for rel, tam in archivos:
        ext = os.path.splitext(rel)[1].lower()
        m = RE_FRAME.match(os.path.basename(rel))
        if ext in IMAGEN and m:
            clave = (os.path.dirname(rel), m.group(1), m.group(3).lower(), len(m.group(2)))
            grupos.setdefault(clave, []).append((int(m.group(2)), rel, tam))
        else:
            sueltos.append((rel, tam))
    secuencias = []
    for (carpeta, pref, ext, pad), frames in grupos.items():
        if len(frames) >= SECUENCIA_MIN:
            frames.sort()
            secuencias.append({
                "nombre": os.path.join(carpeta, f"{pref}{'#' * pad}{ext}"),
                "inicio": frames[0][0], "fin": frames[-1][0], "n_frames": len(frames),
                "bytes": sum(f[2] for f in frames),
                "muestras": [frames[0][1], frames[len(frames) // 2][1], frames[-1][1]],
            })
        else:
            sueltos.extend((rel, tam) for _, rel, tam in frames)
    videos, imagenes, otros = [], [], []
    for rel, tam in sueltos:
        ext = os.path.splitext(rel)[1].lower()
        (videos if ext in VIDEO else imagenes if ext in IMAGEN else otros).append({"rel": rel, "bytes": tam})
    orden = lambda x: x["rel"].lower()  # noqa: E731
    return sorted(videos, key=orden), sorted(imagenes, key=orden), secuencias, sorted(otros, key=orden)


# ------------------------------------------------------------------ miniaturas
def _ejecutable(nombre):
    return app_info.ejecutable(nombre)


def miniatura_imagen(ruta, salida, lado=520):
    """JPG de referencia de una imagen. Devuelve True si la creó."""
    if sys.platform == "darwin":
        try:
            r = subprocess.run(["sips", "-s", "format", "jpeg", "-Z", str(lado), ruta, "--out", salida],
                               capture_output=True, timeout=60)
            if r.returncode == 0 and os.path.exists(salida):
                return True
        except Exception:  # noqa: BLE001
            pass
        if _quicklook(ruta, salida, lado):
            return True
    try:
        from PIL import Image
        with Image.open(ruta) as im:
            im.thumbnail((lado, lado))
            im.convert("RGB").save(salida, "JPEG", quality=82)
        return True
    except Exception:  # noqa: BLE001
        pass
    ff = _ejecutable("ffmpeg")
    if ff:
        r = subprocess.run([ff, "-v", "error", "-y", "-i", ruta, "-vf", f"scale={lado}:-2", "-frames:v", "1", salida],
                           capture_output=True, timeout=60)
        return r.returncode == 0 and os.path.exists(salida)
    return False


def _quicklook(ruta, salida, lado):
    tmp = tempfile.mkdtemp()
    try:
        subprocess.run(["qlmanage", "-t", "-s", str(lado), "-o", tmp, ruta], capture_output=True, timeout=60)
        for f in os.listdir(tmp):
            if f.lower().endswith(".png"):
                subprocess.run(["sips", "-s", "format", "jpeg", os.path.join(tmp, f), "--out", salida],
                               capture_output=True, timeout=60)
                return os.path.exists(salida)
    except Exception:  # noqa: BLE001
        pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return False


def frames_video(ruta, carpeta, base, n=3, lado=520, dur_conocida=None):
    """Extrae n frames (10 %, 50 %, 90 %). Devuelve (lista_jpgs, info).
    dur_conocida: duración real (del ALE o del XML). Los MXF de ARRI reportan a ffprobe una duración falsa."""
    info = {}
    es_mxf = ruta.lower().endswith(".mxf")
    if es_mxf and not dur_conocida:
        try:
            import medios
            dur_conocida = medios.video_ffprobe(ruta).get("dur")
        except Exception:  # noqa: BLE001
            dur_conocida = None
    if sys.platform == "darwin" and not es_mxf:
        r = _frames_avfoundation(ruta, carpeta, base, n, lado, info)
        if r:
            return r, info
    ff, fp = _ejecutable("ffmpeg"), _ejecutable("ffprobe")
    if ff:
        dur = 0
        if fp:
            try:
                o = subprocess.run([fp, "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=width,height,r_frame_rate:format=duration", "-of", "default=nw=1", ruta],
                                   capture_output=True, text=True, timeout=60).stdout
                d = dict(x.split("=", 1) for x in o.splitlines() if "=" in x)
                dur = dur_conocida or float(d.get("duration", 0) or 0)
                if d.get("width"):
                    info["res"] = f"{d['width']}×{d['height']}"
                if "/" in d.get("r_frame_rate", ""):
                    a, b = d["r_frame_rate"].split("/")
                    if float(b):
                        info["fps"] = round(float(a) / float(b), 3)
                info["dur"] = dur
            except Exception:  # noqa: BLE001
                pass
        if dur_conocida:
            dur = dur_conocida
            info["dur"] = dur
        if not dur:  # sin ffprobe: la duración sale de "ffmpeg -i"
            try:
                o = subprocess.run([ff, "-hide_banner", "-i", ruta], capture_output=True, text=True, timeout=60).stderr
                m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", o)
                if m:
                    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
                    info["dur"] = dur
                m = re.search(r"Video: .*?(\d{3,5})x(\d{3,5})", o)
                if m and "res" not in info:
                    info["res"] = f"{m.group(1)}×{m.group(2)}"
                m = re.search(r"([\d.]+) fps", o)
                if m and "fps" not in info:
                    info["fps"] = round(float(m.group(1)), 3)
            except Exception:  # noqa: BLE001
                pass
        salidas = []
        for i, frac in enumerate([0.1, 0.5, 0.9][:n]):
            out = os.path.join(carpeta, f"{base}_{i}.jpg")
            r = subprocess.run([ff, "-v", "error", "-y", "-ss", f"{dur * frac:.3f}", "-i", ruta,
                                "-vf", f"scale='min({lado},iw)':-2", "-frames:v", "1", "-q:v", "4", out],
                               capture_output=True, timeout=120)
            if r.returncode == 0 and os.path.exists(out):
                salidas.append(out)
        if salidas:
            return salidas, info
    if sys.platform == "darwin":
        out = os.path.join(carpeta, f"{base}_ql.jpg")
        if _quicklook(ruta, out, lado):
            return [out], info
    return [], info


def _frames_avfoundation(ruta, carpeta, base, n, lado, info):
    try:
        import objc
        import AVFoundation as AV
        import CoreMedia as CM
        import Quartz
        from Foundation import NSURL
    except Exception:  # noqa: BLE001
        return []
    salidas = []
    try:
        with objc.autorelease_pool():
            asset = AV.AVURLAsset.URLAssetWithURL_options_(NSURL.fileURLWithPath_(ruta), None)
            dur = CM.CMTimeGetSeconds(asset.duration())
            if not dur or dur != dur:
                return []
            info["dur"] = dur
            pistas = asset.tracksWithMediaType_(AV.AVMediaTypeVideo)
            if not pistas:
                return []
            p = pistas[0]
            sz = p.naturalSize()
            info["res"] = f"{int(abs(sz.width))}×{int(abs(sz.height))}"
            info["fps"] = round(float(p.nominalFrameRate()), 3)
            gen = AV.AVAssetImageGenerator.assetImageGeneratorWithAsset_(asset)
            gen.setAppliesPreferredTrackTransform_(True)
            gen.setMaximumSize_((lado, lado))
            for i, frac in enumerate([0.1, 0.5, 0.9][:n]):
                t = CM.CMTimeMakeWithSeconds(dur * frac, 600)
                res = gen.copyCGImageAtTime_actualTime_error_(t, None, None)
                img = res[0] if isinstance(res, tuple) else res
                if img is None:
                    continue
                out = os.path.join(carpeta, f"{base}_{i}.jpg")
                url = NSURL.fileURLWithPath_(out)
                dest = Quartz.CGImageDestinationCreateWithURL(url, "public.jpeg", 1, None)
                Quartz.CGImageDestinationAddImage(dest, img, {"kCGImageDestinationLossyCompressionQuality": 0.8})
                if Quartz.CGImageDestinationFinalize(dest) and os.path.exists(out):
                    salidas.append(out)
    except Exception:  # noqa: BLE001
        return salidas
    return salidas


# ------------------------------------------------------------------ PDF
def generar_pdf(datos, salidas, progreso=lambda txt: None):
    """datos: dict con resumen y, por origen, 'archivos' [(rel,bytes)], 'base_medios' (carpeta copiada),
    'resultados' [(rel,bytes,md5,[estados])]. salidas: rutas donde guardar el PDF."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.colors import HexColor
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    AZUL, VERDE, ROJO = HexColor("#2563EB"), HexColor("#15803D"), HexColor("#C4281C")
    TX, MUT, LINEA, FONDO = HexColor("#111827"), HexColor("#5B6472"), HexColor("#E2E7EF"), HexColor("#F4F6FA")
    W, H = A4
    M = 40
    tmp = tempfile.mkdtemp(prefix="cv_reporte_")

    # --- preparar medios
    secciones = []
    total_medios = 0
    for o in datos["origenes"]:
        v, im, sec, ot = clasificar(o["archivos"])
        o["_c"] = (v, im, sec, ot)
        total_medios += len(v) + len(im) + len(sec)
    hecho = [0]

    def paso(nombre):
        hecho[0] += 1
        progreso(f"Generando reporte PDF ({hecho[0]}/{total_medios}) · {os.path.basename(nombre)}")

    for oi, o in enumerate(datos["origenes"]):
        v, im, sec, ot = o["_c"]
        base = o["base_medios"]
        for j, x in enumerate(v):
            paso(x["rel"])
            x["meta"] = (o.get("meta") or {}).get(x["rel"], {})
            x["frames"], x["info"] = frames_video(os.path.join(base, x["rel"]), tmp, f"o{oi}v{j}",
                                                  dur_conocida=x["meta"].get("dur"))
        for j, x in enumerate(im):
            paso(x["rel"])
            out = os.path.join(tmp, f"o{oi}i{j}.jpg")
            x["thumb"] = out if miniatura_imagen(os.path.join(base, x["rel"]), out, 360) else None
        for j, x in enumerate(sec):
            paso(x["nombre"])
            x["frames"] = []
            for k, rel in enumerate(x["muestras"]):
                out = os.path.join(tmp, f"o{oi}s{j}_{k}.jpg")
                if miniatura_imagen(os.path.join(base, rel), out, 520):
                    x["frames"].append(out)
        secciones.append((o, v, im, sec, ot))
    progreso("Escribiendo PDF…")

    # --- dibujar
    ruta_pdf = os.path.join(tmp, "reporte.pdf")
    c = canvas.Canvas(ruta_pdf, pagesize=A4)
    c.setTitle(f"Reporte de copia {datos['fecha']}")
    c.setAuthor(app_info.NOMBRE)
    pagina = [1]
    y = [H - M]

    def pie():
        c.setFont("Helvetica", 8)
        c.setFillColor(MUT)
        c.drawString(M, 22, f"{app_info.NOMBRE} · {datos['fecha']}")
        c.drawRightString(W - M, 22, f"Página {pagina[0]}")

    def nueva_pagina():
        pie()
        c.showPage()
        pagina[0] += 1
        y[0] = H - M

    def espacio(h):
        if y[0] - h < 46:
            nueva_pagina()

    def recortar(txt, ancho, fuente="Helvetica", tam=9):
        if c.stringWidth(txt, fuente, tam) <= ancho:
            return txt
        while txt and c.stringWidth("…" + txt, fuente, tam) > ancho:
            txt = txt[1:]
        return "…" + txt

    def titulo_seccion(txt, sub=""):
        espacio(44)
        y[0] -= 14
        c.setFillColor(TX)
        c.setFont("Helvetica-Bold", 13)
        c.drawString(M, y[0], txt)
        if sub:
            c.setFont("Helvetica", 9)
            c.setFillColor(MUT)
            c.drawRightString(W - M, y[0], sub)
        y[0] -= 8
        c.setStrokeColor(LINEA)
        c.setLineWidth(0.8)
        c.line(M, y[0], W - M, y[0])
        y[0] -= 14

    def imagen(ruta, x, ytop, ancho, alto_max):
        try:
            ir = ImageReader(ruta)
            iw, ih = ir.getSize()
            esc = min(ancho / iw, alto_max / ih)
            w, h = iw * esc, ih * esc
            c.setFillColor(HexColor("#0B0F17"))
            c.rect(x, ytop - alto_max, ancho, alto_max, stroke=0, fill=1)
            c.drawImage(ir, x + (ancho - w) / 2, ytop - alto_max + (alto_max - h) / 2, w, h)
        except Exception:  # noqa: BLE001
            sin_vista(x, ytop, ancho, alto_max)

    def sin_vista(x, ytop, ancho, alto):
        c.setFillColor(FONDO)
        c.rect(x, ytop - alto, ancho, alto, stroke=0, fill=1)
        c.setFillColor(MUT)
        c.setFont("Helvetica", 8)
        c.drawCentredString(x + ancho / 2, ytop - alto / 2 - 3, "Sin vista previa")

    # --- cabecera
    ok = not datos["errores"]
    c.setFillColor(HexColor("#0B0F17"))
    c.rect(0, H - 110, W, 110, stroke=0, fill=1)
    c.setFillColor(HexColor("#FFFFFF"))
    c.setFont("Helvetica-Bold", 22)
    c.drawString(M, H - 52, "Reporte de copia")
    c.setFont("Helvetica", 10)
    c.setFillColor(HexColor("#C3CCDB"))
    c.drawString(M, H - 72, f"{datos['fecha']} · {app_info.NOMBRE}")
    estado = "TODO VERIFICADO" if ok and datos["verificar"] else ("COPIA SIN VERIFICAR" if ok else f"{len(datos['errores'])} ERROR(ES)")
    col = VERDE if ok and datos["verificar"] else (AZUL if ok else ROJO)
    c.setFont("Helvetica-Bold", 10)
    bw = c.stringWidth(estado, "Helvetica-Bold", 10) + 24
    c.setFillColor(col)
    c.roundRect(W - M - bw, H - 62, bw, 24, 12, stroke=0, fill=1)
    c.setFillColor(HexColor("#FFFFFF"))
    c.drawCentredString(W - M - bw / 2, H - 54, estado)
    y[0] = H - 140

    # --- tarjetas de resumen
    tarjetas = [("ARCHIVOS", str(datos["total_archivos"])), ("PESO TOTAL", legible(datos["total_bytes"])),
                ("DURACIÓN", duracion_txt(datos["duracion"])), ("VELOCIDAD MEDIA", legible(datos["velocidad"]) + "/s")]
    tw = (W - 2 * M - 3 * 10) / 4
    for i, (k, v) in enumerate(tarjetas):
        x = M + i * (tw + 10)
        c.setFillColor(FONDO)
        c.roundRect(x, y[0] - 52, tw, 52, 8, stroke=0, fill=1)
        c.setFillColor(MUT)
        c.setFont("Helvetica", 8)
        c.drawString(x + 12, y[0] - 18, k)
        c.setFillColor(TX)
        c.setFont("Helvetica-Bold", 15)
        c.drawString(x + 12, y[0] - 40, v)
    y[0] -= 72

    # --- tipos
    tv = sum(len(s[1]) for s in secciones)
    ti = sum(len(s[2]) for s in secciones)
    ts = sum(len(s[3]) for s in secciones)
    es_aud = lambda x: os.path.splitext(x["rel"])[1].lower() in (".wav", ".bwf")  # noqa: E731
    to = sum(1 for s in secciones for x in s[4] if not es_aud(x))
    ta = sum(1 for s in secciones for x in s[4] if es_aud(x))
    bv = sum(x["bytes"] for s in secciones for x in s[1])
    bi = sum(x["bytes"] for s in secciones for x in s[2])
    bs = sum(x["bytes"] for s in secciones for x in s[3])
    bo = sum(x["bytes"] for s in secciones for x in s[4] if not es_aud(x))
    ba = sum(x["bytes"] for s in secciones for x in s[4] if es_aud(x))
    c.setFont("Helvetica", 10)
    c.setFillColor(TX)
    partes = [f"Videos: {tv} ({legible(bv)})"] + ([f"Audio: {ta} ({legible(ba)})"] if ta else []) + \
             [f"Imágenes: {ti} ({legible(bi)})", f"Secuencias: {ts} ({legible(bs)})", f"Otros: {to} ({legible(bo)})"]
    c.drawString(M, y[0], "     ".join(partes))
    y[0] -= 10

    # --- origenes y destinos
    titulo_seccion("Orígenes", f"{len(datos['origenes'])} disco(s) o carpeta(s)")
    for o in datos["origenes"]:
        espacio(16)
        c.setFont("Helvetica-Bold", 10)
        c.setFillColor(TX)
        c.drawString(M, y[0], o["nombre"])
        c.setFont("Helvetica", 9)
        c.setFillColor(MUT)
        c.drawString(M + 150, y[0], recortar(o["ruta"], 230))
        c.drawRightString(W - M, y[0], f"{len(o['archivos'])} archivos · {legible(sum(b for _, b in o['archivos']))}")
        y[0] -= 16
    titulo_seccion("Destinos", f"{len(datos['destinos'])} disco(s) · {datos.get('algoritmo', 'MD5')} " + ("verificado" if datos["verificar"] else "no verificado"))
    for d in datos["destinos"]:
        espacio(16)
        c.setFont("Helvetica-Bold", 10)
        c.setFillColor(TX)
        c.drawString(M, y[0], d["nombre"])
        c.setFont("Helvetica", 9)
        c.setFillColor(MUT)
        c.drawString(M + 150, y[0], recortar(d["ruta"], 230))
        c.drawRightString(W - M, y[0], f"{legible(d['libre'])} libres al terminar")
        y[0] -= 16

    if datos["errores"]:
        titulo_seccion("Errores")
        c.setFont("Helvetica", 9)
        c.setFillColor(ROJO)
        for e in datos["errores"][:60]:
            espacio(13)
            c.drawString(M, y[0], recortar(e, W - 2 * M))
            y[0] -= 13

    # --- medios por origen
    for o, vids, imgs, secs, otros in secciones:
        if vids:
            titulo_seccion(f"Videos · {o['nombre']}", f"{len(vids)} · {legible(sum(x['bytes'] for x in vids))}")
            fw = (W - 2 * M - 2 * 8) / 3
            fh = fw * 9 / 16
            for x in vids:
                linea = ""
                try:
                    import medios
                    linea = medios.linea_video(x.get("meta") or {})
                except Exception:  # noqa: BLE001
                    pass
                espacio(fh + 34 + (12 if linea else 0))
                inf = dict(x["info"])
                if (x.get("meta") or {}).get("dur"):
                    inf["dur"] = x["meta"]["dur"]
                if (x.get("meta") or {}).get("res"):
                    inf["res"] = x["meta"]["res"]
                meta = [legible(x["bytes"])]
                if inf.get("dur"):
                    meta.append(duracion_txt(inf["dur"]))
                if inf.get("res"):
                    meta.append(inf["res"])
                if inf.get("fps"):
                    meta.append(f"{inf['fps']:g} fps")
                c.setFont("Helvetica-Bold", 10)
                c.setFillColor(TX)
                c.drawString(M, y[0], recortar(x["rel"], 300, "Helvetica-Bold", 10))
                c.setFont("Helvetica", 9)
                c.setFillColor(MUT)
                c.drawRightString(W - M, y[0], " · ".join(meta))
                if linea:
                    y[0] -= 12
                    c.setFont("Helvetica", 8.5)
                    c.setFillColor(TX)
                    c.drawString(M, y[0], recortar(linea, W - 2 * M, "Helvetica", 8.5))
                y[0] -= 8
                for k in range(3):
                    xx = M + k * (fw + 8)
                    if k < len(x["frames"]):
                        imagen(x["frames"][k], xx, y[0], fw, fh)
                    else:
                        sin_vista(xx, y[0], fw, fh)
                y[0] -= fh + 22
        if secs:
            titulo_seccion(f"Secuencias de imágenes · {o['nombre']}", f"{len(secs)} · {legible(sum(x['bytes'] for x in secs))}")
            fw = (W - 2 * M - 2 * 8) / 3
            fh = fw * 9 / 16
            for x in secs:
                espacio(fh + 34)
                c.setFont("Helvetica-Bold", 10)
                c.setFillColor(TX)
                c.drawString(M, y[0], recortar(x["nombre"], 300, "Helvetica-Bold", 10))
                c.setFont("Helvetica", 9)
                c.setFillColor(MUT)
                c.drawRightString(W - M, y[0], f"frames {x['inicio']}–{x['fin']} · {x['n_frames']} archivos · {legible(x['bytes'])}")
                y[0] -= 8
                for k in range(3):
                    xx = M + k * (fw + 8)
                    if k < len(x["frames"]):
                        imagen(x["frames"][k], xx, y[0], fw, fh)
                    else:
                        sin_vista(xx, y[0], fw, fh)
                y[0] -= fh + 22
        if imgs:
            titulo_seccion(f"Imágenes · {o['nombre']}", f"{len(imgs)} · {legible(sum(x['bytes'] for x in imgs))}")
            cols = 4
            cw = (W - 2 * M - (cols - 1) * 10) / cols
            ch = cw * 0.72
            for i in range(0, len(imgs), cols):
                espacio(ch + 34)
                for k, x in enumerate(imgs[i:i + cols]):
                    xx = M + k * (cw + 10)
                    if x["thumb"]:
                        imagen(x["thumb"], xx, y[0], cw, ch)
                    else:
                        sin_vista(xx, y[0], cw, ch)
                    c.setFont("Helvetica", 7.5)
                    c.setFillColor(TX)
                    c.drawString(xx, y[0] - ch - 10, recortar(os.path.basename(x["rel"]), cw, "Helvetica", 7.5))
                    c.setFillColor(MUT)
                    c.drawString(xx, y[0] - ch - 20, legible(x["bytes"]))
                y[0] -= ch + 32
        auds = [x for x in otros if os.path.splitext(x["rel"])[1].lower() in (".wav", ".bwf")]
        otros = [x for x in otros if x not in auds]
        if auds:
            titulo_seccion(f"Audio · {o['nombre']}", f"{len(auds)} · {legible(sum(x['bytes'] for x in auds))}")
            cols = [("ARCHIVO", M), ("TC INICIO", M + 190), ("DUR.", M + 262), ("FORMATO", M + 300), ("CAN.", M + 380),
                    ("ESC / TOMA", M + 408), ("PISTAS", M + 462)]
            espacio(14)
            c.setFont("Helvetica-Bold", 7)
            c.setFillColor(MUT)
            for t, xx in cols:
                c.drawString(xx, y[0], t)
            y[0] -= 12
            for x in auds:
                m = (o.get("meta") or {}).get(x["rel"], {})
                espacio(12)
                c.setFont("Helvetica", 8)
                c.setFillColor(TX)
                vals = [recortar(os.path.basename(x["rel"]), 185, "Helvetica", 8), m.get("tc", "—"),
                        duracion_txt(m["dur"]) if m.get("dur") else "—", m.get("formato", "—"), str(m.get("canales", "—")),
                        " / ".join(v for v in (m.get("escena"), m.get("toma")) if v) or "—",
                        recortar(", ".join(m.get("pistas", [])) or m.get("grabadora", "—"), W - M - (M + 462), "Helvetica", 8)]
                for (t, xx), v in zip(cols, vals):
                    c.drawString(xx, y[0], v)
                y[0] -= 12
        if otros:
            titulo_seccion(f"Otros archivos · {o['nombre']}", f"{len(otros)} · {legible(sum(x['bytes'] for x in otros))}")
            c.setFont("Helvetica", 8.5)
            for x in otros:
                espacio(12)
                c.setFillColor(TX)
                c.drawString(M, y[0], recortar(x["rel"], W - 2 * M - 80, "Helvetica", 8.5))
                c.setFillColor(MUT)
                c.drawRightString(W - M, y[0], legible(x["bytes"]))
                y[0] -= 12

    # --- detalle de verificación
    titulo_seccion("Detalle de verificación", f"{datos.get('algoritmo', 'MD5')} por archivo")
    nd = len(datos["destinos"])
    for o in datos["origenes"]:
        espacio(28)
        c.setFont("Helvetica-Bold", 9.5)
        c.setFillColor(TX)
        c.drawString(M, y[0], o["nombre"])
        y[0] -= 13
        for rel, tam, ck, est in o["resultados"]:
            espacio(11)
            bien = not any("ERROR" in e for e in est)
            marca = (f"{nd}/{nd} OK" if datos["verificar"] else "copiado") if bien else "ERROR"
            c.setFont("Helvetica", 7.5)
            c.setFillColor(TX)
            c.drawString(M, y[0], recortar(rel, 250, "Helvetica", 7.5))
            c.setFillColor(MUT)
            c.drawString(M + 258, y[0], legible(tam))
            c.setFont("Courier", 7)
            c.drawString(M + 310, y[0], ck or "—")
            c.setFont("Helvetica-Bold", 7.5)
            c.setFillColor(VERDE if bien else ROJO)
            c.drawRightString(W - M, y[0], marca)
            y[0] -= 11
    pie()
    c.save()

    escritos = []
    for s in salidas:
        try:
            shutil.copyfile(ruta_pdf, s)
            escritos.append(s)
        except OSError:
            pass
    shutil.rmtree(tmp, ignore_errors=True)
    return escritos
