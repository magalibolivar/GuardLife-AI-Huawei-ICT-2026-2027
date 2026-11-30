"""
Aviso a los contactos por Telegram (Bot API), sin dependencias externas.

Necesita el token del bot (TELEGRAM_BOT_TOKEN) y el chat de cada contacto
(TELEGRAM_CHAT_ID para uno solo, o GUARDLIFE_CONTACTS para la lista de
escalamiento). Si falta algo, no manda nada y lo dice en el resultado.

Los botones ("Lo atiendo", "Resuelto") son inline buttons: al tocarlos Telegram
manda un callback_query, que llega por getUpdates (puente) o por webhook
(FunctionGraph con disparador APIG).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

API = "https://api.telegram.org"


def _call(token: str, method: str, payload: dict, timeout: float) -> dict:
    req = urllib.request.Request(
        f"{API}/bot{token}/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8") or "{}")
            return {"sent": resp.status == 200 and body.get("ok", True), "status": resp.status, "body": body}
    except urllib.error.HTTPError as exc:
        return {"sent": False, "status": exc.code, "reason": str(exc)}
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return {"sent": False, "reason": str(exc)}


def send_telegram(token: str | None, chat_id: str | None, text: str, timeout: float = 5.0,
                  buttons: list[tuple[str, str]] | None = None) -> dict:
    """buttons: [(etiqueta, callback_data), ...] en una fila."""
    if not token or not chat_id:
        return {"sent": False, "reason": "faltan TELEGRAM_BOT_TOKEN o el chat del contacto"}
    payload = {"chat_id": chat_id, "text": text}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in buttons]]}
    res = _call(token, "sendMessage", payload, timeout)
    res.pop("body", None)
    return res


def answer_callback(token: str | None, callback_query_id: str, text: str = "", timeout: float = 5.0) -> dict:
    """Saca el relojito del botón en Telegram y muestra un aviso corto."""
    if not token:
        return {"sent": False, "reason": "falta TELEGRAM_BOT_TOKEN"}
    res = _call(token, "answerCallbackQuery", {"callback_query_id": callback_query_id, "text": text[:200]}, timeout)
    res.pop("body", None)
    return res


def get_updates(token: str, offset: int | None = None, timeout_s: int = 20) -> list[dict]:
    """Long polling de botones (callback_query) y mensajes de texto. Lista vacía si falla."""
    payload = {"timeout": timeout_s, "allowed_updates": ["callback_query", "message"]}
    if offset is not None:
        payload["offset"] = offset
    res = _call(token, "getUpdates", payload, timeout=timeout_s + 5)
    body = res.get("body") or {}
    return body.get("result", []) if res.get("sent") else []


def callback_from_update(update: dict) -> dict | None:
    """Saca de un update de Telegram lo que necesita el escalador."""
    cq = update.get("callback_query")
    if not cq:
        return None
    msg = cq.get("message") or {}
    sender = cq.get("from") or {}
    return {
        "id": cq.get("id"),
        "data": cq.get("data", ""),
        "chat_id": str((msg.get("chat") or {}).get("id", sender.get("id", ""))),
        "from_name": " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x) or None,
    }


def message_from_update(update: dict) -> dict | None:
    """Mensaje de texto de un update de Telegram (para el agente)."""
    msg = update.get("message")
    if not msg or not isinstance(msg.get("text"), str):
        return None
    sender = msg.get("from") or {}
    return {
        "chat_id": str((msg.get("chat") or {}).get("id", "")),
        "text": msg["text"][:2000],
        "from_name": " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x) or None,
    }


def telegram_sender(token: str | None):
    """Función send(chat_id, text, buttons) para el Escalator."""
    return lambda chat_id, text, buttons=None: send_telegram(token, chat_id, text, buttons=buttons)
