#!/bin/bash
# Lanzador de Copia Verificada
DIR="$(cd "$(dirname "$0")/../Resources" && pwd)"
SUP="$HOME/Library/Application Support/CopiaVerificada"
VENV="$SUP/venv"
PY=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
  [ -x "$c" ] && { PY="$c"; break; }
done
if [ -z "$PY" ] && xcode-select -p >/dev/null 2>&1 && [ -x /usr/bin/python3 ]; then PY=/usr/bin/python3; fi
if [ -z "$PY" ]; then
  R=$(osascript -e 'button returned of (display dialog "Copia Verificada necesita Python 3, que viene con las herramientas de línea de comandos de Apple.\n\n¿Instalarlas ahora? (tarda unos minutos; luego vuelve a abrir la app)" buttons {"Cancelar","Instalar"} default button "Instalar" with icon caution with title "Copia Verificada")' 2>/dev/null)
  [ "$R" = "Instalar" ] && xcode-select --install
  exit 0
fi

COMPROBAR="import webview, reportlab, AVFoundation, CoreMedia, Quartz"
if ! "$VENV/bin/python3" -c "$COMPROBAR" >/dev/null 2>&1; then
  mkdir -p "$SUP"
  osascript -e 'display notification "Preparando componentes (ventana y reporte PDF). Tarda 2–3 minutos solo esta vez…" with title "Copia Verificada"' >/dev/null 2>&1
  {
    [ -x "$VENV/bin/python3" ] || "$PY" -m venv "$VENV"
    "$VENV/bin/python3" -m pip install --upgrade pip
    "$VENV/bin/python3" -m pip install --upgrade pywebview reportlab pyobjc-framework-AVFoundation pyobjc-framework-CoreMedia pyobjc-framework-Quartz
  } > "$SUP/instalacion.log" 2>&1
fi

if "$VENV/bin/python3" -c "import webview" >/dev/null 2>&1; then
  exec "$VENV/bin/python3" "$DIR/copia.py"
else
  exec "$PY" "$DIR/copia.py"
fi
