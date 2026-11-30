# coding:utf-8
"""
Servicio en tiempo real de ModelArts para GuardLife AI (motor Scikit_Learn).

Paquete que se sube a OBS (carpeta "model/"):
  model/config.json
  model/customize_service.py      (este archivo)
  model/model.json                (copia de guardlife_ai/model.json)
  model/guardlife_ai/             (el paquete entero)

Pedido:   {"window": {<línea {"type":"window",...} del Master>}}
          o {"windows": [ ... ]} para varias.
Respuesta: {"probability": 0.97, "threshold": 0.5, "decision": {...}}
           o {"results": [ ... ]} para varias.

El modelo se evalúa con guardlife_ai/predictor.py (solo numpy), así que no
depende de la versión de scikit-learn del entorno de ModelArts.
"""

import json
import os
import sys

from model_service.python_model_service import XgSklServingBaseService

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
from guardlife_ai import analyze_window_message, get_model  # noqa: E402


class UserService(XgSklServingBaseService):

    def _preprocess(self, data):
        if isinstance(data, (bytes, str)):
            data = json.loads(data)
        if "windows" in data:
            return list(data["windows"])
        return [data["window"]]

    def _inference(self, data):
        # Se reemplaza la inferencia por defecto porque el modelo no es un
        # pickle de scikit-learn: es guardlife_ai/model.json (ver arriba).
        return [analyze_window_message(w) for w in data]

    def _postprocess(self, data):
        threshold = get_model().threshold
        out = [{"probability": r["decision"]["probability"], "threshold": threshold,
                "decision": r["decision"], "window_id": r["window_id"], "error": r["error"]} for r in data]
        return out[0] if len(out) == 1 else {"results": out}
