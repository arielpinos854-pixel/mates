"""Verifica la configuración real y, opcionalmente, el servidor de demostración."""

import argparse
import asyncio
import os
import socket
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import httpx

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from bot_telegram_gemini import Config, GeminiError, URL_GEMINI, llamar_gemini


def informar(ok, detalle):
    print(f"{'✔' if ok else '✘'} {detalle}")
    return ok


async def verificar_telegram(cliente, config):
    url = f"https://api.telegram.org/bot{config.telegram_token}/getMe"
    try:
        respuesta = await cliente.get(url)
        respuesta.raise_for_status()
        datos = respuesta.json()
        usuario = datos.get("result", {}).get("username")
        if datos.get("ok") and usuario:
            return informar(True, config.ocultar_secretos(f"Telegram respondió como @{usuario}."))
        return informar(False, "Telegram no devolvió el usuario del bot.")
    except httpx.HTTPStatusError as error:
        return informar(False, f"Telegram respondió HTTP {error.response.status_code}.")
    except (httpx.HTTPError, ValueError, AttributeError):
        return informar(False, "No se pudo consultar el bot de Telegram.")


async def listar_modelos(cliente, config):
    disponibles = set()
    pagina = {}
    while True:
        respuesta = await cliente.get(
            URL_GEMINI,
            headers={"x-goog-api-key": config.gemini_api_key},
            params=pagina,
        )
        respuesta.raise_for_status()
        datos = respuesta.json()
        disponibles.update(modelo["name"] for modelo in datos.get("models", []))
        siguiente = datos.get("nextPageToken")
        if not siguiente:
            return disponibles
        pagina = {"pageToken": siguiente}


async def verificar_gemini(cliente, config):
    modelos_ok = True
    try:
        disponibles = await listar_modelos(cliente, config)
        for modelo in config.gemini_models:
            nombre = config.ocultar_secretos(modelo)
            if f"models/{modelo}" in disponibles:
                informar(True, f"Gemini lista el modelo {nombre}.")
            else:
                modelos_ok = informar(
                    False, f"Gemini no lista {nombre}. Revisa los modelos disponibles para tu clave."
                )
    except httpx.HTTPStatusError as error:
        modelos_ok = informar(False, f"La lista de Gemini respondió HTTP {error.response.status_code}.")
    except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError):
        modelos_ok = informar(False, "No se pudo consultar la lista de modelos de Gemini.")

    try:
        await llamar_gemini(config, cliente, [{"role": "user", "parts": [{"text": "Calcula 1 + 1."}]}])
    except GeminiError as error:
        return informar(False, config.ocultar_secretos(str(error)))
    informar(True, "Gemini respondió a una petición de texto.")
    return modelos_ok


async def verificar_credenciales(config):
    faltantes = config.credenciales_faltantes()
    if faltantes:
        return informar(False, f"Completa estas variables en .env: {', '.join(faltantes)}.")
    informar(True, "Variables obligatorias presentes.")
    async with httpx.AsyncClient(timeout=20) as cliente:
        telegram = await verificar_telegram(cliente, config)
        gemini = await verificar_gemini(cliente, config)
    return telegram and gemini


def puerto_libre():
    with socket.socket() as reserva:
        reserva.bind(("127.0.0.1", 0))
        return reserva.getsockname()[1]


def verificar_api():
    puerto = puerto_libre()
    entorno = os.environ | {
        "MODO_DEMO": "1", "API_HOST": "127.0.0.1", "API_PORT": str(puerto), "API_TOKEN": "",
    }
    proceso = subprocess.Popen(
        [sys.executable, str(RAIZ / "bot_telegram_gemini.py")],
        cwd=RAIZ, env=entorno, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{puerto}", timeout=3, trust_env=False) as cliente:
            return comprobar_api(cliente, proceso)
    except (httpx.HTTPError, ValueError):
        return informar(False, "Falló una petición HTTP al servidor demo.")
    finally:
        if proceso.poll() is None:
            proceso.terminate()
            try:
                proceso.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proceso.kill()
                proceso.wait()


def comprobar_api(cliente, proceso):
    limite = time.monotonic() + 15
    while True:
        try:
            salud = cliente.get("/salud").raise_for_status().json()
            break
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if proceso.poll() is not None or time.monotonic() >= limite:
                return informar(False, "No arrancó el servidor demo.")
            time.sleep(0.1)

    def json(respuesta):
        return respuesta.raise_for_status().json()

    ok = informar(salud == {"ok": True}, "Demo GET /salud.")
    foto = json(cliente.post("/demo/foto"))
    ok &= informar(foto.get("id") == 1 and bool(foto.get("texto")), "Demo POST /demo/foto.")
    esperado = json(cliente.get("/esperar", params={"despues": 0, "timeout": 1}))
    ok &= informar(esperado == {"nuevo": True, **foto}, "Demo GET /esperar.")
    ultimo = json(cliente.get("/ultimo"))
    ok &= informar(ultimo == foto, "Demo GET /ultimo.")
    pregunta = json(cliente.post("/preguntar", json={"texto": "hola"}))
    ok &= informar(pregunta.get("texto") == foto.get("texto"), "Demo POST /preguntar.")
    reinicio = json(cliente.post("/reiniciar"))
    ok &= informar(reinicio == {"ok": True}, "Demo POST /reiniciar.")
    return ok


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    opciones = parser.add_mutually_exclusive_group()
    opciones.add_argument("--api", action="store_true", help="También comprueba la API en modo demo.")
    opciones.add_argument("--solo-demo", action="store_true", help="Comprueba la API demo sin credenciales.")
    args = parser.parse_args()
    ok = True
    if not args.solo_demo:
        try:
            config = Config.desde_entorno()
        except ValueError as error:
            ok = informar(False, str(error))
        else:
            # El diagnóstico de credenciales siempre consulta los servicios reales.
            ok = asyncio.run(verificar_credenciales(replace(config, modo_demo=False)))
    if args.api or args.solo_demo:
        ok &= verificar_api()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
