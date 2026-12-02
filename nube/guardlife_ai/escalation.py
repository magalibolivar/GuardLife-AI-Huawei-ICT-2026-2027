"""
Escalamiento de alertas de GuardLife.

Cuando hay que avisar (caída confirmada por la IA, caída sin verificar o SOS
del botón), se abre un *incidente*:

  1. se avisa al primer contacto, con dos botones: "Lo atiendo" y "Resuelto";
  2. si nadie toca "Lo atiendo" en `escalate_after_s` segundos, se avisa al
     siguiente contacto de la lista (y así hasta el último);
  3. si el último tampoco responde, se manda a todos "nadie confirmó";
  4. "Lo atiendo" frena el escalamiento y les avisa a los demás quién lo atiende;
     "Resuelto" cierra el incidente (el puente además resetea la alerta del collar).

Sin conexión: si un aviso no sale (sin Internet, Telegram caído), el incidente
queda "pendiente" y se reintenta cada `retry_s`; mientras está pendiente no
corre el tiempo para escalar (nadie lo vio todavía). Cuando vuelve la
conexión, el aviso sale aclarando a qué hora ocurrió.

Es determinista y no depende del modelo: el SOS siempre abre un incidente.
El estado vive en un `store` (memoria, archivo JSON u OBS) para que lo pueda
retomar otra invocación de FunctionGraph (disparador de tiempo).

Los botones mandan `ack:<id>` / `res:<id>` (Telegram limita callback_data a 64
bytes), donde <id> es un hash corto de la clave del incidente.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

OPEN = "open"
ACKNOWLEDGED = "acknowledged"
RESOLVED = "resolved"
UNANSWERED = "unanswered"

KIND_TITLES = {
    "fall_collar_live": "🚨 Posible caída: el collar la confirmó",
    "fall_ai_edge": "🚨 Posible caída: la detectó la IA del collar (sin esperar a la nube)",
    "fall": "🚨 Caída detectada (el collar y la IA coinciden)",
    "fall_collar": "🚨 Posible caída (la confirmó el collar; la IA tiene dudas)",
    "fall_ai": "🚨 Posible caída (la detectó la IA; el collar no la confirmó)",
    "fall_unverified": "🚨 Posible caída (sin verificar por la IA)",
    "sos": "🆘 SOS: pidió ayuda con el botón del collar",
}

# send(chat_id, text, buttons) -> dict; buttons = [(etiqueta, callback_data), ...] o None
SendFn = Callable[[str, str, "list[tuple[str, str]] | None"], dict]


# Los ts_ms del collar son "ms desde que prendió": tras un reinicio se pueden
# repetir. La clave solo deduplica dentro de esta ventana.
DEDUPE_WINDOW_S = 600


def window_key(device: str, msg: dict) -> str:
    return f"{device}:window:{msg.get('impact_ts_ms')}:{msg.get('id')}"


def sos_key(device: str, msg: dict) -> str:
    return f"{device}:sos:{msg.get('ts_ms')}"


def kind_for_decision(action: str) -> str:
    return {"alert_unverified": "fall_unverified", "alert_collar": "fall_collar", "alert_ai": "fall_ai"}.get(action,
                                                                                                         "fall")


def incident_id(key: str) -> str:
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]


def parse_contacts(raw) -> list[dict]:
    """Contactos en orden de escalamiento: [{"name": "Hija", "chat_id": "123"}, ...].

    Acepta la lista, un JSON con la lista o un solo chat_id (texto)."""
    if not raw:
        return []
    if isinstance(raw, str):
        raw = raw.strip()
        if raw.startswith("["):
            raw = json.loads(raw)
        else:
            return [{"name": "Contacto", "chat_id": raw}]
    contacts = []
    for i, c in enumerate(raw):
        if isinstance(c, dict) and c.get("chat_id"):
            contacts.append({"name": str(c.get("name") or f"Contacto {i + 1}"), "chat_id": str(c["chat_id"])})
    return contacts


def _hhmm(t: float) -> str:
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(os.environ.get("GUARDLIFE_TZ", "America/Argentina/Buenos_Aires"))
    except Exception:
        tz = timezone.utc
    return datetime.fromtimestamp(t, tz).strftime("%H:%M")


# --- Dónde se guarda el estado ---------------------------------------------------

class MemoryStore:
    def __init__(self):
        self._data: dict = {}

    def load(self) -> dict:
        return json.loads(json.dumps(self._data))

    def save(self, data: dict) -> None:
        self._data = json.loads(json.dumps(data))


class JsonFileStore:
    def __init__(self, path):
        self.path = Path(path)

    def load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def save(self, data: dict) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)


class ObsStore:
    """Estado en un objeto de OBS, para FunctionGraph (que no guarda nada entre invocaciones).

    Necesita esdk-obs-python (`pip install esdk-obs-python`) y credenciales (las
    temporales de la agencia de la función sirven). SIN PROBAR contra OBS real.
    """

    def __init__(self, bucket: str, key: str, server: str, ak: str, sk: str, token: str | None = None):
        from obs import ObsClient  # esdk-obs-python

        self.bucket, self.key = bucket, key
        self.client = ObsClient(access_key_id=ak, secret_access_key=sk, security_token=token, server=server)

    def load(self) -> dict:
        resp = self.client.getObject(self.bucket, self.key, loadStreamInMemory=True)
        if resp.status >= 300:
            return {}
        return json.loads(resp.body.buffer.decode("utf-8"))

    def save(self, data: dict) -> None:
        resp = self.client.putContent(self.bucket, self.key, json.dumps(data, ensure_ascii=False))
        if resp.status >= 300:
            raise RuntimeError(f"OBS putContent {resp.status}: {resp.errorMessage}")


# --- Escalador -----------------------------------------------------------------------

class Escalator:
    def __init__(self, contacts, send: SendFn, store=None, escalate_after_s: float = 120.0,
                 clock: Callable[[], float] = time.time, retry_s: float = 30.0):
        self.contacts = parse_contacts(contacts)
        self.send = send
        self.store = store or MemoryStore()
        self.escalate_after_s = float(escalate_after_s)
        self.retry_s = float(retry_s)
        self.clock = clock
        self._lock = threading.Lock()  # el puente lo usa desde dos hilos

    # -- helpers --
    def _notify(self, idx: int, text: str, buttons=None) -> dict:
        c = self.contacts[idx]
        try:
            res = self.send(c["chat_id"], text, buttons)
        except Exception as exc:  # un aviso que falla no frena el escalamiento
            res = {"sent": False, "reason": str(exc)}
        return {"to": c["name"], "chat_id": c["chat_id"], **(res or {})}

    @staticmethod
    def _buttons(inc_id: str):
        return [("✅ Lo atiendo", f"ack:{inc_id}"), ("🏁 Resuelto", f"res:{inc_id}")]

    def _contact_name(self, chat_id) -> str | None:
        for c in self.contacts:
            if c["chat_id"] == str(chat_id):
                return c["name"]
        return None

    def _alert_text(self, inc: dict) -> str:
        title = KIND_TITLES.get(inc["kind"], "🚨 Alerta")
        lines = [title, f"Dispositivo: {inc['device']}"]
        if inc.get("detail"):
            lines.append(inc["detail"])
        if inc["level"] > 0:
            prev = ", ".join(self.contacts[i]["name"] for i in range(inc["level"]))
            lines.append(f"(Escalada: no respondió {prev})")
        if self.clock() - inc["created"] >= 60:
            lines.append(f"⏱️ Ocurrió a las {_hhmm(inc['created'])}: el aviso se demoró por falta de conexión.")
        lines.append("Tocá «Lo atiendo» si vas a ayudar.")
        return "\n".join(lines)

    def _send_alert(self, inc: dict, now: float, action: str) -> dict:
        """Avisa al contacto del nivel actual y marca si quedó pendiente."""
        h = {"t": now, "action": action, **self._notify(inc["level"], self._alert_text(inc), self._buttons(inc["id"]))}
        inc["history"].append(h)
        inc["last_attempt"] = now
        if h.get("sent") is False:
            inc["pending"] = True
        else:
            inc["pending"] = False
            inc["last_notified"] = now
        return h

    # -- API --
    def open_incident(self, kind: str, device: str, key: str, detail: str = "", ref: str | None = None,
                      extra: dict | None = None) -> dict | None:
        """Abre un incidente y avisa al primer contacto. Si la clave ya existe
        (por ejemplo el SOS repetido 3 veces con el mismo ts_ms), no hace nada.

        ref: id del registro del historial que lo originó (evento del collar, decisión del modelo o SOS).
        extra: campos que se guardan con el incidente (por ejemplo collar_ts_ms)."""
        if not self.contacts:
            return None
        with self._lock:
            data = self.store.load()
            incidents = data.setdefault("incidents", {})
            now = self.clock()
            inc_id = incident_id(key)
            if inc_id in incidents:
                if now - incidents[inc_id]["created"] < DEDUPE_WINDOW_S:
                    return None  # repetición del mismo aviso
                key = f"{key}@{int(now)}"  # misma clave después de un reinicio: es otro
                inc_id = incident_id(key)
            inc = {"id": inc_id, "key": key, "kind": kind, "device": device, "detail": detail, "ref": ref,
                   "state": OPEN, "level": 0, "created": now, "last_notified": now,
                   "acknowledged_by": None, "history": [], **(extra or {})}
            self._send_alert(inc, now, "notify")
            incidents[inc_id] = inc
            self.store.save(data)
            return inc

    def tick(self) -> list[dict]:
        """Escala los incidentes abiertos que nadie atendió. Llamar seguido (puente)
        o con un disparador de tiempo (FunctionGraph, cada 1 min)."""
        actions = []
        with self._lock:
            data = self.store.load()
            now = self.clock()
            changed = False
            for inc in data.get("incidents", {}).values():
                if inc["state"] != OPEN:
                    continue
                if inc.get("pending"):
                    # el aviso no salió: reintentar; el tiempo para escalar no corre
                    if now - inc.get("last_attempt", inc["created"]) >= self.retry_s:
                        changed = True
                        actions.append({"id": inc["id"], **self._send_alert(inc, now, "retry")})
                    continue
                if now - inc["last_notified"] < self.escalate_after_s:
                    continue
                changed = True
                if inc["level"] + 1 < len(self.contacts):
                    inc["level"] += 1
                    actions.append({"id": inc["id"], **self._send_alert(inc, now, "escalate")})
                else:
                    inc["state"] = UNANSWERED
                    text = (f"⚠️ Nadie confirmó la alerta de {inc['device']} "
                            f"({KIND_TITLES.get(inc['kind'], 'alerta')}). Llamen o vayan a verla.")
                    for i in range(len(self.contacts)):
                        h = {"t": now, "action": "unanswered", **self._notify(i, text, self._buttons(inc["id"]))}
                        inc["history"].append(h)
                        actions.append({"id": inc["id"], **h})
            if changed:
                self.store.save(data)
        return actions

    def acknowledge(self, inc_id: str, by: str) -> dict | None:
        return self._update(inc_id, by, ACKNOWLEDGED, "✅ {by} atiende la alerta de {device}.")

    def resolve(self, inc_id: str, by: str) -> dict | None:
        return self._update(inc_id, by, RESOLVED, "🏁 {by} marcó como resuelta la alerta de {device}.")

    def find_collar_incident(self, device: str, impact_ts_ms, max_delay_ms: int = 8000,
                             kinds: tuple[str, ...] | None = None) -> dict | None:
        """La alerta que abrió el collar (evento fall_confirmed, o ai_fall si la detectó su IA),
        para sumarle lo que dice la IA de la nube cuando llega la ventana de ese impacto."""
        if impact_ts_ms is None:
            return None
        now = self.clock()
        for inc in self.store.load().get("incidents", {}).values():
            ts = inc.get("collar_ts_ms")
            if (inc["device"] == device and ts is not None and 0 <= ts - impact_ts_ms <= max_delay_ms
                    and (kinds is None or inc["kind"] in kinds)
                    and now - inc["created"] < DEDUPE_WINDOW_S):
                return inc
        return None

    def annotate(self, inc_id: str, note: str, fields: dict | None = None) -> dict | None:
        """Suma una nota a una alerta abierta y se la manda a quienes ya la recibieron."""
        with self._lock:
            data = self.store.load()
            inc = data.get("incidents", {}).get(inc_id)
            if inc is None:
                return None
            now = self.clock()
            inc.update(fields or {})
            inc.setdefault("notes", []).append({"t": now, "text": note})
            inc["history"].append({"t": now, "action": "note", "text": note})
            if inc["state"] != RESOLVED:
                reached = {h.get("to") for h in inc["history"]
                           if h["action"] in ("notify", "escalate", "retry", "unanswered") and h.get("sent") is not False}
                for i, c in enumerate(self.contacts):
                    if c["name"] in reached:
                        inc["history"].append({"t": now, "action": "notify_note",
                                               **self._notify(i, f"{note}\n(Alerta de {inc['device']})")})
            self.store.save(data)
            return inc

    def _update(self, inc_id, by, new_state, template) -> dict | None:
        with self._lock:
            data = self.store.load()
            inc = data.get("incidents", {}).get(inc_id)
            if inc is None or inc["state"] == RESOLVED:
                return None
            if new_state == ACKNOWLEDGED and inc["state"] == ACKNOWLEDGED:
                return None  # ya lo atiende alguien
            now = self.clock()
            prev_state = inc["state"]
            inc["state"] = new_state
            if new_state == ACKNOWLEDGED:
                inc["acknowledged_by"] = by
            text = template.format(by=by, device=inc["device"])
            # avisa a todos los que ya recibieron la alerta (o a todos, si ya se mandó "nadie confirmó")
            last = len(self.contacts) - 1 if prev_state == UNANSWERED else inc["level"]
            buttons = self._buttons(inc_id)[1:] if new_state == ACKNOWLEDGED else None
            inc["history"].append({"t": now, "action": new_state, "by": by})
            for i in range(last + 1):
                inc["history"].append({"t": now, "action": f"notify_{new_state}", **self._notify(i, text, buttons)})
            self.store.save(data)
            return inc

    def handle_callback(self, data: str, chat_id, from_name: str | None = None) -> dict:
        """Botón de Telegram. Solo cuenta si viene de un chat de la lista de contactos."""
        name = self._contact_name(chat_id)
        if name is None:
            return {"ok": False, "reason": "chat no autorizado"}
        action, _, inc_id = (data or "").partition(":")
        who = from_name or name
        if action == "ack":
            inc = self.acknowledge(inc_id, who)
        elif action == "res":
            inc = self.resolve(inc_id, who)
        else:
            return {"ok": False, "reason": "botón desconocido"}
        if inc is None:
            return {"ok": False, "reason": "el incidente ya estaba atendido o cerrado"}
        return {"ok": True, "action": action, "incident": inc}

    def get(self, inc_id: str) -> dict | None:
        return self.store.load().get("incidents", {}).get(inc_id)

    def incidents(self) -> list[dict]:
        return list(self.store.load().get("incidents", {}).values())
