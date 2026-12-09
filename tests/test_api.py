import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer

import bot_telegram_gemini as bot


@pytest.fixture
async def abrir_api():
    clientes = []

    async def abrir(**config):
        estado = bot.Estado(bot.Config(**config))
        cliente = TestClient(TestServer(bot.crear_api(estado)))
        await cliente.start_server()
        clientes.append(cliente)
        return cliente, estado

    yield abrir

    for cliente in clientes:
        await cliente.close()


async def test_token_y_salud(abrir_api):
    cliente, _ = await abrir_api(api_token="secreto-de-prueba")
    respuesta = await cliente.get("/salud")
    assert respuesta.status == 200
    assert await respuesta.json() == {"ok": True}
    respuesta = await cliente.get("/ultimo")
    assert respuesta.status == 401
    assert await respuesta.json() == {"error": "token inválido"}
    respuesta = await cliente.get("/ultimo", headers={"X-Token": "secreto-de-prueba"})
    assert respuesta.status == 200
    assert await respuesta.json() == {"id": 0, "texto": None}


async def test_esperar_despierta_a_dos_clientes_y_entrega_en_orden(abrir_api, monkeypatch):
    cliente, estado = await abrir_api()
    original = estado.esperar
    esperando = asyncio.Queue()

    async def esperar(despues, timeout):
        esperando.put_nowait(despues)
        return await original(despues, timeout)

    monkeypatch.setattr(estado, "esperar", esperar)
    primero = asyncio.create_task(cliente.get("/esperar?despues=0&timeout=5"))
    segundo_cliente = asyncio.create_task(cliente.get("/esperar?despues=0&timeout=5"))
    for _ in range(2):
        assert await asyncio.wait_for(esperando.get(), timeout=2) == 0
    assert not primero.done()
    assert not segundo_cliente.done()
    item1 = estado.publicar("primero", "telegram")
    item2 = estado.publicar("segundo", "telegram")
    for espera in (primero, segundo_cliente):
        respuesta = await espera
        assert await respuesta.json() == {"nuevo": True, **item1}
    respuesta = await cliente.get("/esperar?despues=1&timeout=0")
    assert await respuesta.json() == {"nuevo": True, **item2}


async def test_esperar_timeout_y_cursor_por_defecto(abrir_api):
    cliente, estado = await abrir_api()
    estado.publicar("anterior", "telegram")
    respuesta = await cliente.get("/esperar?timeout=0.01")
    assert await respuesta.json() == {"nuevo": False, "id": 1}


@pytest.mark.parametrize("parametros", ["despues=-1", "despues=x", "timeout=-1", "timeout=x", "timeout=nan"])
async def test_esperar_parametros_invalidos(abrir_api, parametros):
    cliente, _ = await abrir_api()
    respuesta = await cliente.get(f"/esperar?{parametros}")
    assert respuesta.status == 400
    assert "error" in await respuesta.json()


async def test_cola_conserva_los_ultimos_50(abrir_api):
    cliente, estado = await abrir_api()
    for numero in range(51):
        estado.publicar(str(numero), "telegram")
    respuesta = await cliente.get("/esperar?despues=0&timeout=0")
    assert (await respuesta.json())["id"] == 2
    respuesta = await cliente.get("/ultimo")
    assert (await respuesta.json())["id"] == 51


async def test_preguntar_usa_historial_de_foto_y_reinicia(abrir_api, monkeypatch):
    cliente, estado = await abrir_api()

    async def responder(config, cliente, historial):
        if len(historial) > 1:
            anterior, modelo, actual = historial
            assert anterior["parts"][1]["inlineData"]["mimeType"] == "image/jpeg"
            assert modelo["role"] == "model"
            assert actual["parts"] == [{"text": "sigue"}]
        return "$$x+1$$"

    monkeypatch.setattr(bot, "llamar_gemini", responder)
    chat = SimpleNamespace(id=72, send_action=AsyncMock())
    archivo = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(b"jpeg")))
    foto = SimpleNamespace(width=10, height=20, file_size=4, get_file=AsyncMock(return_value=archivo))
    mensaje = SimpleNamespace(photo=[foto], document=None, caption=None, reply_text=AsyncMock())
    update = SimpleNamespace(effective_message=mensaje, effective_chat=chat)
    context = SimpleNamespace(application=SimpleNamespace(bot_data={"estado": estado}))
    await bot.procesar_mensaje(update, context)

    respuesta = await cliente.post("/preguntar", json={"texto": "sigue"})
    assert respuesta.status == 200
    assert await respuesta.json() == {"texto": "```math\nx+1\n```"}
    assert len(estado.historiales[72]) == 4
    assert estado.id_actual == 1
    await estado.consultar([{"text": "otro chat"}], chat_id=73)
    respuesta = await cliente.post("/reiniciar")
    assert await respuesta.json() == {"ok": True}
    assert estado.historiales == {}
    assert estado.id_actual == 1


async def test_preguntar_valida_cuerpo_y_convierte_errores(abrir_api, monkeypatch):
    cliente, estado = await abrir_api()
    for cuerpo in ("{}", "[]", "{", 'null', '{"texto": "  "}', '{"texto": 2}'):
        respuesta = await cliente.post("/preguntar", data=cuerpo)
        assert respuesta.status == 400
        assert "error" in await respuesta.json()
    for error in (bot.GeminiError("sin respuesta"), httpx.ConnectError("sin respuesta")):
        monkeypatch.setattr(bot, "llamar_gemini", AsyncMock(side_effect=error))
        respuesta = await cliente.post("/preguntar", json={"texto": "real"})
        assert respuesta.status == 502
        assert await respuesta.json() == {"error": "sin respuesta"}
        assert estado.historiales == {}


async def test_demo_solo_en_modo_demo(abrir_api):
    normal, _ = await abrir_api()
    respuesta = await normal.post("/demo/foto")
    assert respuesta.status == 404
    assert "error" in await respuesta.json()
    demo, estado = await abrir_api(modo_demo=True)
    respuesta = await demo.post("/demo/foto")
    assert respuesta.status == 200
    item = await respuesta.json()
    assert item["id"] == 1
    assert item["origen"] == "telegram"
    assert item["texto"] == bot.RESPUESTA_DEMO
    assert estado.historiales[0][0]["parts"][1]["inlineData"]["mimeType"] == "image/jpeg"
