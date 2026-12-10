# Copia Verificada

App de Mac y Windows para copiar material de rodaje de tarjetas a SSD y luego a discos de respaldo, con verificación, revisión de clips y reporte por proyecto.

## Estructura

| Carpeta | Contenido |
|---|---|
| `app/` | Código de la app: `copia.py` (servidor local y lógica de copia), `ui.html` (interfaz), `reporte.py` (reporte PDF con reportlab) |
| `assets/` | Ícono y, más adelante, fuentes |
| `legacy/mac/` | Lanzador en Bash e `Info.plist` de la versión 2.0, solo como referencia. Se reemplazan en la Fase 0 |

## Probar desde el código (Mac)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app/copia.py
```

## Estado

Versión 2.0 tal como estaba instalada en la Mac. Plan por fases en el documento del proyecto.
