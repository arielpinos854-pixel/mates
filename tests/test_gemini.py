import json
from unittest.mock import AsyncMock, call

import httpx
import pytest

import bot_telegram_gemini as bot


@pytest.fixture
def simular_http(monkeypatch):
    pausas = AsyncMock()
    monkeypatch.setattr(bot.asyncio, "sleep", pausas)

    def preparar(respuestas):
        solicitudes = []
        pendientes = iter(respuestas)

        async def responder(solicitud):
            solicitudes.append(solicitud)
            codigo, datos = next(pendientes)
            return httpx.Response(codigo, json=datos)

        return httpx.AsyncClient(transport=httpx.MockTransport(responder)), solicitudes, pausas

    return preparar


def exito():
    return 200, {"candidates": [{"content": {"parts": [{"text": "uno"}, {"text": "dos"}]}}]}


async def test_reintenta_503_y_envia_contrato_rest(simular_http):
    cliente, solicitudes, pausas = simular_http([(503, {"error": "ocupado"}), exito()])
    config = bot.Config(gemini_api_key="clave-de-prueba")
    historial = [{"role": "user", "parts": bot.partes_imagen(b"foto", "image/png", "")}]
    async with cliente:
        assert await bot.llamar_gemini(config, cliente, historial) == "unodos"
    assert pausas.await_args_list == [call(2)]
    assert len(solicitudes) == 2
    solicitud = solicitudes[-1]
    assert str(solicitud.url) == f"{bot.URL_GEMINI}/gemini-3.5-flash-lite:generateContent"
    assert solicitud.headers["x-goog-api-key"] == "clave-de-prueba"
    assert solicitud.extensions["timeout"]["read"] == 180
    assert json.loads(solicitud.content) == {
        "systemInstruction": {"parts": [{"text": bot.PROMPT_SISTEMA}]},
        "generationConfig": {"maxOutputTokens": 2048},
        "contents": historial,
    }
    assert historial[0]["parts"][1] == {"inlineData": {"mimeType": "image/png", "data": "Zm90bw=="}}


async def test_agota_429_y_cambia_al_segundo_modelo(simular_http):
    cliente, solicitudes, pausas = simular_http([(429, {})] * 3 + [exito()])
    async with cliente:
        config = bot.Config(gemini_models=("primero", "respaldo"))
        assert await bot.llamar_gemini(config, cliente, []) == "unodos"
    assert [s.url.path.rsplit("/", 1)[-1] for s in solicitudes] == [
        "primero:generateContent",
    ] * 3 + ["respaldo:generateContent"]
    assert pausas.await_args_list == [call(2), call(4), call(6)]


@pytest.mark.parametrize(("codigo", "datos", "mensaje"), [
    (400, {"error": "entrada"}, "Gemini 400:"),
    (404, {}, "Revisa los modelos disponibles"),
    (200, {}, "no devolvió candidatos"),
    (200, {"candidates": [{"content": {"parts": []}}]}, "no devolvió partes"),
])
async def test_errores_gemini_sin_reintento(simular_http, codigo, datos, mensaje):
    cliente, solicitudes, pausas = simular_http([(codigo, datos)])
    async with cliente:
        with pytest.raises(bot.GeminiError, match=mensaje):
            await bot.llamar_gemini(bot.Config(gemini_models=("primero", "respaldo")), cliente, [])
    assert len(solicitudes) == 1
    pausas.assert_not_awaited()


async def test_historial_impares_recorte_y_aislamiento(monkeypatch):
    gemini = AsyncMock(return_value="$$42$$")
    monkeypatch.setattr(bot, "llamar_gemini", gemini)
    estado = bot.Estado(bot.Config())
    for numero in range(12):
        await estado.consultar([{"text": str(numero)}], chat_id=99)
    await estado.consultar([{"text": "otro chat"}], chat_id=100)
    turnos = estado.historiales[99]
    assert [turno["role"] for turno in turnos] == ["user", "model"] * 8
    assert turnos[0]["parts"] == [{"text": "4"}]
    assert turnos[-1]["parts"] == [{"text": "```math\n42\n```"}]
    assert len(estado.historiales[100]) == 2


async def test_solo_ultima_imagen_y_error_no_muta_historial(monkeypatch):
    gemini = AsyncMock(side_effect=["primera", bot.GeminiError("no disponible"), "tercera"])
    monkeypatch.setattr(bot, "llamar_gemini", gemini)
    estado = bot.Estado(bot.Config())
    primera = bot.partes_imagen(b"uno", "image/png", "primera")
    tercera = bot.partes_imagen(b"tres", "image/jpeg", "tercera")
    await estado.consultar(primera, chat_id=10)
    previo = estado.historiales[10]
    with pytest.raises(bot.GeminiError, match="no disponible"):
        await estado.consultar(bot.partes_imagen(b"dos", "image/png", ""), chat_id=10, origen="telegram")
    assert estado.historiales[10] is previo
    assert estado.historiales[10][0]["parts"] == primera
    assert estado.id_actual == 0

    await estado.consultar(tercera, chat_id=10)
    turnos = estado.historiales[10]
    assert turnos[0]["parts"] == [{"text": "primera"}, {"text": "[imagen anterior omitida]"}]
    assert turnos[2]["parts"] == tercera
    assert sum("inlineData" in parte for turno in turnos for parte in turno["parts"]) == 1
