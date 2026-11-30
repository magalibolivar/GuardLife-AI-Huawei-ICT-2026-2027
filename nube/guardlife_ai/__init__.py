"""
GuardLife AI: modelo de verificación de caídas y política de decisión.

Uso típico (FunctionGraph, ModelArts o el puente en modo local):

    from guardlife_ai import analyze_window_message
    result = analyze_window_message(linea_json_del_master)
    result["decision"]["action"]  # "alert" | "alert_collar" | "alert_ai" | "alert_unverified" | "no_alert"
"""

from __future__ import annotations

import os

from .policy import (ALERT, ALERT_ACTIONS, ALERT_AI, ALERT_COLLAR, ALERT_UNVERIFIED, NO_ALERT, Decision,
                     alert_text, decide)
from .predictor import FallModel
from .window import decode_window

_MODEL = None

# Qué modelo decide (variable GUARDLIFE_MODEL):
#   arboles   gradient boosting sobre 17 variables (model.json)
#   red       red convolucional 1D entrenada con MindSpore (cnn.json, inferencia en numpy)
#   promedio  promedio de las dos probabilidades
MODEL_KINDS = ("arboles", "red", "promedio")
DEFAULT_MODEL_KIND = "promedio"


def get_model():
    global _MODEL
    if _MODEL is None:
        _MODEL = load_model(os.environ.get("GUARDLIFE_MODEL", DEFAULT_MODEL_KIND))
    return _MODEL


def load_model(kind: str):
    from .cnn import DEFAULT_CNN, CnnModel, EnsembleModel

    kind = (kind or DEFAULT_MODEL_KIND).strip().lower()
    if kind not in MODEL_KINDS:
        raise ValueError(f"GUARDLIFE_MODEL tiene que ser uno de {MODEL_KINDS}, no {kind!r}")
    if kind == "arboles":
        return FallModel()
    if not DEFAULT_CNN.exists():
        raise FileNotFoundError("falta guardlife_ai/cnn.json: entrenar la red (train_cnn_mindspore.py)")
    if kind == "red":
        return CnnModel()
    return EnsembleModel([FallModel(), CnnModel()])


def analyze_window_message(msg, probability_override: float | None = None, use_model: bool = True) -> dict:
    """Decodifica la ventana, corre el modelo y aplica la política.

    probability_override: probabilidad que ya calculó otro servicio (por ejemplo
    ModelArts); si se pasa, no se corre el modelo local.
    """
    w = decode_window(msg)
    model = get_model()
    prob = probability_override
    error = None
    if prob is None and use_model:
        try:
            prob = model.predict_window(w["signal"], int(w["pre"]))
        except Exception as exc:  # ventana rara: decide el collar
            error = str(exc)
            prob = None
    decision = decide(prob, w.get("outcome", ""), model.threshold)
    return {
        "window_id": w.get("id"),
        "impact_ts_ms": w.get("impact_ts_ms"),
        "n": w.get("n"),
        "decision": decision.to_dict(),
        "notify": decision.notify,
        "error": error,
    }


__all__ = ["analyze_window_message", "decode_window", "FallModel", "decide", "alert_text", "get_model",
           "load_model", "MODEL_KINDS",
           "Decision", "ALERT", "ALERT_COLLAR", "ALERT_AI", "ALERT_UNVERIFIED", "ALERT_ACTIONS", "NO_ALERT"]
