# Clonex

Antes llamada Copia Verificada. El nombre, el identificador y la versión están en `app/app_info.py`.

App de Mac y Windows para copiar material de rodaje de tarjetas a SSD y luego a discos de respaldo, con verificación, revisión de clips y reporte por proyecto.

## Estructura

| Carpeta | Contenido |
|---|---|
| `app/` | Código de la app: `copia.py` (servidor local y lógica de copia), `ui.html` (interfaz), `reporte.py` (reporte PDF), `registro.py` (archivo de registro), `fuentes/` |
| `packaging/` | Receta de PyInstaller, instalador de Windows y licencias |
| `assets/` | Ícono (.icns y .ico) y sus SVG de origen en `fuente_icono/` |
| `legacy/mac/` | Lanzador en Bash e `Info.plist` de la versión 2.0, solo como referencia. Se reemplazan en la Fase 0 |

## Probar desde el código (Mac)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app/copia.py
```

## Archivo de registro

- Mac: `~/Library/Logs/Clonex/clonex.log`
- Windows: `%LOCALAPPDATA%\Clonex\Logs\clonex.log`

## Instaladores

GitHub Actions compila en cada cambio a `main` un .dmg para Mac Apple Silicon, otro para Intel y un .exe para Windows (pestaña Actions → Artifacts).
