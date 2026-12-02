"""
Herramientas de GuardLife para el agente (las mismas que expone el servidor MCP).

Leen el historial (history.py) y los incidentes (escalation.py) y devuelven
datos ya calculados: el modelo de lenguaje no hace cuentas ni inventa horarios,
solo redacta a partir de esto.

Límite de diseño: ninguna herramienta decide si se manda una alerta. Las que
actúan (reconocer, cerrar, pausar, activar) solo hacen lo que pide el cuidador,
y pausar la detección exige confirmación explícita.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Callable

from .escalation import ACKNOWLEDGED, OPEN, RESOLVED, UNANSWERED, Escalator, KIND_TITLES

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

# Eventos del collar que le importan al cuidador (los intermedios de la máquina de estados no)
MAIN_EVENTS = {"fall_confirmed", "ai_fall", "sos"}
ACTION_TEXT = {"alert": "alerta: el collar y la IA coinciden en que fue una caída",
               "alert_collar": "alerta: la confirmó el collar (la IA la veía dudosa)",
               "alert_ai": "alerta: la detectó la IA (el collar no la había confirmado)",
               "alert_unverified": "alerta sin verificar (la IA no respondió, decidió el collar)",
               "no_alert": "sin alerta (el collar y la IA la descartaron)"}
STATE_TEXT = {OPEN: "abierta, nadie la atendió todavía", ACKNOWLEDGED: "alguien la está atendiendo",
              RESOLVED: "resuelta", UNANSWERED: "nadie respondió"}


def _tz():
    name = os.environ.get("GUARDLIFE_TZ", "America/Argentina/Buenos_Aires")
    try:
        return ZoneInfo(name) if ZoneInfo else timezone.utc
    except Exception:
        return timezone.utc


def fmt_time(t: float | None) -> str | None:
    if t is None:
        return None
    return datetime.fromtimestamp(t, _tz()).strftime("%Y-%m-%d %H:%M:%S")


def fmt_duration(s: float | None) -> str | None:
    if s is None:
        return None
    s = int(round(s))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60} s"
    return f"{s // 3600} h {(s % 3600) // 60} min"


class GuardLifeTools:
    def __init__(self, history, escalator: Escalator | None = None,
                 send_command: Callable[[dict], bool] | None = None, clock: Callable[[], float] = time.time):
        """send_command(cmd) manda un comando al Master ({"cmd": "reset_alert"}, ...) y
        devuelve si se pudo; None si este entorno no puede (por ahora, la nube)."""
        self.history = history
        self.escalator = escalator
        self.send_command = send_command
        self.clock = clock

    # ------------------------------------------------------------------ helpers
    def _incidents(self) -> list[dict]:
        return self.escalator.incidents() if self.escalator else []

    def _incident_for_ref(self, ref: str) -> dict | None:
        for inc in self._incidents():
            if ref in (inc.get("ref"), inc.get("ai_ref")):
                return inc
        return None

    @staticmethod
    def _response(inc: dict) -> dict:
        ack = next((h for h in inc["history"] if h["action"] == ACKNOWLEDGED), None)
        res = next((h for h in inc["history"] if h["action"] == RESOLVED), None)
        notified = []
        for h in inc["history"]:
            if (h["action"] in ("notify", "escalate", "retry") and h.get("sent") is not False
                    and h.get("to") not in notified):
                notified.append(h.get("to"))
        return {
            "atendio": ack.get("by") if ack else None,
            "tiempo_hasta_atender": fmt_duration(ack["t"] - inc["created"]) if ack else None,
            "segundos_hasta_atender": round(ack["t"] - inc["created"], 1) if ack else None,
            "resolvio": res.get("by") if res else None,
            "resuelta_a_las": fmt_time(res["t"]) if res else None,
            "avisados_en_orden": notified,
            "nadie_confirmo": any(h["action"] == "unanswered" for h in inc["history"]),
            "avisos_fallidos": sum(1 for h in inc["history"] if h.get("sent") is False),
            "demora_primer_aviso": next((fmt_duration(h["t"] - inc["created"]) for h in inc["history"]
                                         if h["action"] in ("notify", "retry") and h.get("sent") is not False), None),
        }

    def _brief_incident(self, inc: dict) -> dict:
        ai = None
        if inc.get("ai_action"):
            ai = ACTION_TEXT.get(inc["ai_action"], inc["ai_action"])
            if inc.get("ai_probability") is not None:
                ai += f" (probabilidad {inc['ai_probability']:.0%})"
        elif inc["kind"] == "fall_collar_live":
            ai = "todavía sin análisis de la IA (no llegó la ventana)"
        elif inc["kind"] == "fall_ai_edge":
            ai = "la detectó la IA del collar; la de la nube todavía no la revisó"
        return {"id": inc["id"], "tipo": KIND_TITLES.get(inc["kind"], inc["kind"]), "dispositivo": inc["device"],
                "creada": fmt_time(inc["created"]), "estado": STATE_TEXT.get(inc["state"], inc["state"]),
                **({"ia": ai} if ai else {}),
                **{k: v for k, v in self._response(inc).items() if k in ("atendio", "tiempo_hasta_atender")}}

    @staticmethod
    def _brief(r: dict) -> dict:
        out = {"id": r["id"], "hora": fmt_time(r["t"]), "dispositivo": r.get("device")}
        if r["type"] == "decision":
            out.update(tipo="impacto analizado", resultado=ACTION_TEXT.get(r["action"], r["action"]),
                       probabilidad_caida=r.get("probability"))
        elif r["type"] == "event" and r.get("event") == "sos":
            out.update(tipo="SOS (botón del collar)")
        elif r["type"] == "event" and r.get("event") == "fall_confirmed":
            out.update(tipo="el collar confirmó una caída (máquina de estados, antes de la IA)")
        elif r["type"] == "event" and r.get("event") == "ai_fall":
            out.update(tipo="la IA del collar detectó una caída que sus reglas habían descartado")
        elif r["type"] == "event":
            out.update(tipo=f"evento del collar: {r.get('event')}")
        elif r["type"] == "link":
            out.update(tipo="enlace recuperado" if r.get("paired") else "se perdió el enlace con el collar")
        elif r["type"] == "status":
            out.update(tipo="detección activada" if r.get("active") else "detección en pausa")
        elif r["type"] == "window_incomplete":
            out.update(tipo="ventana de señal incompleta (se perdió un fragmento por radio)")
        return out

    def _since(self, horas: float) -> float:
        return self.clock() - float(horas) * 3600

    # ------------------------------------------------------------------ consultas
    def listar_nodos(self) -> dict:
        """Dispositivos conocidos: último contacto, si el enlace está bien y si la detección está activa."""
        nodes: dict[str, dict] = {}
        for r in self.history.query():
            n = nodes.setdefault(r["device"], {"dispositivo": r["device"], "tipo": "collar (vía Master)",
                                               "ultimo_contacto": None, "enlace": "desconocido",
                                               "deteccion": "desconocido", "_t": 0})
            n["_t"] = max(n["_t"], r["t"])
            if r["type"] == "link":
                n["enlace"] = "conectado" if r.get("paired") else "sin enlace"
            elif r["type"] == "status":
                n["deteccion"] = "activa" if r.get("active") else "en pausa"
            elif r["type"] in ("event", "decision"):
                n["enlace"] = "conectado" if n["enlace"] == "desconocido" else n["enlace"]
        open_incs = [i for i in self._incidents() if i["state"] in (OPEN, UNANSWERED)]
        out = []
        for n in nodes.values():
            n["ultimo_contacto"] = fmt_time(n.pop("_t"))
            n["alertas_sin_atender"] = sum(1 for i in open_incs if i["device"] == n["dispositivo"])
            out.append(n)
        return {"ahora": fmt_time(self.clock()), "nodos": out}

    def eventos_recientes(self, horas: float = 24, incluir_todo: bool = False) -> dict:
        """Lo que pasó en las últimas `horas`. Por defecto: impactos analizados, SOS, enlace y pausas.
        incluir_todo=True suma los pasos intermedios de la máquina de estados del collar."""
        recs = self.history.query(since=self._since(horas))
        if not incluir_todo:
            recs = [r for r in recs if r["type"] != "event" or r.get("event") in MAIN_EVENTS]
        items = [self._brief(r) for r in recs][-50:]
        return {"desde": fmt_time(self._since(horas)), "hasta": fmt_time(self.clock()),
                "cantidad": len(items), "eventos": items}

    def detalle_evento(self, id: str) -> dict:
        """Un registro con sus valores (impacto, giro, inclinación), la probabilidad del modelo y la alerta asociada."""
        r = self.history.get(id)
        if r is None:
            return {"error": f"no existe el evento {id}"}
        out = {**self._brief(r), "registro": {k: v for k, v in r.items() if k not in ("id",)}}
        if r["type"] == "decision" and r.get("impact_ts_ms") is not None:
            t0 = r["impact_ts_ms"]
            rel = [e for e in self.history.query(since=r["t"] - 120, until=r["t"] + 120, device=r["device"],
                                                 types={"event"})
                   if isinstance(e.get("ts_ms"), (int, float)) and t0 <= e["ts_ms"] <= t0 + 15000]
            out["eventos_del_collar"] = [{"evento": e.get("event"), "ts_ms": e.get("ts_ms"),
                                          "pico_impacto_g": e.get("peak_impact_svm_g"),
                                          "pico_giro_dps": e.get("peak_gyro_dps"),
                                          "cambio_inclinacion_grados": e.get("tilt_change_deg")} for e in rel]
        inc = self._incident_for_ref(r["id"])
        if inc:
            out["alerta"] = self._brief_incident(inc)
        return out

    def incidentes(self, horas: float = 168, solo_abiertos: bool = False) -> dict:
        """Alertas enviadas a los contactos (caídas y SOS) y quién las atendió."""
        since = self._since(horas)
        incs = [i for i in self._incidents() if i["created"] >= since]
        if solo_abiertos:
            incs = [i for i in incs if i["state"] in (OPEN, UNANSWERED)]
        incs.sort(key=lambda i: i["created"])
        return {"desde": fmt_time(since), "cantidad": len(incs), "incidentes": [self._brief_incident(i) for i in incs]}

    def reporte_incidente(self, id: str) -> dict:
        """Reporte de una alerta: qué la disparó, confianza del modelo, a quién se avisó, cuánto tardaron en responder
        y si el collar perdió señal cerca de ese momento."""
        inc = self.escalator.get(id) if self.escalator else None
        if inc is None:
            return {"error": f"no existe la alerta {id}"}
        out = {**self._brief_incident(inc), "detalle": inc.get("detail"), **self._response(inc)}
        origin = self.history.get(inc["ref"]) if inc.get("ref") else None
        if origin is not None:
            out["origen"] = self.detalle_evento(origin["id"])
        timeline = []
        for h in inc["history"]:
            line = {"hora": fmt_time(h["t"]), "accion": h["action"]}
            if h.get("to"):
                line["a"] = h["to"]
            if h.get("by"):
                line["por"] = h["by"]
            if h.get("sent") is False:
                line["no_se_pudo_enviar"] = h.get("reason")
            timeline.append(line)
        out["linea_de_tiempo"] = timeline
        links = self.history.query(since=inc["created"] - 600, until=inc["created"] + 600, device=inc["device"],
                                   types={"link"})
        out["cortes_de_enlace_cerca"] = [fmt_time(r["t"]) for r in links if not r.get("paired")]
        return out

    def resumen(self, dias: float = 7) -> dict:
        """Números de un período: impactos, alertas, falsas alarmas descartadas, SOS, cortes de enlace,
        pausas y tiempos de respuesta de los contactos."""
        since = self._since(dias * 24)
        recs = self.history.query(since=since)
        dec = [r for r in recs if r["type"] == "decision"]
        incs = [i for i in self._incidents() if i["created"] >= since]
        resp = [self._response(i)["segundos_hasta_atender"] for i in incs]
        resp = [x for x in resp if x is not None]
        by_kind: dict[str, int] = {}
        for i in incs:
            by_kind[i["kind"]] = by_kind.get(i["kind"], 0) + 1
        return {
            "desde": fmt_time(since), "hasta": fmt_time(self.clock()),
            "impactos_analizados": len(dec),
            "alertas_collar_e_ia": sum(1 for r in dec if r["action"] == "alert"),
            "alertas_solo_collar": sum(1 for r in dec if r["action"] == "alert_collar"),
            "alertas_solo_ia": sum(1 for r in dec if r["action"] == "alert_ai"),
            "alertas_sin_verificar": sum(1 for r in dec if r["action"] == "alert_unverified"),
            "impactos_sin_alerta": sum(1 for r in dec if r["action"] == "no_alert"),
            "alertas_de_la_ia_del_collar": sum(1 for r in recs if r["type"] == "event" and r.get("event") == "ai_fall"),
            "sos": sum(1 for r in recs if r["type"] == "event" and r.get("event") == "sos"),
            "cortes_de_enlace": sum(1 for r in recs if r["type"] == "link" and not r.get("paired")),
            "pausas_de_deteccion": sum(1 for r in recs if r["type"] == "status" and not r.get("active")),
            "alertas_a_contactos": len(incs),
            "alertas_por_tipo": {KIND_TITLES.get(k, k): v for k, v in by_kind.items()},
            "alertas_que_nadie_atendio": sum(1 for i in incs if self._response(i)["atendio"] is None
                                             and i["state"] != RESOLVED),
            "respuesta_promedio": fmt_duration(sum(resp) / len(resp)) if resp else None,
            "respuesta_mas_lenta": fmt_duration(max(resp)) if resp else None,
        }

    # ------------------------------------------------------------------ acciones
    def reconocer_alerta(self, id: str, quien: str) -> dict:
        """Marca una alerta como atendida por `quien` (frena el escalamiento)."""
        if not self.escalator:
            return {"ok": False, "error": "no hay contactos configurados"}
        inc = self.escalator.acknowledge(id, quien)
        return {"ok": inc is not None, "alerta": self._brief_incident(inc) if inc else None,
                "error": None if inc else "no existe, ya la atiende alguien o ya está resuelta"}

    def cerrar_alerta(self, id: str, quien: str) -> dict:
        """Marca una alerta como resuelta y apaga la alerta del collar (reset_alert)."""
        if not self.escalator:
            return {"ok": False, "error": "no hay contactos configurados"}
        inc = self.escalator.resolve(id, quien)
        if inc is None:
            return {"ok": False, "error": "no existe o ya estaba resuelta"}
        return {"ok": True, "alerta": self._brief_incident(inc), "collar_reseteado": self._cmd({"cmd": "reset_alert"})}

    def pausar_nodo(self, confirmar: bool = False) -> dict:
        """Pausa la detección de caídas del collar. Mientras está en pausa NO detecta caídas (el SOS sigue andando).
        Sin confirmar=True no hace nada: devuelve la advertencia para mostrarle al cuidador."""
        if not confirmar:
            return {"ok": False, "necesita_confirmacion": True,
                    "advertencia": "Con la detección en pausa el collar no avisa si hay una caída. "
                                   "El botón SOS sigue funcionando. ¿Confirmás que la pause?"}
        return {"ok": self._cmd({"cmd": "set_active", "value": False}) is True, "deteccion": "en pausa (pedido)"}

    def activar_nodo(self) -> dict:
        """Activa la detección de caídas del collar."""
        return {"ok": self._cmd({"cmd": "set_active", "value": True}) is True, "deteccion": "activa (pedido)"}

    def _cmd(self, cmd: dict):
        if self.send_command is None:
            return "no disponible desde acá todavía (hace falta el puente conectado al Master)"
        try:
            return bool(self.send_command(cmd))
        except Exception as exc:
            return f"falló: {exc}"


# Esquemas para el modelo de lenguaje (formato "tools" de chat completions, OpenAI-compatible)
def _fn(name, desc, props=None, required=None):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props or {}, "required": required or []}}}


TOOL_SCHEMAS = [
    _fn("listar_nodos", GuardLifeTools.listar_nodos.__doc__),
    _fn("eventos_recientes", GuardLifeTools.eventos_recientes.__doc__,
        {"horas": {"type": "number", "description": "cuántas horas hacia atrás (24 por defecto)"},
         "incluir_todo": {"type": "boolean"}}),
    _fn("detalle_evento", GuardLifeTools.detalle_evento.__doc__, {"id": {"type": "string"}}, ["id"]),
    _fn("incidentes", GuardLifeTools.incidentes.__doc__,
        {"horas": {"type": "number", "description": "168 = una semana"}, "solo_abiertos": {"type": "boolean"}}),
    _fn("reporte_incidente", GuardLifeTools.reporte_incidente.__doc__, {"id": {"type": "string"}}, ["id"]),
    _fn("resumen", GuardLifeTools.resumen.__doc__, {"dias": {"type": "number", "description": "7 por defecto"}}),
    _fn("reconocer_alerta", GuardLifeTools.reconocer_alerta.__doc__,
        {"id": {"type": "string"}, "quien": {"type": "string"}}, ["id", "quien"]),
    _fn("cerrar_alerta", GuardLifeTools.cerrar_alerta.__doc__,
        {"id": {"type": "string"}, "quien": {"type": "string"}}, ["id", "quien"]),
    _fn("pausar_nodo", GuardLifeTools.pausar_nodo.__doc__, {"confirmar": {"type": "boolean"}}),
    _fn("activar_nodo", GuardLifeTools.activar_nodo.__doc__),
]
TOOL_NAMES = [s["function"]["name"] for s in TOOL_SCHEMAS]


class CommandQueue:
    """Cola de comandos para el Master cuando quien los pide no tiene el puerto serie
    (por ejemplo el servidor MCP corriendo aparte). El puente la vacía y los manda."""

    def __init__(self, store):
        self.store = store

    def push(self, cmd: dict) -> bool:
        data = self.store.load()
        data.setdefault("pending", []).append(cmd)
        self.store.save(data)
        return True

    def pop_all(self) -> list[dict]:
        data = self.store.load()
        cmds = data.get("pending", [])
        if cmds:
            data["pending"] = []
            self.store.save(data)
        return cmds
