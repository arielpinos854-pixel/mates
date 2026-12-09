import re

import pytest

from bot_telegram_gemini import limpiar_md, markdown_a_html, trocear_md


@pytest.mark.parametrize(("entrada", "esperado"), [
    (" $$ x^2 $$ ", "```math\nx^2\n```"),
    (r"\[ x + 1 \]", "```math\nx + 1\n```"),
    ("  texto  ", "texto"),
    ("```julia\ns = \"$$\"\n```", "```julia\ns = \"$$\"\n```"),
])
def test_limpiar_md(entrada, esperado):
    assert limpiar_md(entrada) == esperado


def test_html_escapa_y_formatea():
    entrada = "a < b & **negrita `x`** y `foo<&`\n```julia\nx < y && true\n```"
    assert markdown_a_html(entrada) == (
        "a &lt; b &amp; <b>negrita <code>x</code></b> y <code>foo&lt;&amp;</code>\n"
        '<pre><code class="language-julia">x &lt; y &amp;&amp; true\n</code></pre>'
    )


def test_trocear_bloque_de_800_lineas():
    lineas = [f"x{numero} < y && z" for numero in range(800)]
    trozos = trocear_md("```julia\n" + "\n".join(lineas) + "\n```")
    assert len(trozos) > 1
    recuperadas = []
    for trozo in trozos:
        assert len(trozo) <= 3000
        assert trozo.count("```") == 2
        assert trozo.startswith("```julia\n")
        assert len(markdown_a_html(trozo)) < 4096
        recuperadas.extend(trozo.splitlines()[1:-1])
    assert recuperadas == lineas


@pytest.mark.parametrize("caracter", ["x", "<", "&", "🙂"])
def test_trocear_linea_gigante(caracter):
    linea = caracter * 10_000
    trozos = trocear_md(linea)
    assert "".join(trozos) == linea
    assert all(len(trozo) <= 3000 for trozo in trozos)
    assert all(len(markdown_a_html(trozo).encode("utf-16-le")) // 2 < 4096 for trozo in trozos)


def test_trocear_linea_gigante_en_bloque():
    linea = "<" * 10_000
    trozos = trocear_md(f"```math\n{linea}\n```")
    assert all(re.fullmatch(r"```math\n<+\n```\n?", trozo) for trozo in trozos)
    assert "".join(trozo.splitlines()[1] for trozo in trozos) == linea
    assert all(len(markdown_a_html(trozo)) < 4096 for trozo in trozos)


def test_trocear_respuesta_vacia():
    assert trocear_md(" \n ") == ["(respuesta vacía)"]
