# -*- coding:utf-8 -*-
"""
Función de FunctionGraph de GuardLife AI.

Una sola función con tres disparadores:

  * IoTDA (regla de reenvío o disparador IoTDA), cada mensaje del dispositivo:
      - ventana de señal: probabilidad de caída (ModelArts si MODELARTS_URL está
        configurado, si no el modelo local), política de decisión y, si
        corresponde, alerta;
      - evento "sos" (botón del collar): alerta siempre, sin modelo;
      - el resto (eventos, estado, enlace): solo se registra en el log (LTS).
  * Temporizador (cada 1 min): escala las alertas que nadie atendió.
  * APIG (webhook del bot de Telegram): botones "Lo atiendo" / "Resuelto" y
    mensajes de texto de los contactos, que contesta el agente (guardlife_ai/agent.py,
    LLM de ModelArts Studio / MaaS). Subir el tiempo de espera de la función a 30 s.

Todo lo que llega del collar y cada decisión del modelo se guarda en el
historial (guardlife_ai/history.py), que es lo que consulta el agente.

Las alertas abren incidentes con escalamiento (guardlife_ai/escalation.py). El
estado se guarda en OBS (OBS_BUCKET) porque cada invocación puede caer en otra
instancia; sin OBS_BUCKET usa /tmp, que solo sirve para probar.

Evento esperado (reenvío de mensajes de dispositivo de IoTDA):
  {"resource": "device.message", "event": "report",
   "notify_data": {"header": {"device_id": "..."},
                   "body": {"name": "window", "content": {<línea del Master>}}}}

Variables de entorno (Configuración > Variables de entorno de la función):
  TELEGRAM_BOT_TOKEN                     bot de Telegram
  GUARDLIFE_CONTACTS                     contactos en orden de escalamiento, JSON:
                                         [{"name":"Hija","chat_id":"111"},{"name":"Vecino","chat_id":"222"}]
  TELEGRAM_CHAT_ID                       (alternativa) un solo contacto
  ESCALATE_AFTER_S                       (opcional, por defecto 120)
  TELEGRAM_WEBHOOK_SECRET                (opcional) secret_token del setWebhook; se valida
  OBS_BUCKET, OBS_SERVER, OBS_KEY        estado de los incidentes (OBS_KEY por defecto
                                         guardlife/incidents.json); credenciales de la agencia
  OBS_HISTORY_PREFIX                     historial (por defecto guardlife/history)
  MAAS_API_KEY, MAAS_BASE_URL, MAAS_MODEL  LLM del agente (por defecto deepseek-v3.2)
  GUARDLIFE_PERSONA                      cómo nombrar a quien usa el collar ("mi mamá, Ana")
  MODELARTS_URL                          (opcional) URL del servicio en tiempo real
  MODELARTS_TOKEN                        (opcional) token IAM; si falta, usa el de la agencia
  MODELARTS_TIMEOUT_S                    (opcional, por defecto 3)
"""

import base64
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from guardlife_ai import analyze_window_message  # noqa: E402
from guardlife_ai.escalation import Escalator, JsonFileStore, ObsStore, parse_contacts, sos_key  # noqa: E402
from guardlife_ai.agent import Agent  # noqa: E402
from guardlife_ai.alerts import on_collar_fall, on_window_decision  # noqa: E402
from guardlife_ai.history import RECORDED_TYPES, JsonlHistory, ObsHistory, decision_record  # noqa: E402
from guardlife_ai.notify import (answer_callback, callback_from_update, message_from_update,  # noqa: E402
                                 send_telegram, telegram_sender)
from guardlife_ai.tools import GuardLifeTools  # noqa: E402


def _env(context, key, default=None):
    value = None
    if context is not None and hasattr(context, "getUserData"):
        try:
            value = context.getUserData(key)
        except Exception:
            value = None
    return value or os.environ.get(key) or default


def _modelarts_probability(context, window_msg):
    url = _env(context, "MODELARTS_URL")
    if not url:
        return None, "modelo local"
    token = _env(context, "MODELARTS_TOKEN")
    if not token and context is not None and hasattr(context, "getToken"):
        try:
            token = context.getToken()
        except Exception:
            token = None
    req = urllib.request.Request(
        url, data=json.dumps({"window": window_msg}).encode("utf-8"),
        headers={"Content-Type": "application/json", **({"X-Auth-Token": token} if token else {})},
        method="POST")
    try:
        timeout = float(_env(context, "MODELARTS_TIMEOUT_S", "3"))
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return float(body["probability"]), "ModelArts"
    except Exception as exc:  # si ModelArts falla, se usa el modelo local
        return None, f"ModelArts no respondió ({exc}); modelo local"


def _content(event):
    body = (event.get("notify_data") or {}).get("body") or {}
    content = body.get("content", body)
    if isinstance(content, str):
        content = json.loads(content)
    return content


def _ctx(context, method):
    try:
        return getattr(context, method)() if context is not None and hasattr(context, method) else None
    except Exception:
        return None


def _store(context):
    bucket = _env(context, "OBS_BUCKET")
    if bucket:
        return ObsStore(bucket, _env(context, "OBS_KEY", "guardlife/incidents.json"), _env(context, "OBS_SERVER"),
                        _ctx(context, "getAccessKey") or _env(context, "OBS_AK"),
                        _ctx(context, "getSecretKey") or _env(context, "OBS_SK"),
                        _ctx(context, "getSecurityToken"))
    return JsonFileStore(_env(context, "GUARDLIFE_STATE_FILE", "/tmp/guardlife_incidents.json"))


def _history(context):
    bucket = _env(context, "OBS_BUCKET")
    if bucket:
        return ObsHistory(bucket, _env(context, "OBS_HISTORY_PREFIX", "guardlife/history"), _env(context, "OBS_SERVER"),
                          _ctx(context, "getAccessKey") or _env(context, "OBS_AK"),
                          _ctx(context, "getSecretKey") or _env(context, "OBS_SK"),
                          _ctx(context, "getSecurityToken"))
    return JsonlHistory(_env(context, "GUARDLIFE_HISTORY_FILE", "/tmp/guardlife_historial.jsonl"))


def _escalator(context):
    contacts = parse_contacts(_env(context, "GUARDLIFE_CONTACTS") or _env(context, "TELEGRAM_CHAT_ID"))
    if not contacts:
        return None
    return Escalator(contacts, telegram_sender(_env(context, "TELEGRAM_BOT_TOKEN")), _store(context),
                     float(_env(context, "ESCALATE_AFTER_S", "120")))


def _reply(out, status=200):
    print(json.dumps(out, ensure_ascii=False))
    return {"statusCode": status, "headers": {"Content-Type": "application/json"},
            "body": json.dumps(out, ensure_ascii=False)}


def _timer(event, context):
    esc = _escalator(context)
    actions = esc.tick() if esc else []
    return _reply({"trigger": "timer", "escalations": [{"id": a["id"], "action": a["action"], "to": a.get("to")}
                                                       for a in actions]})


def _telegram_webhook(event, context):
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    secret = _env(context, "TELEGRAM_WEBHOOK_SECRET")
    if secret and headers.get("x-telegram-bot-api-secret-token") != secret:
        return _reply({"trigger": "telegram", "ok": False, "reason": "secret inválido"}, 403)
    body = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")
    update = json.loads(body) if isinstance(body, str) else body
    cb = callback_from_update(update)
    esc = _escalator(context)
    if esc is None:
        return _reply({"trigger": "telegram", "ok": True, "ignored": True})
    if not cb:
        return _agent_message(update, esc, context)
    res = esc.handle_callback(cb["data"], cb["chat_id"], cb.get("from_name"))
    answer_callback(_env(context, "TELEGRAM_BOT_TOKEN"), cb["id"], "Listo" if res.get("ok") else res.get("reason", ""))
    # "Resuelto" no apaga todavía la alerta del collar desde la nube (haría falta un
    # comando de IoTDA hacia el Master); el puente en modo --local sí lo hace.
    return _reply({"trigger": "telegram", "ok": res.get("ok"), "button": cb["data"], "reason": res.get("reason")})


def _agent_message(update, esc, context):
    """Mensaje de texto de un contacto: lo contesta el agente. (Sin memoria entre invocaciones.)"""
    m = message_from_update(update)
    name = esc._contact_name(m["chat_id"]) if m else None
    if not m or name is None:
        return _reply({"trigger": "telegram", "ok": True, "ignored": True})
    agent = Agent(GuardLifeTools(_history(context), esc, None))
    answer = agent.reply(m["chat_id"], m["text"], m.get("from_name") or name)
    sent = send_telegram(_env(context, "TELEGRAM_BOT_TOKEN"), m["chat_id"], answer)
    return _reply({"trigger": "telegram", "ok": True, "agent": True, "sent": sent.get("sent"), "answer": answer[:300]})


def handler(event, context):
    t0 = time.time()
    if isinstance(event, str):
        event = json.loads(event)
    if event.get("trigger_type") == "TIMER":
        return _timer(event, context)
    if "httpMethod" in event:  # APIG: webhook de Telegram
        return _telegram_webhook(event, context)
    header = (event.get("notify_data") or {}).get("header") or {}
    device = header.get("device_id", "desconocido")
    content = _content(event)
    kind = content.get("type")

    history = _history(context)
    if kind == "event" and content.get("event") == "sos":
        recent = history.query(since=time.time() - 600, device=device, events={"sos"})
        if any(r.get("ts_ms") == content.get("ts_ms") for r in recent):  # repetición (el collar lo manda 3 veces)
            return _reply({"device_id": device, "type": "sos", "duplicate": True})
        rec = history.record(content, device)
        esc = _escalator(context)
        inc = esc.open_incident("sos", device, sos_key(device, content),
                                "Pulsación larga del botón (no pasa por el modelo).", ref=rec["id"]) if esc else None
        return _reply({"device_id": device, "type": "sos", "action": "alert",
                       "incident": inc["id"] if inc else None, "duplicate": bool(esc) and inc is None,
                       "latency_ms": round((time.time() - t0) * 1000, 1)})

    if kind == "event" and content.get("event") in ("fall_confirmed", "ai_fall"):
        # El collar confirmó (sus reglas o su IA): se avisa ya; la ventana llega después y la IA suma una nota
        rec = history.record(content, device)
        esc = _escalator(context)
        out = on_collar_fall(esc, device, content, rec["id"]) if esc else {"incident": None}
        edge = content.get("event") == "ai_fall"
        return _reply({"device_id": device, "type": content.get("event"),
                       "action": "alert_collar_ai_live" if edge else "alert_collar_live", **out,
                       "latency_ms": round((time.time() - t0) * 1000, 1)})

    if kind != "window":
        # eventos, estado y enlace: solo se registran (los usa el agente)
        rec = history.record(content, device) if kind in RECORDED_TYPES else None
        return _reply({"device_id": device, "type": kind, "stored": rec is not None})

    prob, source = _modelarts_probability(context, content)
    result = analyze_window_message(content, probability_override=prob)
    result["model_source"] = source
    result["device_id"] = device
    rec = history.add(decision_record(result, content, device))
    result["record_id"] = rec["id"]

    esc = _escalator(context)
    if esc is None:
        result["incident"] = None
        if result["notify"]:
            result["reason_no_alert"] = "faltan GUARDLIFE_CONTACTS o TELEGRAM_CHAT_ID"
    else:
        from guardlife_ai.policy import Decision
        result.update(on_window_decision(esc, device, content, Decision(**result["decision"]), result["window_id"],
                                         rec["id"]))
    result["latency_ms"] = round((time.time() - t0) * 1000, 1)
    return _reply(result)
