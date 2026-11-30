"""
Política de decisión de GuardLife AI: quién tiene la última palabra.

Regla: lo que el collar confirma no se silencia; la IA suma las caídas que el
collar deja pasar. Por cada ventana (un impacto que detectó el collar):

  collar confirmó   IA >= umbral   -> ALERT            (coinciden)
  collar confirmó   IA <  umbral   -> ALERT_COLLAR     (avisa igual; la IA la ve dudosa)
  collar confirmó   IA no responde -> ALERT_UNVERIFIED (avisa con lo que decidió el collar)
  collar descartó   IA >= umbral   -> ALERT_AI         (la IA rescata una caída dudosa)
  collar descartó   IA <  umbral   -> NO_ALERT         (queda registrado)
  collar descartó   IA no responde -> NO_ALERT

El SOS no pasa por acá: siempre es alerta. Este camino es determinista y no
depende del agente: el agente solo informa.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

ALERT = "alert"
ALERT_COLLAR = "alert_collar"
ALERT_AI = "alert_ai"
ALERT_UNVERIFIED = "alert_unverified"
NO_ALERT = "no_alert"
ALERT_ACTIONS = (ALERT, ALERT_COLLAR, ALERT_AI, ALERT_UNVERIFIED)
COLLAR_CONFIRMED = "fall_confirmed"


@dataclass
class Decision:
    action: str                 # una de ALERT_ACTIONS o NO_ALERT
    probability: float | None   # salida del modelo (None si no se pudo usar)
    collar_outcome: str         # lo que decidió la máquina del collar
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def notify(self) -> bool:
        return self.action in ALERT_ACTIONS


def decide(probability: float | None, collar_outcome: str, threshold: float) -> Decision:
    confirmed = collar_outcome == COLLAR_CONFIRMED
    if probability is None:
        if confirmed:
            return Decision(ALERT_UNVERIFIED, None, collar_outcome,
                            "el collar confirmó la caída; la IA no respondió")
        return Decision(NO_ALERT, None, collar_outcome, "el collar la descartó; la IA no respondió")
    p = f"{probability:.0%}"
    if confirmed and probability >= threshold:
        return Decision(ALERT, probability, collar_outcome, f"el collar y la IA coinciden: caída ({p})")
    if confirmed:
        return Decision(ALERT_COLLAR, probability, collar_outcome,
                        f"el collar confirmó la caída; la IA la ve dudosa ({p})")
    if probability >= threshold:
        return Decision(ALERT_AI, probability, collar_outcome,
                        f"el collar no la confirmó, pero la IA la clasifica como caída ({p})")
    return Decision(NO_ALERT, probability, collar_outcome,
                    f"el collar la descartó y la IA también ({p} < {threshold:.0%})")


def alert_text(decision: Decision, device: str, window_id) -> str:
    head = {
        ALERT: "🚨 Caída detectada",
        ALERT_COLLAR: "🚨 Posible caída (la confirmó el collar)",
        ALERT_AI: "🚨 Posible caída (la detectó la IA)",
        ALERT_UNVERIFIED: "🚨 Posible caída (sin verificar por la IA)",
    }.get(decision.action, "Impacto registrado, sin alerta")
    return f"{head}\nDispositivo: {device}\nVentana: {window_id}\n{decision.reason}"


def alert_trial(collar_confirmed: bool, probs, threshold: float) -> bool:
    """Para evaluar por toma: hay alerta si el collar confirmó o si alguna ventana supera el umbral."""
    return bool(collar_confirmed) or any(p is not None and p == p and p >= threshold for p in probs)
