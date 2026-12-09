begin
    using HTTP, JSON3, Markdown

    # Edita estos valores si no usas BOT_URL y BOT_TOKEN.
    SERVIDOR = rstrip(==('/'), get(ENV, "BOT_URL", "http://127.0.0.1:8765"))
    TOKEN = get(ENV, "BOT_TOKEN", "")

    function pedir(metodo, ruta, cuerpo="")
        cabeceras = ["X-Token" => TOKEN, "Content-Type" => "application/json"]
        respuesta = HTTP.request(metodo, SERVIDOR * ruta, cabeceras, cuerpo; status_exception=false)
        datos = try
            JSON3.read(respuesta.body)
        catch
            respuesta.status == 200 && rethrow()
            error("Bot $(respuesta.status): respuesta sin JSON")
        end
        if respuesta.status != 200
            error("Bot $(respuesta.status): $(get(datos, :error, "error desconocido"))")
        end
        return datos
    end

    ULTIMO_ID = Ref(Int(pedir("GET", "/ultimo").id))

    function esperar(; maximo=600)
        maximo > 0 && isfinite(maximo) || error("maximo debe ser un número positivo y finito.")
        inicio = time_ns()
        while true
            restante = maximo - (time_ns() - inicio) / 1e9
            restante <= 0 && error("No llegaron resultados en $(maximo) s.")
            timeout = min(30, restante)
            datos = pedir("GET", "/esperar?despues=$(ULTIMO_ID[])&timeout=$(timeout)")
            if datos.nuevo
                ULTIMO_ID[] = Int(datos.id)
                return Markdown.parse(datos.texto)
            end
        end
    end

    function ultimo()
        datos = pedir("GET", "/ultimo")
        return Markdown.parse(something(datos.texto, "_(aún no hay resultados)_"))
    end

    preguntar(texto) = Markdown.parse(pedir("POST", "/preguntar", JSON3.write((; texto))).texto)
    reiniciar() = pedir("POST", "/reiniciar").ok
end
