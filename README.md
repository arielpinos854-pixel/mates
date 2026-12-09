# Telegram → Gemini → Julia

Envía una foto o un texto a tu bot de Telegram. Gemini devuelve Markdown con matemáticas, el servidor lo guarda en una cola y Julia lo muestra en Pluto. Puedes continuar la conversación desde Telegram o desde Pluto.

```mermaid
flowchart LR
    T[Telegram] -->|Foto o texto| P[Servidor Python]
    P <-->|Historial y respuesta| G[Gemini REST]
    P -->|Respuesta opcional| T
    P -->|Markdown| C[Cola en memoria]
    C --> A[API HTTP]
    A <-->|Consultas| J[Notebook de Pluto]
```

## Instalación local

Necesitas Python 3.10 o superior. Ejecuta los comandos en la carpeta del proyecto.

### PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

### macOS y Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
test -f .env || cp .env.example .env
```

### Configuración del bot

En los ejemplos siguientes, usa el Python de tu `.venv` si no has activado el entorno. En el equipo donde se creó el proyecto, el Python portátil está en `.herramientas\python\tools\python.exe` y `.venv` ya está preparado.

1. Abre [@BotFather](https://t.me/BotFather) en Telegram, envía `/newbot` y sigue sus indicaciones. Escribe el token en `TELEGRAM_TOKEN` dentro de `.env`.
2. Crea una clave en [Google AI Studio](https://aistudio.google.com/apikey) y escribe el valor en `GEMINI_API_KEY` dentro de `.env`.
3. Ejecuta `python scripts/verificar.py` para comprobar ambas credenciales y `python bot_telegram_gemini.py` para arrancar. Detén el proceso con Ctrl+C.
4. Abre tu bot y envía `/id`. Guarda el número en `ALLOWED_USER_IDS` dentro de `.env` y reinicia el servidor. `/start` muestra la ayuda y `/reiniciar` borra el historial del chat.
5. Carga la celda en Pluto antes de enviar la primera foto que quieras recoger con `esperar()`.

```console
python -m pytest
python scripts/verificar.py --solo-demo
```

`--solo-demo` arranca un servidor de prueba en un puerto local libre, consulta la API por HTTP y lo detiene. Para comprobar las credenciales y la API demo en una ejecución, usa `python scripts/verificar.py --api`. Si Gemini devuelve 404 para un modelo, revisa la lista que consulta el diagnóstico y actualiza `GEMINI_MODELS` con un modelo disponible para tu clave.

## Variables de entorno

| Variable | Valor por defecto | Uso |
| --- | --- | --- |
| `TELEGRAM_TOKEN` | Vacío | Token de @BotFather, obligatorio en modo real. |
| `GEMINI_API_KEY` | Vacío | Clave de Google AI Studio, obligatoria en modo real. |
| `GEMINI_MODELS` | `gemini-3.5-flash-lite` | Nombres separados por comas y en orden de respaldo ante errores reintentables. |
| `ALLOWED_USER_IDS` | Vacío | IDs de Telegram separados por comas. Si está vacío, cualquier usuario puede usar el bot. `/id` siempre está disponible. |
| `API_HOST` | `127.0.0.1` | Dirección de escucha de la API. |
| `API_PORT` | `8765` | Puerto de escucha de la API. |
| `API_TOKEN` | Vacío | Exige `X-Token` en la API, con excepción de `/salud`. |
| `RESPONDER_TELEGRAM` | `1` | Con `0`, el bot responde «✔ Enviado a Julia.» tras publicar el resultado. |
| `MODO_DEMO` | `0` | Con `1`, solo se ejecuta la API con Gemini simulado y se habilita `POST /demo/foto`. |

## Cliente de Pluto

1. Abre un notebook de Pluto y pega el contenido de [`julia/cliente_pluto.jl`](julia/cliente_pluto.jl) en una sola celda. Pluto podrá resolver `HTTP` y `JSON3`. `Markdown` forma parte de Julia.
2. La celda lee `BOT_URL` y `BOT_TOKEN` del entorno en el que arrancas Pluto. La URL local predeterminada es `http://127.0.0.1:8765`. Si configuraste `API_TOKEN` en `.env`, pasa ese valor al proceso de Pluto como `BOT_TOKEN`. Mantén el valor fuera del notebook. Ajusta `BOT_URL` si usas un puerto diferente o Fly.io.
3. Una vez ejecutada la celda, manda una foto o texto al bot. Ejecuta las llamadas que necesites en celdas de Pluto.

```julia
esperar()             # Recoge en orden el próximo resultado de Telegram.
ultimo()              # Muestra lo último publicado, sin avanzar el cursor.
preguntar("sigue")    # Continúa la conversación activa y devuelve el Markdown.
reiniciar()           # Borra todos los historiales del servidor.
```

`esperar(; maximo=600)` espera hasta diez minutos por defecto. Toma como punto de partida el ID disponible al ejecutar la celda. Si quieres revisar un resultado anterior a la carga, usa `ultimo()`.

## Despliegue en Fly.io

1. Crea una app de Fly y sustituye `TU-APP` en `fly.toml` por su nombre.
2. Configura las credenciales y el acceso como secretos de la app.

   ```sh
   fly secrets set TELEGRAM_TOKEN=... GEMINI_API_KEY=... API_TOKEN=... ALLOWED_USER_IDS=...
   ```

3. Despliega y verifica que quede una sola máquina. Dos instancias que hagan polling con el mismo token provocan un error «Conflict» en Telegram.

   ```sh
   fly deploy --ha=false
   fly scale count 1
   fly status
   ```

La configuración escucha en el puerto interno 8080, comprueba `/salud` y mantiene la máquina encendida. Usa `https://TU-APP.fly.dev` como `BOT_URL` si expones la API. Para usar solo la red privada, configura `API_HOST = "::"` en `fly.toml` para escuchar en IPv6, elimina las IP públicas asignadas a la app y abre el túnel con `fly proxy 8765:8080`. En ese caso Pluto puede usar `http://127.0.0.1:8765` mientras el túnel esté abierto. [Configuración de Fly.io](https://fly.io/docs/reference/configuration/) · [Comando fly proxy](https://fly.io/docs/flyctl/proxy/)

## Seguridad y límites

- Mantén `.env` fuera de Git. Si se filtra una clave, revócala en @BotFather o Google AI Studio y actualiza el valor local y el secreto de Fly que corresponda.
- Configura `ALLOWED_USER_IDS` y `API_TOKEN` si otras personas pueden acceder al bot o la API. La API puede usar el historial del chat que contactó al bot más recientemente, así que limita quién recibe el token HTTP.
- Telegram y Google procesan las imágenes que envías. Cada imagen puede ocupar hasta 14 MiB. Se conservan hasta ocho intercambios y una imagen por chat.
- Se guardan los últimos 50 resultados. La cola, los IDs y los historiales residen en memoria y se pierden al reiniciar el proceso. Vuelve a ejecutar la celda de Pluto cuando se reinicie el servidor para volver a leer el cursor.
