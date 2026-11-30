"""
Pruebas del agente para cuidadores y del servidor MCP (sin red, sin dataset, sin Huawei Cloud).

  1. Herramientas sobre una semana simulada: nodos, eventos, detalle, reporte de alerta, resumen.
  2. Acciones: "quien" lo pone el sistema, cerrar resetea el collar, pausar exige confirmación.
  3. Agente con un LLM falso que sigue un guion: usa herramientas, no puede pausar sin
     confirmación en un mensaje aparte, no puede hacerse pasar por otro contacto, y si el LLM
     no responde quedan /estado, /alertas y /resumen.
  4. Cliente ChatLLM contra un servidor HTTP local con formato OpenAI (como MaaS).
  5. Puente: mensajes de Telegram de contactos al agente; de desconocidos, ignorados.
  6. FunctionGraph: mensaje por webhook -> agente.
  7. Servidor MCP real por stdio (si está instalado el SDK de MCP): lista y llama herramientas,
     y el pedido de pausa queda en la cola que vacía el puente.

Uso: python nube/tests/test_agente.py
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

NUBE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NUBE))
sys.path.insert(0, str(NUBE / "puente"))
sys.path.insert(0, str(NUBE / "functiongraph"))
os.environ["GUARDLIFE_TZ"] = "America/Argentina/Buenos_Aires"
for k in ("GUARDLIFE_CONTACTS", "TELEGRAM_CHAT_ID", "MAAS_API_KEY", "TELEGRAM_BOT_TOKEN"):
    os.environ.pop(k, None)

from guardlife_ai.agent import Agent, ChatLLM, LLMError  # noqa: E402
from guardlife_ai.escalation import Escalator, JsonFileStore, window_key  # noqa: E402
from guardlife_ai.history import JsonlHistory, MemoryHistory, decision_record, make_record  # noqa: E402
from guardlife_ai.tools import TOOL_NAMES, CommandQueue, GuardLifeTools  # noqa: E402

results = {}


def check(name, ok, detail=""):
    results[name] = bool(ok)
    print(f"[{'OK' if ok else 'FALLA'}] {name} {detail}")


CONTACTS = [{"name": "Hija", "chat_id": "111"}, {"name": "Vecino", "chat_id": "222"}]
DEV = "guardlife-master-001"
T0 = 1_795_000_000.0  # un jueves de noviembre de 2026
DAY = 86400


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Outbox:
    def __init__(self):
        self.msgs = []

    def __call__(self, chat_id, text, buttons=None):
        self.msgs.append((chat_id, text))
        return {"sent": True}


def fake_result(action, prob, wid, outcome="fall_confirmed"):
    reason = {"alert": f"el modelo la clasifica como caída ({prob:.0%})",
              "no_alert": f"el modelo la descarta ({prob:.0%} < 50%)"}[action]
    return {"window_id": wid, "decision": {"action": action, "probability": prob, "collar_outcome": outcome,
                                           "reason": reason}}


def build_week(history=None):
    """Una semana: 2 impactos descartados, 1 caída atendida, 1 SOS sin respuesta del primero, cortes de enlace."""
    clock = Clock(T0)
    history = history or MemoryHistory()
    out = Outbox()
    esc = Escalator(CONTACTS, out, escalate_after_s=120, clock=clock)
    sent_cmds = []
    tools = GuardLifeTools(history, esc, lambda c: sent_cmds.append(c) or True, clock)

    def at(day, hh, mm=0):
        return T0 - 7 * DAY + day * DAY + hh * 3600 + mm * 60

    history.add(make_record({"type": "link", "paired": True}, DEV, at(0, 8)))
    history.add(make_record({"type": "status", "active": True}, DEV, at(0, 8, 1)))
    for day, hh, prob, wid in ((1, 10, 0.08, 1), (3, 17, 0.21, 2)):  # sentarse de golpe: descartados
        win = {"type": "window", "id": wid, "impact_ts_ms": 1000 * wid, "outcome": "false_alarm_not_still"}
        history.add(decision_record(fake_result("no_alert", prob, wid, "false_alarm_not_still"), win, DEV,
                                    at(day, hh)))
    # Caída el día 4 a las 15:20, la atiende la hija a los 45 s
    t_fall = at(4, 15, 20)
    win = {"type": "window", "id": 3, "impact_ts_ms": 500000, "outcome": "fall_confirmed"}
    history.add(make_record({"type": "event", "event": "impact_detected", "ts_ms": 500000, "peak_impact_svm_g": 3.4,
                             "peak_gyro_dps": 240.0}, DEV, t_fall - 3))
    history.add(make_record({"type": "event", "event": "fall_confirmed", "ts_ms": 502500, "peak_impact_svm_g": 3.4,
                             "peak_gyro_dps": 240.0, "tilt_change_deg": 71.0}, DEV, t_fall - 0.5))
    rec_fall = history.add(decision_record(fake_result("alert", 0.97, 3), win, DEV, t_fall))
    clock.t = t_fall
    inc_fall = esc.open_incident("fall", DEV, window_key(DEV, win), "Ventana: 3", ref=rec_fall["id"])
    clock.t = t_fall + 45
    esc.acknowledge(inc_fall["id"], "Hija")
    clock.t = t_fall + 900
    esc.resolve(inc_fall["id"], "Hija")
    # Corte de enlace el día 5 (10 min)
    history.add(make_record({"type": "link", "paired": False}, DEV, at(5, 2)))
    history.add(make_record({"type": "link", "paired": True}, DEV, at(5, 2, 10)))
    # SOS el día 6 a las 21:00: la hija no responde, escala al vecino, que atiende a los 150 s
    t_sos = at(6, 21)
    rec_sos = history.add(make_record({"type": "event", "event": "sos", "state": "idle", "ts_ms": 900000}, DEV, t_sos))
    clock.t = t_sos
    inc_sos = esc.open_incident("sos", DEV, f"{DEV}:sos:900000", "Pulsación larga", ref=rec_sos["id"])
    clock.t = t_sos + 120
    esc.tick()
    clock.t = t_sos + 150
    esc.acknowledge(inc_sos["id"], "Vecino")
    clock.t = T0
    return {"tools": tools, "esc": esc, "history": history, "clock": clock, "cmds": sent_cmds, "out": out,
            "inc_fall": inc_fall["id"], "inc_sos": inc_sos["id"], "rec_fall": rec_fall["id"], "rec_sos": rec_sos["id"]}


def test_tools():
    w = build_week()
    tools = w["tools"]
    n = tools.listar_nodos()["nodos"]
    check("listar_nodos: un collar, enlace conectado, detección activa, una alerta sin cerrar en curso",
          len(n) == 1 and n[0]["enlace"] == "conectado" and n[0]["deteccion"] == "activa"
          and n[0]["alertas_sin_atender"] == 0, str(n[0]))
    ev = tools.eventos_recientes(horas=24 * 8)["eventos"]
    tipos = [e["tipo"] for e in ev]
    check("eventos_recientes: sin pasos intermedios del collar",
          not any("impact_detected" in t for t in tipos) and any("SOS" in t for t in tipos)
          and sum(t == "impacto analizado" for t in tipos) == 3, f"({len(ev)} eventos)")
    check("eventos_recientes: incluir_todo muestra los intermedios",
          any("impact_detected" in e["tipo"] for e in tools.eventos_recientes(24 * 8, True)["eventos"]))
    check("eventos_recientes: filtra por horas", tools.eventos_recientes(horas=24)["cantidad"] == 1)

    d = tools.detalle_evento(w["rec_fall"])
    check("detalle_evento: valores del collar y alerta asociada",
          d["probabilidad_caida"] == 0.97 and d["alerta"]["id"] == w["inc_fall"]
          and any(e["cambio_inclinacion_grados"] == 71.0 for e in d["eventos_del_collar"]))
    check("detalle_evento: id inexistente", "error" in tools.detalle_evento("r-1-0000"))

    r = tools.reporte_incidente(w["inc_sos"])
    check("reporte SOS: avisó a Hija y después a Vecino, que atendió en 2 min 30 s",
          r["avisados_en_orden"] == ["Hija", "Vecino"] and r["atendio"] == "Vecino"
          and r["tiempo_hasta_atender"] == "2 min 30 s", str({k: r[k] for k in ("avisados_en_orden", "atendio",
                                                                                 "tiempo_hasta_atender")}))
    r = tools.reporte_incidente(w["inc_fall"])
    check("reporte caída: confianza del modelo, quién resolvió, línea de tiempo",
          r["origen"]["probabilidad_caida"] == 0.97 and r["resolvio"] == "Hija"
          and [x["accion"] for x in r["linea_de_tiempo"]][:2] == ["notify", "acknowledged"])
    check("reporte: corte de enlace cerca (±10 min) no aparece si fue otro día", r["cortes_de_enlace_cerca"] == [])

    s = tools.resumen(dias=7)
    ok = (s["impactos_analizados"] == 3 and s["alertas_collar_e_ia"] == 1
          and s["impactos_sin_alerta"] == 2 and s["sos"] == 1 and s["cortes_de_enlace"] == 1
          and s["alertas_a_contactos"] == 2 and s["alertas_que_nadie_atendio"] == 0
          and s["respuesta_mas_lenta"] == "2 min 30 s" and s["respuesta_promedio"] == "1 min 38 s")
    check("resumen: números de la semana", ok, json.dumps(s, ensure_ascii=False))

    check("reconocer_alerta: ya atendida -> no hace nada", not tools.reconocer_alerta(w["inc_sos"], "Hija")["ok"])
    c = tools.cerrar_alerta(w["inc_sos"], "Vecino")
    check("cerrar_alerta: resuelve y manda reset_alert", c["ok"] and w["cmds"] == [{"cmd": "reset_alert"}])
    p = tools.pausar_nodo()
    check("pausar_nodo sin confirmar: solo advierte", not p["ok"] and p["necesita_confirmacion"]
          and len(w["cmds"]) == 1)
    tools.pausar_nodo(confirmar=True)
    tools.activar_nodo()
    check("pausar/activar mandan set_active", w["cmds"][1:] == [{"cmd": "set_active", "value": False},
                                                                {"cmd": "set_active", "value": True}])
    t2 = GuardLifeTools(MemoryHistory(), None, None)
    check("sin camino al Master: lo dice, no rompe", isinstance(t2.activar_nodo()["ok"], bool)
          and not t2.activar_nodo()["ok"])


class ScriptLLM:
    """LLM falso: cada paso devuelve lo que diga el guion; guarda lo que recibió."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def __call__(self, messages, tools):
        self.calls.append([dict(m) for m in messages])
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            return {"role": "assistant", "content": step}
        return {"role": "assistant", "content": None,
                "tool_calls": [{"id": f"c{i}", "type": "function",
                                "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(step)]}


def tool_results(llm):
    return [json.loads(m["content"]) for m in llm.calls[-1] if m["role"] == "tool"]


def test_agent():
    w = build_week()
    llm = ScriptLLM([[("resumen", {"dias": 7})], "Fue una semana tranquila: 1 caída y 1 SOS, los dos atendidos."])
    a = Agent(w["tools"], llm)
    ans = a.reply("111", "¿cómo estuvo la semana?", "Hija")
    res = tool_results(llm)
    check("agente: usa la herramienta y responde con su resultado",
          ans.startswith("Fue una semana") and res and res[0]["sos"] == 1)
    sysmsg = llm.calls[0][0]["content"]
    check("agente: prompt con límites (no decide alertas, no diagnostica, quién escribe)",
          "no decidís si se manda una alerta" in sysmsg and "diagnósticos" in sysmsg and "Hija" in sysmsg)
    check("agente: las herramientas del modelo son las 10", len(TOOL_NAMES) == 10)

    llm2 = ScriptLLM(["Me preguntaste por la semana."])
    a.llm = llm2
    a.reply("111", "¿qué te pregunté recién?", "Hija")
    check("agente: recuerda la charla del mismo chat", any(m["content"] == "¿cómo estuvo la semana?"
                                                          for m in llm2.calls[0] if m["role"] == "user"))
    llm3 = ScriptLLM(["Hola"])
    a.llm = llm3
    a.reply("222", "hola", "Vecino")
    check("agente: no mezcla chats", not any("semana" in (m.get("content") or "") for m in llm3.calls[0][1:]))

    # El modelo intenta reconocer una alerta en nombre de otro
    w2 = build_week()
    inc = w2["esc"].open_incident("sos", DEV, f"{DEV}:sos:1", "x")
    llm = ScriptLLM([[("reconocer_alerta", {"id": inc["id"], "quien": "Médico"})], "Listo, quedó a tu nombre."])
    Agent(w2["tools"], llm).reply("222", "decí que la atiendo yo", "Vecino")
    check("agente: 'quien' es siempre el que escribe", w2["esc"].get(inc["id"])["acknowledged_by"] == "Vecino")

    # Pausa: el modelo intenta pausar directo -> no; muestra advertencia; "sí" en el mensaje siguiente -> pausa
    w3 = build_week()
    llm = ScriptLLM([[("pausar_nodo", {"confirmar": True})], "Ojo: sin detección no avisa. ¿Confirmás?",
                     [("pausar_nodo", {"confirmar": True})], "Listo, la pausé."])
    ag = Agent(w3["tools"], llm)
    ag.reply("111", "pausá la detección que se va a bañar", "Hija")
    first = tool_results(llm)
    check("agente: no puede pausar sin confirmación aparte", w3["cmds"] == [] and first[0]["necesita_confirmacion"])
    ag.reply("111", "sí, dale", "Hija")
    check("agente: con 'sí' en el mensaje siguiente, pausa", w3["cmds"] == [{"cmd": "set_active", "value": False}])

    w4 = build_week()
    llm = ScriptLLM([[("pausar_nodo", {})], "¿Confirmás?", "Ok.", [("pausar_nodo", {"confirmar": True})], "x"])
    ag = Agent(w4["tools"], llm)
    ag.reply("111", "pausala", "Hija")
    ag.reply("111", "¿cuánto dura la batería?", "Hija")  # otra cosa: la advertencia vence
    ag.reply("111", "sí", "Hija")
    check("agente: la confirmación vale solo para el mensaje siguiente", w4["cmds"] == [])

    llm = ScriptLLM([LLMError("HTTP 401")])
    ans = Agent(w["tools"], llm).reply("111", "¿cómo está?", "Hija")
    check("agente: si el LLM falla, lo dice y ofrece los comandos", "/resumen" in ans and "Las alertas siguen" in ans)
    no_llm = Agent(w["tools"], ScriptLLM([]))
    r = no_llm.reply("111", "/resumen", "Hija")
    check("/resumen sin LLM", "SOS: 1" in r and "Impactos analizados: 3" in r, r.replace("\n", " | "))
    check("/estado y /alertas sin LLM", "enlace conectado" in no_llm.reply("111", "/estado")
          and "atendió Vecino" in no_llm.reply("111", "/alertas@GuardLifeBot"))
    loop = ScriptLLM([[("listar_nodos", {})]] * 10)
    ans = Agent(w["tools"], loop, max_steps=3).reply("111", "?", "Hija")
    check("agente: corta si el modelo no termina", len(loop.calls) == 3 and "No llegué" in ans)
    bad = ScriptLLM([[("borrar_todo", {}), ("detalle_evento", {"idd": "x"})], "No pude."])
    Agent(w["tools"], bad).reply("111", "?", "Hija")
    rs = tool_results(bad)
    check("agente: herramienta inexistente o argumentos malos -> error, no excepción",
          "error" in rs[0] and "error" in rs[1])


def test_chat_llm():
    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.update(path=self.path, auth=self.headers.get("Authorization"), body=body)
            out = {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "resumen", "arguments": "{\"dias\": 7}"}}]}}]}
            data = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    llm = ChatLLM("k-123", f"http://127.0.0.1:{srv.server_port}/openai/v1", "deepseek-v3.2", timeout=5)
    msg = llm([{"role": "user", "content": "hola"}], [{"type": "function", "function": {"name": "resumen"}}])
    srv.shutdown()
    check("ChatLLM: formato OpenAI (ruta, Bearer, model, tools)",
          seen["path"] == "/openai/v1/chat/completions" and seen["auth"] == "Bearer k-123"
          and seen["body"]["model"] == "deepseek-v3.2" and seen["body"]["tools"]
          and msg["tool_calls"][0]["function"]["name"] == "resumen")
    try:
        ChatLLM(api_key=None)([], [])
        check("ChatLLM: sin MAAS_API_KEY avisa", False)
    except LLMError:
        check("ChatLLM: sin MAAS_API_KEY avisa", True)


def test_bridge_and_history():
    import serial_bridge
    with tempfile.TemporaryDirectory() as d:
        h = JsonlHistory(Path(d) / "h.jsonl")
        w = build_week(h)
        with open(Path(d) / "h.jsonl", "a", encoding="utf-8") as f:
            f.write('{"id": "cortado", "t": 1')  # línea cortada por un corte de luz
        h2 = JsonlHistory(Path(d) / "h.jsonl")
        check("historial JSONL: otra instancia lo lee y saltea líneas rotas (y lo siguiente no se pierde)",
              len(h2.all()) == len(w["history"].all()) and h2.get(w["rec_fall"]) is not None)

        # SOS por el puente: queda en el historial una vez, con la alerta enlazada
        import types
        serial_bridge._seen_sos.clear()
        args = types.SimpleNamespace(local=True, device_id=DEV)
        for _ in range(3):
            serial_bridge.handle({"type": "event", "event": "sos", "state": "idle", "ts_ms": 123}, args, None,
                                 lambda x: None, w["esc"], h)
        serial_bridge.handle({"type": "status", "active": False}, args, None, lambda x: None, w["esc"], h)
        serial_bridge.handle({"type": "sample", "seq": 1}, args, None, lambda x: None, w["esc"], h)
        sos = [r for r in h.all() if r.get("ts_ms") == 123]
        inc = w["tools"]._incident_for_ref(sos[0]["id"]) if sos else None
        check("puente: SOS una vez en el historial, enlazado a su alerta", len(sos) == 1 and inc is not None)
        check("puente: guarda estado, no muestras", h.all()[-1]["type"] == "status"
              and not any(r["type"] == "sample" for r in h.all()))

    sent = []
    serial_bridge.send_telegram = lambda token, chat, text, **k: sent.append((chat, text)) or {"sent": True}
    w = build_week()
    ag = Agent(w["tools"], ScriptLLM(["Está todo bien."]))
    logged = []
    serial_bridge.on_message(ag, w["esc"], {"chat_id": "999", "text": "hola", "from_name": "X"}, "t", logged.append)
    check("puente: mensaje de un chat que no es contacto -> ignorado", sent == [])
    serial_bridge.on_message(ag, w["esc"], {"chat_id": "111", "text": "¿cómo está?", "from_name": "Ana"}, "t",
                             logged.append)
    check("puente: mensaje de un contacto -> responde el agente", sent == [("111", "Está todo bien.")])


def test_functiongraph():
    import index
    sent = []
    index.send_telegram = lambda token, chat, text, **k: sent.append((chat, text)) or {"sent": True}
    with tempfile.TemporaryDirectory() as d:
        ctx_env = {"GUARDLIFE_CONTACTS": json.dumps(CONTACTS), "GUARDLIFE_STATE_FILE": str(Path(d) / "s.json"),
                   "GUARDLIFE_HISTORY_FILE": str(Path(d) / "h.jsonl")}

        class Ctx:
            def getUserData(self, k):
                return ctx_env.get(k)

        def ev(content):
            return {"resource": "device.message", "notify_data": {"header": {"device_id": DEV},
                                                                  "body": {"name": content["type"],
                                                                           "content": content}}}

        index.handler(ev({"type": "status", "active": True}), Ctx())
        for _ in range(3):
            index.handler(ev({"type": "event", "event": "sos", "state": "idle", "ts_ms": 77}), Ctx())
        lines = [json.loads(x) for x in open(Path(d) / "h.jsonl", encoding="utf-8")]
        check("FunctionGraph: guarda estado y un solo SOS en el historial",
              [r["type"] for r in lines] == ["status", "event"])

        def msg(chat, text):
            return {"httpMethod": "POST", "headers": {}, "body": json.dumps(
                {"update_id": 5, "message": {"chat": {"id": int(chat)}, "from": {"first_name": "Ana"}, "text": text}})}

        r = json.loads(index.handler(msg("999", "/resumen"), Ctx())["body"])
        check("FunctionGraph: mensaje de desconocido -> ignorado", r.get("ignored") and sent == [])
        r = json.loads(index.handler(msg("111", "/resumen"), Ctx())["body"])
        check("FunctionGraph: /resumen por webhook lo contesta el agente", r.get("agent") and sent
              and "SOS: 1" in sent[-1][1])
        r = json.loads(index.handler(msg("111", "¿cómo está?"), Ctx())["body"])
        check("FunctionGraph: sin MAAS_API_KEY responde igual (avisa y ofrece comandos)",
              "MAAS_API_KEY" in sent[-1][1] and "/resumen" in sent[-1][1])


async def _mcp_session(params, fn):
    try:
        from mcp.client import Client  # mcp 2.x
        async with Client(params) as c:
            return await fn(c)
    except ImportError:
        from mcp import ClientSession  # mcp 1.x
        from mcp.client.stdio import stdio_client
        async with stdio_client(params) as (r, wr), ClientSession(r, wr) as s:
            await s.initialize()
            return await fn(s)


def _payload(res):
    sc = getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)
    if isinstance(sc, dict):
        return sc.get("result", sc) if set(sc) == {"result"} else sc
    return json.loads(res.content[0].text)


def test_mcp_server():
    try:
        from mcp import StdioServerParameters
    except ImportError:
        print("[--] servidor MCP: no está instalado el SDK (pip install mcp); se saltea")
        return
    with tempfile.TemporaryDirectory() as d:
        h = JsonlHistory(Path(d) / "h.jsonl")
        w = build_week(h)
        Path(d, "s.json").write_text(json.dumps(w["esc"].store.load()))
        env = {**os.environ, "GUARDLIFE_HISTORY": str(Path(d) / "h.jsonl"), "GUARDLIFE_STATE": str(Path(d) / "s.json"),
               "GUARDLIFE_COMMANDS": str(Path(d) / "c.json"), "GUARDLIFE_CONTACTS": json.dumps(CONTACTS)}
        params = StdioServerParameters(command=sys.executable, args=[str(NUBE / "mcp_server" / "server.py")], env=env)

        async def run(c):
            tools = await c.list_tools()
            names = sorted(t.name for t in tools.tools)
            inc = _payload(await c.call_tool("incidentes", {"horas": 24 * 30}))
            warn = _payload(await c.call_tool("pausar_nodo", {}))
            done = _payload(await c.call_tool("pausar_nodo", {"confirmar": True}))
            return names, inc, warn, done

        names, inc, warn, done = asyncio.run(asyncio.wait_for(_mcp_session(params, run), 60))
        check("MCP: expone las 10 herramientas", names == sorted(TOOL_NAMES), str(names))
        check("MCP: lee los incidentes que dejó el puente", inc["cantidad"] == 2)
        check("MCP: pausar sin confirmar solo advierte", warn["necesita_confirmacion"])
        q = CommandQueue(JsonFileStore(Path(d) / "c.json")).pop_all()
        check("MCP: el pedido confirmado queda en la cola del puente",
              done["ok"] and q == [{"cmd": "set_active", "value": False}])


def main():
    test_tools()
    test_agent()
    test_chat_llm()
    test_bridge_and_history()
    test_functiongraph()
    test_mcp_server()
    ok = all(results.values())
    print(f"\nRESULTADO: {'OK' if ok else 'HAY FALLAS'} ({sum(results.values())}/{len(results)})")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
