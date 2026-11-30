"""
Cuándo se avisa, igual en el puente y en FunctionGraph (ver policy.py para la regla).

  1. El collar confirma una caída (evento fall_confirmed): se avisa YA, sin esperar a la
     IA. Así lo que confirma el collar nunca depende de la nube ni de que llegue la ventana.
  2. Llega la ventana de ese impacto (unos 0,3 s después): la IA no abre otra alerta,
     le suma una nota a la que ya salió («la IA coincide» o «la IA la ve dudosa»).
  3. Ventana de un impacto que el collar descartó: si la IA ve una caída, abre su propia
     alerta («la detectó la IA»).
  4. El SOS se maneja aparte: siempre es alerta.
"""

from __future__ import annotations

from .escalation import Escalator, kind_for_decision, window_key
from .policy import ALERT, ALERT_COLLAR, ALERT_UNVERIFIED, COLLAR_CONFIRMED, Decision

PENDING_AI = "El collar confirmó la caída. La IA la está analizando."


def collar_key(device: str, ev: dict) -> str:
    return f"{device}:fall:{ev.get('ts_ms')}"


def on_collar_fall(esc: Escalator, device: str, ev: dict, ref: str | None = None) -> dict:
    inc = esc.open_incident("fall_collar_live", device, collar_key(device, ev), PENDING_AI, ref=ref,
                            extra={"collar_ts_ms": ev.get("ts_ms")})
    return {"incident": inc["id"] if inc else None, "duplicate": inc is None, "alert": "collar"}


def ai_note(decision: Decision) -> str:
    p = "" if decision.probability is None else f" ({decision.probability:.0%})"
    return {
        ALERT: f"🧠 La IA coincide: es una caída{p}.",
        ALERT_COLLAR: f"🧠 La IA la ve dudosa{p}: puede ser una falsa alarma (collar golpeado o soltado). "
                      "Igual confirmalo.",
        ALERT_UNVERIFIED: "🧠 La IA no pudo analizarla: vale lo que decidió el collar.",
    }.get(decision.action, decision.reason)


def on_window_decision(esc: Escalator, device: str, msg: dict, decision: Decision, window_id,
                       ref: str | None = None) -> dict:
    if decision.collar_outcome == COLLAR_CONFIRMED:
        inc = esc.find_collar_incident(device, msg.get("impact_ts_ms"))
        if inc is not None:
            esc.annotate(inc["id"], ai_note(decision),
                         {"ai_action": decision.action, "ai_probability": decision.probability, "ai_ref": ref})
            return {"incident": inc["id"], "annotated": True}
        # no llegó el evento del collar: la ventana abre la alerta (sigue sin silenciarse)
    if not decision.notify:
        return {"incident": None}
    detail = f"Ventana: {window_id}\n{decision.reason}"
    inc = esc.open_incident(kind_for_decision(decision.action), device, window_key(device, msg), detail, ref=ref,
                            extra={"ai_action": decision.action, "ai_probability": decision.probability})
    return {"incident": inc["id"] if inc else None, "duplicate": inc is None}
