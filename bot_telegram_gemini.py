"""Puente entre Telegram, Gemini y el cliente de Pluto."""

import asyncio
import base64
import hmac
import html
import logging
import math
import os
import re
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx
from aiohttp import web
from dotenv import load_dotenv
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import Application, CommandHandler, MessageHandler, filters

PROMPT_SISTEMA = r'''Responde en español. Responde SOLO con máximo 3 líneas de matemática, cada una en un bloque
```math, y debajo una línea ":N" (líneas que faltan). Cero texto, saludos o explicaciones.
Resuelve integrales y coeficientes hasta la forma cerrada; si pasan de 5-6 sumandos, déjalo
expresado. "sigue": siguientes líneas. Si ya es ":0", repite las últimas líneas con ":0".
"respuesta": solo el resultado final. Código solo si la petición contiene "código": un
bloque ```julia para Pluto con Plots.jl, sin comentarios. No uses \( \) ni \[ \].'''
MODELO_PREDETERMINADO = "gemini-3.5-flash-lite"
URL_GEMINI = "https://generativelanguage.googleapis.com/v1beta/models"
RESPUESTA_DEMO = "```math\nx^2 + 1\n```\n:0"
INSTRUCCION_IMAGEN = "Analiza la imagen y responde."
MIMES_IMAGEN = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}
MAX_IMAGEN = 14 * 1024 * 1024
REINTENTABLES = {429, 500, 502, 503, 504}
FENCE = re.compile(r" {0,3}```([a-zA-Z0-9_+-]*)[ \t]*\r?\n?")
FORMATO_LINEA = re.compile(r"`([^`\n]+)`|\*\*([^\n]+?)\*\*")
MATEMATICA = re.compile(r"\$\$(.*?)\$\$|\\\[(.*?)\\\]", re.DOTALL)
LOG = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)


@dataclass(frozen=True)
class Config:
    telegram_token: str = ""
    gemini_api_key: str = ""
    gemini_models: tuple[str, ...] = (MODELO_PREDETERMINADO,)
    allowed_user_ids: tuple[int, ...] = ()
    api_host: str = "127.0.0.1"
    api_port: int = 8765
    api_token: str = ""
    responder_telegram: bool = True
    modo_demo: bool = False

    @classmethod
    def desde_entorno(cls):
        load_dotenv(Path(__file__).with_name(".env"), encoding="utf-8-sig")
        defecto = cls()

        def lista(variable):
            return tuple(valor.strip() for valor in os.getenv(variable, "").split(",") if valor.strip())

        try:
            usuarios = tuple(map(int, lista("ALLOWED_USER_IDS")))
        except ValueError:
            raise ValueError("ALLOWED_USER_IDS debe contener IDs numéricos separados por comas.") from None
        try:
            puerto = int(os.getenv("API_PORT", defecto.api_port))
            if not 1 <= puerto <= 65535:
                raise ValueError
        except ValueError:
            raise ValueError("API_PORT debe ser un entero entre 1 y 65535.") from None
        return cls(
            telegram_token=os.getenv("TELEGRAM_TOKEN", "").strip(),
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_models=lista("GEMINI_MODELS") or defecto.gemini_models,
            allowed_user_ids=usuarios,
            api_host=os.getenv("API_HOST", defecto.api_host),
            api_port=puerto,
            api_token=os.getenv("API_TOKEN", ""),
            responder_telegram=os.getenv("RESPONDER_TELEGRAM", "1") != "0",
            modo_demo=os.getenv("MODO_DEMO", "0") == "1",
        )

    def credenciales_faltantes(self):
        return [
            nombre
            for nombre, valor in (
                ("TELEGRAM_TOKEN", self.telegram_token),
                ("GEMINI_API_KEY", self.gemini_api_key),
            )
            if not valor
        ]

    def ocultar_secretos(self, texto):
        for secreto in (self.telegram_token, self.gemini_api_key, self.api_token):
            if secreto:
                texto = texto.replace(secreto, "[oculto]")
        return texto


class FormatoSeguro(logging.Formatter):
    def __init__(self, config):
        super().__init__("%(levelname)s %(name)s: %(message)s")
        self.config = config

    def format(self, record):
        return self.config.ocultar_secretos(super().format(record))


class GeminiError(Exception):
    """Fallo de Gemini que se puede comunicar al usuario."""


async def llamar_gemini(config, cliente, historial):
    if config.modo_demo:
        return RESPUESTA_DEMO

    cuerpo = {
        "systemInstruction": {"parts": [{"text": PROMPT_SISTEMA}]},
        "contents": historial,
        "generationConfig": {"maxOutputTokens": 2048},
    }
    error = None
    for modelo in config.gemini_models:
        for espera in (2, 4, 6):
            try:
                respuesta = await cliente.post(
                    f"{URL_GEMINI}/{modelo}:generateContent",
                    headers={"x-goog-api-key": config.gemini_api_key},
                    json=cuerpo,
                    timeout=180,
                )
            except httpx.TimeoutException:
                raise GeminiError("Gemini agotó el tiempo de espera.") from None
            except httpx.HTTPError:
                raise GeminiError("No se pudo conectar con Gemini.") from None

            codigo = respuesta.status_code
            if codigo == 200:
                return texto_gemini(respuesta)
            detalle = config.ocultar_secretos(respuesta.text)[:300]
            error = GeminiError(f"Gemini {codigo}: {detalle}")
            if codigo == 404:
                raise GeminiError(f"{error}. Revisa los modelos disponibles con scripts/verificar.py.")
            if codigo not in REINTENTABLES:
                raise error
            await asyncio.sleep(espera)
    raise error or GeminiError("Configura al menos un modelo de Gemini.")


def texto_gemini(respuesta):
    try:
        candidatos = respuesta.json().get("candidates")
        if not candidatos:
            raise GeminiError("Gemini no devolvió candidatos. La solicitud pudo haber sido bloqueada.")
        partes = (candidatos[0].get("content") or {}).get("parts") or []
        textos = [parte["text"] for parte in partes if isinstance(parte.get("text"), str)]
    except (ValueError, AttributeError, TypeError, KeyError):
        raise GeminiError("Gemini devolvió una respuesta con formato inválido.") from None
    if not textos:
        raise GeminiError("Gemini no devolvió partes de texto.")
    return "".join(textos)


def limpiar_md(texto):
    def bloque(coincidencia):
        contenido = coincidencia.group(1)
        if contenido is None:
            contenido = coincidencia.group(2)
        return f"\n```math\n{contenido.strip()}\n```\n"

    # Se conservan los delimitadores que aparezcan dentro de código ya cercado.
    secciones = re.split(r"(^ {0,3}```[^\n]*(?:\n|$))", texto, flags=re.MULTILINE)
    for indice in range(0, len(secciones), 4):
        secciones[indice] = MATEMATICA.sub(bloque, secciones[indice])
    return "".join(secciones).strip()


def formato_en_linea(texto):
    salida = []
    inicio = 0
    for coincidencia in FORMATO_LINEA.finditer(texto):
        salida.append(html.escape(texto[inicio:coincidencia.start()], quote=False))
        codigo, negrita = coincidencia.groups()
        if codigo is not None:
            salida.append(f"<code>{html.escape(codigo, quote=False)}</code>")
        else:
            salida.append(f"<b>{formato_en_linea(negrita)}</b>")
        inicio = coincidencia.end()
    salida.append(html.escape(texto[inicio:], quote=False))
    return "".join(salida)


def markdown_a_html(texto):
    salida = []
    abierto = False
    for linea in texto.splitlines(keepends=True):
        marca = FENCE.fullmatch(linea)
        if abierto and marca and not marca[1]:
            salida.append("</code></pre>")
            abierto = False
        elif abierto:
            salida.append(html.escape(linea, quote=False))
        elif marca:
            clase = f' class="language-{marca[1]}"' if marca[1] else ""
            salida.append(f"<pre><code{clase}>")
            abierto = True
        else:
            salida.append(formato_en_linea(linea))
    if abierto:
        salida.append("</code></pre>")
    return "".join(salida)


def trocear_md(texto):
    """Corta entre líneas cuando es posible y reabre los bloques de código."""
    if not texto.strip():
        return ["(respuesta vacía)"]
    trozos = []
    actual = ""
    apertura = ""

    def cerrar(texto, bloque):
        if not bloque:
            return texto
        salto = "" if texto.endswith("\n") else "\n"
        return texto + salto + "```"

    def cabe(texto, bloque):
        completo = cerrar(texto, bloque)
        if len(completo.encode("utf-16-le")) // 2 > 3000:
            return False
        return len(markdown_a_html(completo).encode("utf-16-le")) // 2 < 4096

    for linea in texto.splitlines(keepends=True):
        marca = FENCE.fullmatch(linea)
        siguiente = apertura
        if marca and not apertura and len(marca[1]) <= 100:
            siguiente = f"```{marca[1]}\n"
            linea = siguiente
        elif marca and apertura and not marca[1]:
            siguiente = ""
            linea = "```\n"
        if not cabe(actual + linea, siguiente) and actual and actual != apertura:
            trozos.append(cerrar(actual, apertura))
            actual = apertura
        while not cabe(actual + linea, siguiente):
            # Solo quedan líneas largas. Se reserva espacio para cerrar el bloque.
            bajo, alto = 1, min(3000, len(linea))
            while bajo <= alto:
                medio = (bajo + alto) // 2
                if cabe(actual + linea[:medio], apertura):
                    bajo = medio + 1
                else:
                    alto = medio - 1
            trozos.append(cerrar(actual + linea[:alto], apertura))
            actual = apertura
            linea = linea[alto:]
        actual += linea
        apertura = siguiente
    if actual:
        trozos.append(cerrar(actual, apertura))
    return trozos


def partes_imagen(datos, mime, instruccion):
    return [
        {"text": instruccion or INSTRUCCION_IMAGEN},
        {"inlineData": {"mimeType": mime, "data": base64.b64encode(datos).decode("ascii")}},
    ]


class Estado:
    def __init__(self, config, cliente=None):
        asyncio.get_running_loop()
        self.config = config
        self.cliente = cliente
        self.historiales = {}
        self.chat_activo = None
        self.lock = asyncio.Lock()
        self.resultados = deque(maxlen=50)
        self.id_actual = 0
        self.publicado = asyncio.Event()

    async def consultar(self, partes, *, chat_id=None, origen=None):
        async with self.lock:
            if chat_id is not None:
                self.chat_activo = chat_id
            destino = self.chat_activo if self.chat_activo is not None else 0
            historial = self.historiales.get(destino, [])[-14:]
            if any("inlineData" in parte for parte in partes):
                historial = [
                    {
                        "role": turno["role"],
                        "parts": [
                            {"text": "[imagen anterior omitida]"} if "inlineData" in parte else parte
                            for parte in turno["parts"]
                        ],
                    }
                    for turno in historial
                ]
            historial.append({"role": "user", "parts": partes})
            # La copia temporal conserva el historial anterior si Gemini falla.
            texto = limpiar_md(await llamar_gemini(self.config, self.cliente, historial))
            historial.append({"role": "model", "parts": [{"text": texto}]})
            self.historiales[destino] = historial
            if origen:
                return self.publicar(texto, origen)
            return texto

    async def reiniciar(self, chat_id=None):
        async with self.lock:
            if chat_id is None:
                self.historiales.clear()
            else:
                self.historiales.pop(chat_id, None)

    def publicar(self, texto, origen):
        self.id_actual += 1
        item = {
            "id": self.id_actual,
            "origen": origen,
            "ts": datetime.now(timezone.utc).isoformat(),
            "texto": texto,
        }
        self.resultados.append(item)
        evento = self.publicado
        self.publicado = asyncio.Event()
        evento.set()
        return item

    async def esperar(self, despues, timeout):
        reloj = asyncio.get_running_loop().time
        limite = reloj() + timeout
        while True:
            for item in self.resultados:
                if item["id"] > despues:
                    return {"nuevo": True, **item}
            restante = limite - reloj()
            if restante <= 0:
                return {"nuevo": False, "id": self.id_actual}
            try:
                await asyncio.wait_for(self.publicado.wait(), restante)
            except asyncio.TimeoutError:
                # Una publicación puede coincidir con el vencimiento.
                continue


def crear_api(estado):
    config = estado.config

    @web.middleware
    async def validar_y_responder(request, handler):
        if config.api_token and request.path != "/salud":
            recibido = request.headers.get("X-Token", "").encode()
            if not hmac.compare_digest(recibido, config.api_token.encode()):
                return web.json_response({"error": "token inválido"}, status=401)
        try:
            return await handler(request)
        except web.HTTPException as error:
            cabeceras = {"Allow": error.headers["Allow"]} if "Allow" in error.headers else None
            return web.json_response(
                {"error": error.reason}, status=error.status, headers=cabeceras
            )
        except Exception:
            LOG.exception("Error inesperado en la API.")
            return web.json_response({"error": "Error interno del servidor."}, status=500)

    async def salud(request):
        return web.json_response({"ok": True})

    async def ultimo(request):
        item = estado.resultados[-1] if estado.resultados else {"id": 0, "texto": None}
        return web.json_response(item)

    async def esperar(request):
        try:
            despues = int(request.query.get("despues", estado.id_actual))
            timeout = float(request.query.get("timeout", 30))
            if despues < 0 or not math.isfinite(timeout) or timeout < 0:
                raise ValueError
        except ValueError:
            return web.json_response({"error": "despues o timeout inválido"}, status=400)
        return web.json_response(await estado.esperar(despues, min(timeout, 120)))

    async def preguntar(request):
        try:
            datos = await request.json()
        except (ValueError, LookupError):
            datos = None
        texto = datos.get("texto") if isinstance(datos, dict) else None
        if not isinstance(texto, str) or not texto.strip():
            return web.json_response({"error": "Se requiere un campo texto no vacío."}, status=400)
        try:
            respuesta = await estado.consultar([{"text": texto}])
        except (GeminiError, httpx.HTTPError) as error:
            return web.json_response({"error": config.ocultar_secretos(str(error))}, status=502)
        return web.json_response({"texto": respuesta})

    async def reiniciar(request):
        await estado.reiniciar()
        return web.json_response({"ok": True})

    async def demo_foto(request):
        # La carga sintética solo se usa con Gemini simulado.
        item = await estado.consultar(
            partes_imagen(b"foto de prueba", "image/jpeg", ""), origen="telegram"
        )
        return web.json_response(item)

    app = web.Application(middlewares=[validar_y_responder])
    app.add_routes([
        web.get("/salud", salud),
        web.get("/ultimo", ultimo),
        web.get("/esperar", esperar),
        web.post("/preguntar", preguntar),
        web.post("/reiniciar", reiniciar),
    ])
    if config.modo_demo:
        app.router.add_post("/demo/foto", demo_foto)
    return app


async def accion_escribiendo(chat):
    while True:
        try:
            await chat.send_action(ChatAction.TYPING)
        except TelegramError:
            LOG.debug("No se pudo enviar la acción de escritura.")
        await asyncio.sleep(4)


async def enviar_resultado(mensaje, texto):
    for trozo in trocear_md(texto):
        try:
            await mensaje.reply_text(markdown_a_html(trozo), parse_mode=ParseMode.HTML)
        except BadRequest:
            await mensaje.reply_text(trozo)


async def procesar_mensaje(update, context):
    mensaje = update.effective_message
    chat = update.effective_chat
    estado = context.application.bot_data["estado"]
    try:
        if mensaje.photo or mensaje.document:
            adjunto = (
                max(mensaje.photo, key=lambda foto: foto.width * foto.height)
                if mensaje.photo else mensaje.document
            )
            mime = "image/jpeg" if mensaje.photo else (adjunto.mime_type or "").lower()
            if mime not in MIMES_IMAGEN:
                await mensaje.reply_text("⚠️ Formato de imagen no soportado.")
                return
            if adjunto.file_size is not None and adjunto.file_size > MAX_IMAGEN:
                await mensaje.reply_text("⚠️ La imagen supera el máximo de 14 MB.")
                return
            archivo = await adjunto.get_file()
            datos = await archivo.download_as_bytearray()
            if len(datos) > MAX_IMAGEN:
                await mensaje.reply_text("⚠️ La imagen supera el máximo de 14 MB.")
                return
            partes = partes_imagen(datos, mime, mensaje.caption)
        elif mensaje.text is not None:
            partes = [{"text": mensaje.text}]
        else:
            return
        escribiendo = asyncio.create_task(accion_escribiendo(chat))
        try:
            resultado = await estado.consultar(partes, chat_id=chat.id, origen="telegram")
        finally:
            escribiendo.cancel()
            with suppress(asyncio.CancelledError):
                await escribiendo
        if estado.config.responder_telegram:
            await enviar_resultado(mensaje, resultado["texto"])
        else:
            await mensaje.reply_text("✔ Enviado a Julia.")
    except (GeminiError, httpx.HTTPError, TelegramError) as error:
        await mensaje.reply_text(f"⚠️ {estado.config.ocultar_secretos(str(error))}")
    except Exception:
        LOG.exception("Error inesperado al procesar el mensaje de Telegram.")
        await mensaje.reply_text("⚠️ Ocurrió un error al procesar el mensaje.")


async def comando_inicio(update, context):
    await update.effective_message.reply_text(
        "Envíame una foto o texto y recibirás el resultado en Pluto. "
        "Usa «sigue» para continuar y «respuesta» para el resultado final. "
        "/id muestra tu ID y /reiniciar borra esta conversación."
    )


async def comando_id(update, context):
    await update.effective_message.reply_text(f"Tu ID de Telegram es {update.effective_user.id}.")


async def comando_reiniciar(update, context):
    await context.application.bot_data["estado"].reiniciar(update.effective_chat.id)
    await update.effective_message.reply_text("Se borró el historial de este chat.")


async def error_telegram(update, context):
    LOG.error("Error de Telegram.", exc_info=context.error)


def crear_bot(config):
    async def iniciar_api(aplicacion):
        cliente = httpx.AsyncClient()
        estado = Estado(config, cliente)
        runner = web.AppRunner(crear_api(estado), access_log=None)
        aplicacion.bot_data.update(estado=estado, cliente=cliente, runner=runner)
        await runner.setup()
        await web.TCPSite(runner, config.api_host, config.api_port).start()
        LOG.info("API escuchando en %s:%s.", config.api_host, config.api_port)

    async def cerrar_api(aplicacion):
        runner = aplicacion.bot_data.get("runner")
        cliente = aplicacion.bot_data.get("cliente")
        try:
            if runner is not None:
                await runner.cleanup()
        finally:
            if cliente is not None:
                await cliente.aclose()

    app = (
        Application.builder().token(config.telegram_token)
        .post_init(iniciar_api).post_shutdown(cerrar_api).build()
    )
    autorizados = filters.User(user_id=config.allowed_user_ids) if config.allowed_user_ids else filters.ALL
    app.add_handler(CommandHandler("id", comando_id))
    app.add_handler(CommandHandler("start", comando_inicio, filters=autorizados))
    app.add_handler(CommandHandler("reiniciar", comando_reiniciar, filters=autorizados))
    mensajes = filters.PHOTO | filters.Document.ALL | (filters.TEXT & ~filters.COMMAND)
    app.add_handler(MessageHandler(autorizados & mensajes, procesar_mensaje))
    app.add_error_handler(error_telegram)
    return app


def main():
    try:
        config = Config.desde_entorno()
    except ValueError as error:
        print(error)
        return 1
    faltantes = config.credenciales_faltantes()
    if faltantes and not config.modo_demo:
        print(f"Completa estas variables en .env: {', '.join(faltantes)}.")
        return 1

    manejador = logging.StreamHandler()
    manejador.setFormatter(FormatoSeguro(config))
    logging.basicConfig(level=logging.INFO, handlers=[manejador], force=True)
    if not config.allowed_user_ids:
        LOG.warning("ALLOWED_USER_IDS está vacío. Cualquier usuario de Telegram puede usar el bot.")

    try:
        if config.modo_demo:
            async def api_demo():
                return crear_api(Estado(config))

            web.run_app(
                api_demo(), host=config.api_host, port=config.api_port,
                access_log=None, print=None,
            )
        else:
            app = crear_bot(config)
            opciones = {"stop_signals": None} if os.name == "nt" else {}
            app.run_polling(bootstrap_retries=0, **opciones)
    except Exception:
        LOG.exception("No se pudo ejecutar el servidor.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
