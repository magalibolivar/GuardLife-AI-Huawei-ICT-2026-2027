"""
Formato de la ventana de señal que el Master imprime por serie (protocolo ESP-NOW v2).

Línea JSON:
  {"type":"window","id":7,"impact_ts_ms":123456,"outcome":"fall_confirmed","hz":100,
   "pre":150,"n":400,"accel_lsb_per_g":4096,"gyro_lsb_per_dps":65.5,"data":"<base64>"}

data: n muestras x 6 ejes (ax, ay, az, gx, gy, gz), int16 little-endian, muestra tras muestra.
Es la entrada del modelo de verificación (ver evaluate_fallalld.py: ventana de 1,5 s antes
y 2,5 s después del impacto a 100 Hz).
"""

from __future__ import annotations

import base64
import json

import numpy as np


def decode_window(msg: str | dict) -> dict:
    """Devuelve el mensaje con `signal` (n, 6) en g y °/s, y `counts` (n, 6) crudos."""
    m = json.loads(msg) if isinstance(msg, str) else dict(msg)
    if m.get("type") != "window":
        raise ValueError(f"no es una ventana: {m.get('type')}")
    raw = base64.b64decode(m["data"])
    counts = np.frombuffer(raw, dtype="<i2").reshape(-1, 6)
    if len(counts) != m["n"]:
        raise ValueError(f"la ventana dice n={m['n']} pero trae {len(counts)} muestras")
    signal = counts.astype(np.float64)
    signal[:, :3] /= m["accel_lsb_per_g"]
    signal[:, 3:] /= m["gyro_lsb_per_dps"]
    m.update(counts=counts, signal=signal)
    return m
