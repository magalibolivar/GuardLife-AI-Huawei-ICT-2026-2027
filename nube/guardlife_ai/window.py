"""
Decodifica la ventana de señal que imprime el Master (protocolo ESP-NOW v2):

  {"type":"window","id":7,"impact_ts_ms":123456,"outcome":"fall_confirmed","hz":100,
   "pre":150,"n":400,"accel_lsb_per_g":4096,"gyro_lsb_per_dps":65.5,"data":"<base64>"}

data = n muestras x 6 ejes (ax, ay, az, gx, gy, gz), int16 little-endian.
Copia de modelo/window_format.py para que este paquete se despliegue solo.
"""

from __future__ import annotations

import base64
import json

import numpy as np


def decode_window(msg: str | dict) -> dict:
    m = json.loads(msg) if isinstance(msg, str) else dict(msg)
    if m.get("type") != "window":
        raise ValueError(f"no es una ventana: {m.get('type')}")
    counts = np.frombuffer(base64.b64decode(m["data"]), dtype="<i2").reshape(-1, 6)
    if len(counts) != int(m["n"]):
        raise ValueError(f"la ventana dice n={m['n']} pero trae {len(counts)} muestras")
    signal = counts.astype(np.float64)
    signal[:, :3] /= float(m["accel_lsb_per_g"])
    signal[:, 3:] /= float(m["gyro_lsb_per_dps"])
    m.update(counts=counts, signal=signal)
    return m
