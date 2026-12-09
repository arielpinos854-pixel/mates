# Trabajar en este repositorio

Usa Python 3.10 o superior y mantén las dependencias en `.venv`. Mantén los comentarios y la documentación en español.

## PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe scripts/verificar.py --solo-demo
.\.venv\Scripts\python.exe scripts/verificar.py
.\.venv\Scripts\python.exe bot_telegram_gemini.py
```

En este equipo puedes usar `.\.herramientas\python\tools\python.exe -m venv .venv` si `python` sigue siendo el alias de Microsoft Store.

## macOS y Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
test -f .env || cp .env.example .env
.venv/bin/python -m pytest
.venv/bin/python scripts/verificar.py --solo-demo
.venv/bin/python scripts/verificar.py
.venv/bin/python bot_telegram_gemini.py
```

Ejecuta el diagnóstico real y el bot solo cuando `.env` contenga las credenciales. Mantén las pruebas de pytest sin llamadas a servicios externos. Si arrancas un servidor en segundo plano para una prueba, detén el proceso al terminar.

## Secretos y despliegue

Guarda las credenciales locales solo en `.env`. Mantén `.env.example` sin valores secretos. No muestres claves ni tokens en la consola, logs, chat o commits. Comprueba que `.env` está ignorado y escanea archivos rastreados e historial antes de subir a Git.

El despliegue en Fly usa una sola máquina por token de Telegram. La configuración de Fly y las instrucciones están en `fly.toml` y `README.md`.
