import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest

import bot_telegram_gemini as bot


def mensaje_falso(*, foto=None, documento=None, responder=True):
    estado = bot.Estado(bot.Config(responder_telegram=responder))
    mensaje = SimpleNamespace(
        photo=foto or [], document=documento, text=None, caption=None, reply_text=AsyncMock()
    )
    chat = SimpleNamespace(id=27, send_action=AsyncMock())
    update = SimpleNamespace(effective_message=mensaje, effective_chat=chat)
    contexto = SimpleNamespace(application=SimpleNamespace(bot_data={"estado": estado}))
    return estado, update, contexto


@pytest.mark.parametrize(("mime", "tamano", "detalle"), [
    ("image/gif", 20, "no soportado"),
    ("image/png", bot.MAX_IMAGEN + 1, "14 MB"),
])
async def test_rechaza_doc_antes_de_descargar(mime, tamano, detalle):
    documento = SimpleNamespace(mime_type=mime, file_size=tamano, get_file=AsyncMock())
    estado, update, contexto = mensaje_falso(documento=documento)
    await bot.procesar_mensaje(update, contexto)
    assert detalle in update.effective_message.reply_text.await_args.args[0]
    documento.get_file.assert_not_awaited()
    assert estado.id_actual == 0


@pytest.mark.parametrize("responder", [True, False])
async def test_foto_mayor_publica_y_responde(monkeypatch, responder):
    escribiendo = asyncio.Event()

    async def gemini(config, cliente, historial):
        await asyncio.wait_for(escribiendo.wait(), timeout=2)
        assert historial[0]["parts"] == bot.partes_imagen(b"foto", "image/jpeg", "Mi instrucción")
        return "$$x$$"

    monkeypatch.setattr(bot, "llamar_gemini", gemini)
    archivo = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(b"foto")))
    mayor = SimpleNamespace(width=20, height=20, file_size=4, get_file=AsyncMock(return_value=archivo))
    menor = SimpleNamespace(width=10, height=10, file_size=4, get_file=AsyncMock())
    estado, update, contexto = mensaje_falso(foto=[mayor, menor], responder=responder)
    update.effective_chat.send_action.side_effect = lambda accion: escribiendo.set()
    mensaje = update.effective_message
    mensaje.caption = "Mi instrucción"
    await bot.procesar_mensaje(update, contexto)
    menor.get_file.assert_not_awaited()
    update.effective_chat.send_action.assert_awaited_once_with(ChatAction.TYPING)
    assert estado.chat_activo == 27
    assert estado.resultados[-1]["texto"] == "```math\nx\n```"
    assert estado.resultados[-1]["origen"] == "telegram"
    if responder:
        mensaje.reply_text.assert_awaited_once_with(
            '<pre><code class="language-math">x\n</code></pre>', parse_mode=ParseMode.HTML
        )
    else:
        mensaje.reply_text.assert_awaited_once_with("✔ Enviado a Julia.")


async def test_reenvia_como_texto_si_telegram_rechaza_html():
    mensaje = SimpleNamespace(reply_text=AsyncMock(side_effect=[BadRequest("HTML inválido"), None]))
    await bot.enviar_resultado(mensaje, "x < y")
    assert mensaje.reply_text.await_args_list == [
        call("x &lt; y", parse_mode=ParseMode.HTML), call("x < y")
    ]
