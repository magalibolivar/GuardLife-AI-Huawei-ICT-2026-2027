"""
Pruebas del SOS y del escalamiento de alertas (sin red, sin dataset, sin Huawei Cloud).

  1. Escalator: aviso al primer contacto, escalamiento por tiempo, "nadie confirmó",
     "Lo atiendo" frena, "Resuelto" cierra, chats ajenos ignorados, SOS repetido
     contado una vez, misma clave tras un reinicio = incidente nuevo.
  2. Estado en archivo: otra instancia retoma el incidente (como FunctionGraph).
  3. Puente: SOS del collar (3 envíos) -> un incidente; botón "Resuelto" -> reset_alert al Master.
  4. FunctionGraph: SOS por IoTDA, temporizador que escala y webhook de Telegram (con secret).

Uso: python nube/tests/test_escalation.py
"""
import base64
import json
import os
import sys
import tempfile
import types
from pathlib import Path

NUBE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NUBE))
sys.path.insert(0, str(NUBE / "puente"))
sys.path.insert(0, str(NUBE / "functiongraph"))

from guardlife_ai.escalation import (ACKNOWLEDGED, RESOLVED, UNANSWERED, Escalator,  # noqa: E402
                                     JsonFileStore, incident_id, parse_contacts)

results = {}


def check(name, ok, detail=""):
    results[name] = bool(ok)
    print(f"[{'OK' if ok else 'FALLA'}] {name} {detail}")


CONTACTS = [{"name": "Hija", "chat_id": "111"}, {"name": "Vecino", "chat_id": "222"},
            {"name": "Médico", "chat_id": "333"}]


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Outbox:
    def __init__(self):
        self.msgs = []

    def __call__(self, chat_id, text, buttons=None):
        self.msgs.append({"chat_id": chat_id, "text": text, "buttons": buttons})
        return {"sent": True}

    def to(self, chat_id):
        return [m for m in self.msgs if m["chat_id"] == chat_id]


def test_escalator():
    clock, out = Clock(), Outbox()
    esc = Escalator(CONTACTS, out, escalate_after_s=120, clock=clock)

    inc = esc.open_incident("sos", "collar-1", "collar-1:sos:5000", "botón")
    check("abre incidente y avisa solo al primer contacto",
          inc and len(out.msgs) == 1 and out.msgs[0]["chat_id"] == "111")
    b = out.msgs[0]["buttons"]
    check("botones Lo atiendo / Resuelto, callback_data <= 64 bytes",
          [d for _, d in b] == [f"ack:{inc['id']}", f"res:{inc['id']}"] and all(len(d.encode()) <= 64 for _, d in b))

    # SOS repetido 3 veces por el collar (mismo ts_ms)
    dup = [esc.open_incident("sos", "collar-1", "collar-1:sos:5000") for _ in range(2)]
    check("SOS repetido (mismo ts_ms) no abre otro incidente", dup == [None, None] and len(out.msgs) == 1)

    clock.t += 119
    check("antes de 120 s no escala", esc.tick() == [] and len(out.msgs) == 1)
    clock.t += 1
    a = esc.tick()
    check("a los 120 s escala al segundo contacto",
          len(a) == 1 and a[0]["to"] == "Vecino" and "no respondió Hija" in out.to("222")[0]["text"])
    clock.t += 120
    esc.tick()
    check("después, al tercero", len(out.to("333")) == 1 and esc.get(inc["id"])["level"] == 2)
    clock.t += 120
    esc.tick()
    check("si nadie responde: 'nadie confirmó' a todos",
          esc.get(inc["id"])["state"] == UNANSWERED
          and all("Nadie confirmó" in out.to(c["chat_id"])[-1]["text"] for c in CONTACTS))
    n = len(out.msgs)
    clock.t += 600
    check("no repite el 'nadie confirmó'", esc.tick() == [] and len(out.msgs) == n)

    r = esc.handle_callback(f"ack:{inc['id']}", "999", "Extraño")
    check("botón desde un chat que no es contacto: ignorado", not r["ok"] and esc.get(inc["id"])["state"] == UNANSWERED)
    r = esc.handle_callback(f"ack:{inc['id']}", "222", "Juan")
    check("'Lo atiendo' tarde (tras 'nadie confirmó') igual vale y avisa a todos",
          r["ok"] and esc.get(inc["id"])["state"] == ACKNOWLEDGED
          and all("Juan atiende" in out.to(c["chat_id"])[-1]["text"] for c in CONTACTS))

    # Incidente nuevo: lo atienden enseguida
    inc2 = esc.open_incident("fall", "collar-1", "collar-1:window:9000:3", "Ventana: 3")
    r = esc.handle_callback(f"ack:{inc2['id']}", "111", "Ana")
    check("'Lo atiendo' frena el escalamiento", r["ok"] and esc.get(inc2["id"])["state"] == ACKNOWLEDGED)
    clock.t += 1000
    acts = esc.tick()
    check("atendido: no escala", all(x["id"] != inc2["id"] for x in acts) and esc.get(inc2["id"])["level"] == 0)
    r2 = esc.handle_callback(f"ack:{inc2['id']}", "111", "Ana")
    check("doble 'Lo atiendo': el segundo no hace nada", not r2["ok"])
    r = esc.handle_callback(f"res:{inc2['id']}", "111", "Ana")
    check("'Resuelto' cierra", r["ok"] and esc.get(inc2["id"])["state"] == RESOLVED)
    check("resuelto: no se puede reabrir con botones", not esc.handle_callback(f"ack:{inc2['id']}", "111")["ok"])
    check("botón desconocido", not esc.handle_callback("xyz:1", "111")["ok"])

    # Tras un reinicio el collar puede repetir ts_ms: pasado el margen es otro incidente
    clock.t += 3600
    inc3 = esc.open_incident("sos", "collar-1", "collar-1:sos:5000")
    check("misma clave tras un reinicio = incidente nuevo", inc3 is not None and inc3["id"] != inc["id"])

    check("sin contactos no abre nada", Escalator([], out).open_incident("sos", "x", "k") is None)
    check("contactos: lista JSON o un chat_id suelto",
          len(parse_contacts(json.dumps(CONTACTS))) == 3 and parse_contacts("123")[0]["chat_id"] == "123")

    # Sin Internet: el aviso queda pendiente, se reintenta y no escala hasta que alguien lo recibe
    net = {"up": False}
    outbox = Outbox()

    def flaky(chat_id, text, buttons=None):
        if not net["up"]:
            raise RuntimeError("sin red")
        return outbox(chat_id, text, buttons)

    off = Escalator(CONTACTS, flaky, escalate_after_s=120, clock=clock, retry_s=30)
    t0 = clock.t
    inc4 = off.open_incident("sos", "c", "c:sos:1")
    check("sin red: el aviso queda pendiente", inc4["pending"] and inc4["history"][0]["sent"] is False)
    clock.t = t0 + 20
    check("sin red: no reintenta antes de retry_s", off.tick() == [])
    clock.t = t0 + 300
    a1 = off.tick()
    check("sin red: reintenta pero no escala (nadie lo vio)",
          len(a1) == 1 and a1[0]["action"] == "retry" and off.get(inc4["id"])["level"] == 0
          and off.get(inc4["id"])["pending"])
    net["up"] = True
    clock.t = t0 + 340
    a2 = off.tick()
    first = outbox.to("111")
    check("vuelve la red: sale al primer contacto, aclarando la demora",
          len(a2) == 1 and a2[0]["sent"] and len(first) == 1 and "se demoró por falta de conexión" in first[0]["text"]
          and not off.get(inc4["id"])["pending"])
    clock.t = t0 + 340 + 119
    check("el tiempo para escalar corre desde que se entregó", off.tick() == [])
    clock.t = t0 + 340 + 121
    check("después escala normal", off.tick()[0]["action"] == "escalate" and len(outbox.to("222")) == 1)


def test_alert_flow():
    """El collar avisa al instante; la IA suma una nota o abre su propia alerta."""
    from guardlife_ai.alerts import on_collar_fall, on_window_decision
    from guardlife_ai.policy import decide

    clock, out = Clock(), Outbox()
    esc = Escalator(CONTACTS, out, escalate_after_s=120, clock=clock)
    ev = {"type": "event", "event": "fall_confirmed", "ts_ms": 12500}
    r = on_collar_fall(esc, "c", ev)
    check("collar confirma: alerta al instante, sin esperar a la IA",
          r["incident"] and len(out.msgs) == 1 and "el collar la confirmó" in out.msgs[0]["text"])
    check("evento repetido: una sola alerta", on_collar_fall(esc, "c", ev)["duplicate"] and len(out.msgs) == 1)
    win = {"type": "window", "id": 7, "impact_ts_ms": 10000, "outcome": "fall_confirmed"}
    a = on_window_decision(esc, "c", win, decide(0.93, "fall_confirmed", 0.5), 7)
    inc = esc.get(r["incident"])
    check("la ventana suma la opinión de la IA a la misma alerta",
          a.get("annotated") and len(esc.incidents()) == 1 and "La IA coincide" in out.msgs[-1]["text"]
          and inc["ai_action"] == "alert")

    ev2 = {"type": "event", "event": "fall_confirmed", "ts_ms": 52500}
    r2 = on_collar_fall(esc, "c", ev2)
    clock.t += 130
    esc.tick()  # escala al vecino
    n = len(out.msgs)
    win2 = {"type": "window", "id": 8, "impact_ts_ms": 50000, "outcome": "fall_confirmed"}
    on_window_decision(esc, "c", win2, decide(0.1, "fall_confirmed", 0.5), 8)
    notes = out.msgs[n:]
    check("IA dudosa: la alerta sigue abierta y la nota llega a todos los avisados",
          esc.get(r2["incident"])["state"] == "open" and {m["chat_id"] for m in notes} == {"111", "222"}
          and all("dudosa" in m["text"] for m in notes))

    n_inc = len(esc.incidents())
    win3 = {"type": "window", "id": 9, "impact_ts_ms": 90000, "outcome": "fall_confirmed"}
    r3 = on_window_decision(esc, "c", win3, decide(0.2, "fall_confirmed", 0.5), 9)
    check("sin evento del collar, la ventana confirmada abre la alerta igual (no se silencia)",
          r3["incident"] and len(esc.incidents()) == n_inc + 1)
    win4 = {"type": "window", "id": 10, "impact_ts_ms": 130000, "outcome": "false_alarm_not_still"}
    r4 = on_window_decision(esc, "c", win4, decide(0.8, "false_alarm_not_still", 0.5), 10)
    check("el collar la descartó pero la IA ve una caída: alerta propia de la IA",
          r4["incident"] and esc.get(r4["incident"])["kind"] == "fall_ai")
    win5 = {"type": "window", "id": 11, "impact_ts_ms": 170000, "outcome": "false_alarm_not_still"}
    r5 = on_window_decision(esc, "c", win5, decide(0.2, "false_alarm_not_still", 0.5), 11)
    check("los dos la descartan: sin alerta", r5["incident"] is None and len(esc.incidents()) == n_inc + 2)

    # IA del collar (edge_ai.c): avisa al instante; la nube suma su nota y nunca la apaga
    n_inc = len(esc.incidents())
    ai_ev = {"type": "event", "event": "ai_fall", "ts_ms": 212500}
    r6 = on_collar_fall(esc, "c", ai_ev)
    inc6 = esc.get(r6["incident"])
    check("ai_fall del collar: alerta al instante con su propio título",
          inc6["kind"] == "fall_ai_edge" and "IA del collar" in out.msgs[-1]["text"] and r6["alert"] == "collar_ai")
    n = len(out.msgs)
    win6 = {"type": "window", "id": 12, "impact_ts_ms": 210000, "outcome": "false_alarm_not_still"}
    a6 = on_window_decision(esc, "c", win6, decide(0.9, "false_alarm_not_still", 0.5), 12)
    check("la ventana de ese impacto anota la alerta del collar (no abre otra)",
          a6.get("annotated") and a6["incident"] == r6["incident"] and len(esc.incidents()) == n_inc + 1
          and "coincide con la del collar" in out.msgs[n]["text"])
    ai_ev2 = {"type": "event", "event": "ai_fall", "ts_ms": 252500}
    r7 = on_collar_fall(esc, "c", ai_ev2)
    win7 = {"type": "window", "id": 13, "impact_ts_ms": 250000, "outcome": "false_alarm_not_still"}
    a7 = on_window_decision(esc, "c", win7, decide(0.1, "false_alarm_not_still", 0.5), 13)
    check("la nube la ve dudosa: la alerta de la IA del collar sigue abierta (no se silencia)",
          a7.get("annotated") and esc.get(r7["incident"])["state"] == "open"
          and "dudosa" in out.msgs[-1]["text"] and esc.get(r7["incident"])["ai_action"] == "no_alert")
    win8 = {"type": "window", "id": 14, "impact_ts_ms": 290000, "outcome": "fall_confirmed"}
    r8 = on_window_decision(esc, "c", win8, decide(0.9, "fall_confirmed", 0.5), 14)
    check("una ventana confirmada no se pega a una alerta de la IA del collar",
          not r8.get("annotated") and r8["incident"] not in (r6["incident"], r7["incident"]))


def test_file_store():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "inc.json"
        clock, out = Clock(), Outbox()
        a = Escalator(CONTACTS, out, JsonFileStore(path), 120, clock)
        inc = a.open_incident("fall_unverified", "c", "c:window:1:1", "Ventana: 1")
        b = Escalator(CONTACTS, out, JsonFileStore(path), 120, clock)  # otra "invocación"
        clock.t += 130
        acts = b.tick()
        check("estado en archivo: otra instancia lo retoma y escala", len(acts) == 1 and acts[0]["id"] == inc["id"])
        check("estado en archivo: queda guardado", json.loads(path.read_text())["incidents"][inc["id"]]["level"] == 1)


def test_bridge():
    import serial_bridge
    clock, out = Clock(), Outbox()
    esc = Escalator(CONTACTS, out, escalate_after_s=120, clock=clock)
    args = types.SimpleNamespace(local=True, device_id="collar-1")
    logged = []
    sos = {"type": "event", "event": "sos", "state": "idle", "ts_ms": 77000}
    serial_bridge._seen_sos.clear()
    res = [serial_bridge.handle(dict(sos), args, None, logged.append, esc) for _ in range(3)]
    check("puente: SOS repetido 3 veces -> un incidente, un aviso",
          res[0] and res[0]["incident"] and res[1] is None and res[2] is None and len(out.msgs) == 1)

    # sin escalador: aviso directo, también deduplicado
    serial_bridge._seen_sos.clear()
    res = [serial_bridge.handle(dict(sos), args, None, logged.append, None) for _ in range(3)]
    check("puente sin contactos: SOS deduplicado igual", res[0] is not None and res[1] is None and res[2] is None)

    # con --iotda y nube andando, el SOS lo atiende FunctionGraph
    class Online:
        def publish(self, m):
            return True

    r = serial_bridge.handle(dict(sos, ts_ms=88000), types.SimpleNamespace(local=False, device_id="c"), Online(),
                             logged.append, esc)
    check("puente con nube: no duplica el SOS (lo hace FunctionGraph)", r is None)

    sent = []
    inc_id = incident_id("collar-1:sos:77000")
    cb = {"id": "q1", "data": f"res:{inc_id}", "chat_id": "111", "from_name": "Ana"}
    serial_bridge.on_button(esc, cb, sent.append, logged.append)
    check("puente: 'Resuelto' manda reset_alert al Master", sent == [{"cmd": "reset_alert"}])
    serial_bridge.on_button(esc, dict(cb, data=f"ack:{inc_id}"), sent.append, logged.append)
    check("puente: 'Lo atiendo' no resetea el collar", sent == [{"cmd": "reset_alert"}])

    # ai_fall (IA del collar): el puente avisa al instante, también sin contactos y sin repetir con la ventana
    n = len(out.msgs)
    r = serial_bridge.handle({"type": "event", "event": "ai_fall", "state": "fall_confirmed", "ts_ms": 302500},
                             args, None, logged.append, esc)
    check("puente: ai_fall abre la alerta de la IA del collar al instante",
          r and r["action"] == "alert_collar_ai_live" and r["incident"] and len(out.msgs) == n + 1)
    serial_bridge._edge_alerts.clear()
    serial_bridge.send_telegram = lambda *a, **k: {"sent": True}
    r = serial_bridge.handle({"type": "event", "event": "ai_fall", "state": "fall_confirmed", "ts_ms": 402500},
                             args, None, logged.append, None)
    check("puente sin contactos: ai_fall avisa y queda anotado", r is not None and serial_bridge._edge_already_alerted(
        "collar-1", 400000) and not serial_bridge._edge_already_alerted("collar-1", 300000))


class FakeContext:
    def __init__(self, env):
        self.env = env

    def getUserData(self, key):
        return self.env.get(key)


def test_functiongraph():
    import index
    from guardlife_ai import escalation, notify

    out = Outbox()
    real_sender = notify.telegram_sender
    index.telegram_sender = lambda token: out  # sin red
    answered = []
    index.answer_callback = lambda token, qid, text="": answered.append((qid, text)) or {"sent": True}
    try:
        with tempfile.TemporaryDirectory() as d:
            env = {"GUARDLIFE_CONTACTS": json.dumps(CONTACTS), "GUARDLIFE_STATE_FILE": str(Path(d) / "s.json"),
                   "GUARDLIFE_HISTORY_FILE": str(Path(d) / "h.jsonl"),
                   "ESCALATE_AFTER_S": "0", "TELEGRAM_WEBHOOK_SECRET": "s3cr3t"}
            ctx = FakeContext(env)
            ev = {"resource": "device.message", "notify_data": {
                "header": {"device_id": "collar-1"},
                "body": {"name": "event", "content": {"type": "event", "event": "sos", "state": "idle",
                                                      "ts_ms": 4242}}}}
            r = [json.loads(index.handler(ev, ctx)["body"]) for _ in range(3)]
            check("FunctionGraph: SOS por IoTDA abre un incidente (repeticiones ignoradas)",
                  r[0]["incident"] and r[1]["duplicate"] and r[2]["duplicate"] and len(out.msgs) == 1)

            t = json.loads(index.handler({"version": "v1.0", "trigger_type": "TIMER", "trigger_name": "escalar"},
                                         ctx)["body"])
            check("FunctionGraph: el temporizador escala", len(t["escalations"]) == 1
                  and t["escalations"][0]["to"] == "Vecino")

            inc_id = r[0]["incident"]
            update = {"update_id": 1, "callback_query": {"id": "cq9", "data": f"ack:{inc_id}",
                                                         "from": {"id": 222, "first_name": "Juan"},
                                                         "message": {"chat": {"id": 222}}}}
            bad = index.handler({"httpMethod": "POST", "headers": {}, "body": json.dumps(update)}, ctx)
            check("FunctionGraph: webhook sin secret -> 403", bad["statusCode"] == 403)
            ok = index.handler({"httpMethod": "POST", "isBase64Encoded": True,
                                "headers": {"X-Telegram-Bot-Api-Secret-Token": "s3cr3t"},
                                "body": base64.b64encode(json.dumps(update).encode()).decode()}, ctx)
            body = json.loads(ok["body"])
            st = json.loads((Path(d) / "s.json").read_text())["incidents"][inc_id]["state"]
            check("FunctionGraph: botón por webhook (base64) marca 'Lo atiendo'",
                  ok["statusCode"] == 200 and body["ok"] and st == escalation.ACKNOWLEDGED and answered[-1][0] == "cq9")
            t = json.loads(index.handler({"trigger_type": "TIMER"}, ctx)["body"])
            check("FunctionGraph: atendido, el temporizador ya no escala", t["escalations"] == [])
            n = len(out.msgs)
            fc = {"resource": "device.message", "notify_data": {
                "header": {"device_id": "collar-1"},
                "body": {"name": "event", "content": {"type": "event", "event": "fall_confirmed",
                                                      "state": "fall_confirmed", "ts_ms": 7000}}}}
            rf = json.loads(index.handler(fc, ctx)["body"])
            check("FunctionGraph: el evento del collar abre la alerta al instante",
                  rf["action"] == "alert_collar_live" and rf["incident"] and len(out.msgs) == n + 1)
            fa = {"resource": "device.message", "notify_data": {
                "header": {"device_id": "collar-1"},
                "body": {"name": "event", "content": {"type": "event", "event": "ai_fall",
                                                      "state": "fall_confirmed", "ts_ms": 9500}}}}
            ra = json.loads(index.handler(fa, ctx)["body"])
            check("FunctionGraph: ai_fall de la IA del collar abre la alerta al instante",
                  ra["action"] == "alert_collar_ai_live" and ra["incident"] and len(out.msgs) == n + 2)

    finally:
        index.telegram_sender = real_sender
        index.answer_callback = notify.answer_callback


def main():
    os.environ.pop("GUARDLIFE_CONTACTS", None)
    os.environ.pop("TELEGRAM_CHAT_ID", None)
    test_escalator()
    test_alert_flow()
    test_file_store()
    test_bridge()
    test_functiongraph()
    ok = all(results.values())
    print(f"\nRESULTADO: {'OK' if ok else 'HAY FALLAS'} ({sum(results.values())}/{len(results)})")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
