"""Metadata de clips de cámara y de sonido.

Fuentes, en orden de preferencia:
- ARRI: el .ale de la tarjeta (lo escribe la cámara) y las etiquetas com.arri.camera.* de los .mov
- Sony: el XML NonRealTimeMeta de cada clip
- Audio: cabeceras BWF (fmt, bext) e iXML de cada WAV
- Cualquier otro video: ffprobe
Todo lee archivos pequeños o cabeceras; nunca decodifica el material.
"""
import json
import os
import re
import struct
import subprocess

import app_info

VIDEO = {".mxf", ".mov", ".mp4", ".mts", ".avi", ".braw", ".r3d", ".crm"}
AUDIO = {".wav", ".bwf"}


def _ejecutable(nombre):
    return app_info.ejecutable(nombre)


def _fps_txt(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return f"{f:.3f}".rstrip("0").rstrip(".").replace(".", ",")


def _grados(v):
    try:
        return f"{float(v):g}°".replace(".", ",")
    except (TypeError, ValueError):
        return None


def tc_a_seg(tc, fps):
    try:
        h, m, s, f = (int(x) for x in re.split("[:;.]", tc))
        return h * 3600 + m * 60 + s + f / float(fps or 24)
    except (ValueError, TypeError):
        return 0


# ------------------------------------------------------------------ ARRI
def leer_ale(ruta):
    """Devuelve {nombre_de_archivo_sin_extension: {columna: valor}} con todas las filas del ALE."""
    try:
        with open(ruta, encoding="utf-8", errors="replace") as f:
            lineas = f.read().splitlines()
        cols = lineas[lineas.index("Column") + 1].split("\t")
        filas = lineas[lineas.index("Data") + 1:]
    except (OSError, ValueError, IndexError):
        return {}
    out = {}
    for fila in filas:
        if not fila.strip():
            continue
        d = {c.strip(): v.strip() for c, v in zip(cols, fila.split("\t"))}
        clave = os.path.splitext(d.get("Source File") or d.get("Name", ""))[0]
        if clave:
            out[clave] = d
    return out


def _arri_desde_ale(d):
    fps = d.get("Project_fps") or d.get("FPS")
    m = {
        "camara": " ".join(x for x in (d.get("Manufacturer"), d.get("Camera_model")) if x),
        "serie": d.get("Camera_sn"), "rollo": d.get("Reel_name"),
        "tc": d.get("Start"), "tc_fin": d.get("End"),
        "dur": tc_a_seg(d.get("Duration", ""), fps) if d.get("Duration") else 0,
        "dur_tc": d.get("Duration"),
        "formato": d.get("Original_video"), "fps": _fps_txt(fps), "fps_sensor": _fps_txt(d.get("Sensor_fps")),
        "res": f"{d['Frame_width']}×{d['Frame_height']}" if d.get("Frame_width") else None,
        "iso": d.get("Exposure_index"), "wb": f"{d['White_balance']}K" if d.get("White_balance") else None,
        "tinte": d.get("Cc_shift"), "shutter": _grados(d.get("Shutter_angle")),
        "gamma": d.get("Gamma"), "look": d.get("Look_name") or d.get("Lut_file_name"),
        "lente": d.get("Lens_type") or None, "nd": d.get("Nd_filterdensity"),
        "escena": d.get("Scene") or None, "toma": d.get("Take") or None,
        "fecha": d.get("Date_camera"), "hora": d.get("Time_camera"),
        "audio": f"{d.get('Audio_sr')} kHz · {d.get('Audio_bit')} bit" if d.get("Audio_sr") else None,
    }
    if m["lente"] in ("0", ""):
        m["lente"] = None
    if m["nd"] in ("0", "", None):
        m["nd"] = None
    elif m["nd"].isdigit():  # 600 = ND 0.6 (2 pasos)
        m["nd"] = f"ND {int(m['nd']) / 1000:.1f}".replace(".", ",")
    return {k: v for k, v in m.items() if v not in (None, "")}


def _arri_desde_tags(tags):
    t = {k.split("com.arri.camera.", 1)[1]: v for k, v in tags.items() if k.startswith("com.arri.camera.")}
    if not t:
        return {}
    ang = t.get("ShutterAngle")
    m = {
        "camara": t.get("CameraModel"), "serie": t.get("CameraSerialNumber"), "rollo": t.get("ReelName"),
        "iso": t.get("ExposureIndexAsa"), "wb": f"{t['WhiteBalanceKelvin']}K" if t.get("WhiteBalanceKelvin") else None,
        "tinte": t.get("WhiteBalanceTintCc"), "gamma": t.get("ColorGammaSxS"),
        "shutter": _grados(int(ang) / 10) if ang and ang.isdigit() else None,
        "fps_sensor": _fps_txt(int(t["SensorFps"]) / 1000) if t.get("SensorFps", "").isdigit() else None,
        "lente": t.get("LensType") or t.get("LensModel") or None,
    }
    return {k: v for k, v in m.items() if v}


# ------------------------------------------------------------------ Sony
def _sony_xml(ruta_clip):
    base = os.path.splitext(ruta_clip)[0]
    for cand in (base + "M01.XML", base + "M01.xml"):
        if os.path.isfile(cand):
            try:
                with open(cand, encoding="utf-8", errors="replace") as f:
                    x = f.read()
            except OSError:
                return {}
            m = {}
            d = re.search(r'<Device[^>]*manufacturer="([^"]*)"[^>]*modelName="([^"]*)"', x)
            if d:
                m["camara"] = f"{d.group(1)} {d.group(2)}"
            lente = re.search(r'<Lens[^>]*modelName="([^"]*)"', x)
            if lente:
                m["lente"] = lente.group(1)
            vf = re.search(r'<VideoFrame[^>]*videoCodec="([^"]*)"[^>]*captureFps="([^"]*)"[^>]*formatFps="([^"]*)"', x)
            if vf:
                m["formato"], m["fps_sensor"], m["fps"] = vf.group(1), vf.group(2), vf.group(3)
            vl = re.search(r'<VideoLayout[^>]*pixel="(\d+)"[^>]*numOfVerticalLine="(\d+)"', x)
            if vl:
                m["res"] = f"{vl.group(1)}×{vl.group(2)}"
            ltc = re.search(r'<LtcChange[^>]*value="([0-9A-Fa-f]{8})"', x)
            if ltc:  # BCD en orden FFSSMMHH
                v = ltc.group(1)
                ff, ss, mm, hh = (int(v[i:i + 2], 16) for i in (0, 2, 4, 6))
                dec = lambda b, mask=0xFF: ((b & mask) >> 4) * 10 + (b & 0x0F)  # noqa: E731
                m["tc"] = f"{dec(hh, 0x3F):02d}:{dec(mm, 0x7F):02d}:{dec(ss, 0x7F):02d}:{dec(ff, 0x3F):02d}"
            items = dict(re.findall(r'<Item name="([^"]+)" value="([^"]*)"', x))
            for k, v in items.items():
                kl = k.lower()
                if "iso" in kl or "exposureindex" in kl:
                    m.setdefault("iso", v)
                elif "colortemperature" in kl or "whitebalance" in kl:
                    m.setdefault("wb", v if not v.isdigit() else f"{v}K")
                elif "shutter" in kl and "angle" in kl:
                    m.setdefault("shutter", v if v.endswith("°") else f"{v}°")
                elif "shutter" in kl:
                    m.setdefault("shutter", v)
                elif "gamma" in kl and "equation" in kl:
                    m.setdefault("gamma", v)
                elif "focallength" in kl:
                    m.setdefault("focal", v)
            dur = re.search(r'<Duration value="(\d+)"', x)
            if dur and m.get("fps"):
                try:
                    m["dur"] = int(dur.group(1)) / float(re.sub(r"[^\d.]", "", m["fps"]) or 24)
                except ValueError:
                    pass
            return m
    return {}


# ------------------------------------------------------------------ audio
def audio_wav(ruta):
    """fmt + bext + iXML de un WAV/BWF."""
    try:
        with open(ruta, "rb") as f:
            cab = f.read(12)
            if cab[:4] != b"RIFF" or cab[8:12] != b"WAVE":
                return {}
            m, ixml, ref = {}, b"", None
            while True:
                h = f.read(8)
                if len(h) < 8:
                    break
                cid, tam = h[:4], struct.unpack("<I", h[4:])[0]
                if cid == b"data":
                    m["_data"] = tam
                    break
                cuerpo = f.read(min(tam, 4 * 1024 * 1024))
                if tam > len(cuerpo):
                    f.seek(tam - len(cuerpo), 1)
                if tam & 1:
                    f.seek(1, 1)
                if cid == b"fmt ":
                    fmt, can, sr, _, _, bits = struct.unpack("<HHIIHH", cuerpo[:16])
                    m.update(canales=can, sr=sr, bits=bits)
                elif cid == b"bext":
                    m["origen"] = cuerpo[256:288].split(b"\0")[0].decode("latin-1", "replace").strip()
                    ref = struct.unpack("<Q", cuerpo[338:346])[0] if len(cuerpo) >= 346 else None
                elif cid == b"iXML":
                    ixml = cuerpo
    except OSError:
        return {}
    out = {"formato": f"{m.get('sr', 0) / 1000:g} kHz · {m.get('bits', '?')} bit" if m.get("sr") else None,
           "canales": m.get("canales"), "grabadora": m.get("origen") or None}
    if m.get("sr") and m.get("_data") and m.get("canales") and m.get("bits"):
        out["dur"] = m["_data"] / (m["sr"] * m["canales"] * m["bits"] / 8)
    x = ixml.decode("utf-8", "replace")
    def tag(n):  # noqa: E306
        r = re.search(rf"<{n}>([^<]*)</{n}>", x)
        return r.group(1).strip() if r and r.group(1).strip() else None
    out.update(escena=tag("SCENE"), toma=tag("TAKE"), cinta=tag("TAPE"), proyecto=tag("PROJECT"),
               nota=tag("NOTE"), circulada=(tag("CIRCLED") or "").upper() == "TRUE")
    pistas = re.findall(r"<TRACK>.*?<NAME>([^<]*)</NAME>.*?</TRACK>", x, re.S)
    if pistas:
        out["pistas"] = [p.strip() for p in pistas]
    fps_txt = tag("TIMECODE_RATE")
    fps = 0
    if fps_txt:
        try:
            a, _, b = fps_txt.partition("/")
            fps = float(a) / float(b or 1)
        except ValueError:
            fps = 0
    if ref is not None and m.get("sr"):
        seg = ref / m["sr"]
        fps_c = round(fps) if fps else 25
        h, r = divmod(seg, 3600)
        mi, r = divmod(r, 60)
        s = int(r)
        fr = int(round((r - s) * (fps or fps_c)))
        out["tc"] = f"{int(h) % 24:02d}:{int(mi):02d}:{s:02d}:{min(fr, fps_c - 1):02d}"
        if fps:
            out["fps"] = _fps_txt(fps)
    return {k: v for k, v in out.items() if v not in (None, "", [])}


# ------------------------------------------------------------------ ffprobe
def _ffprobe(ruta):
    fp = _ejecutable("ffprobe")
    if not fp:
        return {}
    try:
        o = subprocess.run([fp, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", ruta],
                           capture_output=True, text=True, timeout=60).stdout
        return json.loads(o or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def _dur_estimada(ruta, fps):
    """Duración por tamaño: bytes del archivo / (bytes promedio por cuadro × fps). Sirve para MXF."""
    fp = _ejecutable("ffprobe")
    if not fp or not fps:
        return 0
    try:
        o = subprocess.run([fp, "-v", "quiet", "-select_streams", "v:0", "-read_intervals", "%+#48",
                            "-show_entries", "packet=size", "-of", "csv=p=0", ruta],
                           capture_output=True, text=True, timeout=60).stdout
        tams = [int(x) for x in o.split() if x.strip().isdigit()]
        if len(tams) < 5:
            return 0
        return os.path.getsize(ruta) / (sum(tams) / len(tams)) / fps
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0


def video_ffprobe(ruta):
    d = _ffprobe(ruta)
    m, tags = {}, dict((d.get("format") or {}).get("tags") or {})
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
    fps = 0
    if v:
        tags.update(v.get("tags") or {})
        perfil = v.get("profile")
        m["formato"] = (v.get("codec_name", "").replace("prores", "ProRes").upper() if v.get("codec_name") != "prores"
                        else "ProRes") + (f" {perfil}" if perfil and perfil != "unknown" else "")
        if v.get("width"):
            m["res"] = f"{v['width']}×{v['height']}"
        try:
            a, _, b = (v.get("r_frame_rate") or "0/1").partition("/")
            fps = float(a) / float(b or 1)
            m["fps"] = _fps_txt(fps)
        except ValueError:
            pass
    for s in d.get("streams", []):
        if s.get("tags", {}).get("timecode"):
            tags.setdefault("timecode", s["tags"]["timecode"])
    if tags.get("timecode"):
        m["tc"] = tags["timecode"]
    if tags.get("reel_name"):
        m["rollo"] = tags["reel_name"]
    if tags.get("product_name"):
        m["camara"] = " ".join(x for x in (tags.get("company_name"), tags["product_name"]) if x)
    dur = float((d.get("format") or {}).get("duration") or 0)
    # MXF (y otros) pueden reportar una duración absurda: se comprueba contra el tamaño del archivo
    est = _dur_estimada(ruta, fps) if fps and (ruta.lower().endswith(".mxf") or not dur) else 0
    if est and (not dur or abs(dur - est) / est > 0.2):
        dur = est
        m["dur_estimada"] = True
    if dur:
        m["dur"] = dur
    m.update(_arri_desde_tags(tags))
    return m


# ------------------------------------------------------------------ por tarjeta
def metadatos_tarjeta(base, rels):
    """Metadata de cada clip de una tarjeta ya copiada. rels: rutas relativas a base. Devuelve {rel: dict}."""
    ales = {}
    for rel in rels:
        if rel.lower().endswith(".ale"):
            ales.update(leer_ale(os.path.join(base, rel)))
    out = {}
    for rel in rels:
        ext = os.path.splitext(rel)[1].lower()
        ruta = os.path.join(base, rel)
        if ext in AUDIO:
            out[rel] = {"tipo": "audio", **audio_wav(ruta)}
            continue
        if ext not in VIDEO:
            continue
        clave = os.path.splitext(os.path.basename(rel))[0]
        m = {"tipo": "video"}
        if clave in ales:
            m.update(_arri_desde_ale(ales[clave]))
            m["fuente"] = "ALE"
        sony = _sony_xml(ruta)
        for k, v in sony.items():
            m.setdefault(k, v)
        if "dur" not in m or "formato" not in m or "tc" not in m:
            for k, v in video_ffprobe(ruta).items():
                m.setdefault(k, v)
        out[rel] = m
    return out


def linea_video(m):
    """Resumen corto para el reporte: TC · formato · fps · EI · WB · shutter · lente."""
    p = []
    if m.get("tc"):
        p.append(f"TC {m['tc']}")
    if m.get("formato"):
        p.append(m["formato"])
    if m.get("fps"):
        fs = m.get("fps_sensor")
        p.append(f"{m['fps']} fps" + (f" (sensor {fs})" if fs and fs.replace(",", ".") not in (m["fps"].replace(",", "."),) and
                                       _num(fs) != _num(m["fps"]) else ""))
    if m.get("iso"):
        p.append(f"EI {m['iso']}")
    if m.get("wb"):
        t = m.get("tinte")
        p.append(m["wb"] + (f" {t}" if t and t not in ("0", "+0.0", "0.0") else ""))
    if m.get("shutter"):
        p.append(m["shutter"])
    if m.get("nd"):
        p.append(m["nd"])
    if m.get("gamma"):
        p.append(m["gamma"])
    if m.get("lente"):
        p.append(m["lente"])
    return " · ".join(p)


def _num(t):
    try:
        return round(float(str(t).replace(",", ".")), 3)
    except ValueError:
        return t
