"""
Red convolucional 1D de GuardLife AI: entrada, y la inferencia en numpy.

La red se entrena con MindSpore (entrenamiento/train_cnn_mindspore.py, en ModelArts o
en la PC) y se exporta a dos formatos:
  - cnn.mindir  para servirla con MindSpore (ModelArts);
  - cnn.json    los pesos, para correrla acá con numpy (FunctionGraph, puente), sin
                instalar MindSpore. El entrenamiento verifica que las dos den lo mismo.

Entrada: la misma ventana que manda el collar (400 muestras a 100 Hz, 150 antes del
impacto), pasada a 50 Hz (promedio de a 2: 200 pasos) y a 4 canales que NO dependen de
cómo esté montado el sensor:
  0  módulo de la aceleración (SVM) [g]
  1  módulo del giro [°/s]
  2  ángulo entre la aceleración y la del reposo previo (primeros 0,5 s) [°]
  3  componente de la aceleración sobre la dirección del reposo previo [g]
Así lo aprendido con el sensor de FallAllD vale para el collar aunque los ejes no coincidan.

Arquitectura (igual acá y en MindSpore), unos 4.000 parámetros:
  conv(4→8, k7) ReLU maxpool2 → conv(8→16, k5) ReLU maxpool2 → conv(16→16, k5) ReLU
  → [promedio, máximo] en el tiempo (32) → densa 32→16 ReLU → densa 16→1 → sigmoide
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

WIN, PRE = 400, 150
BASELINE = 50       # primeros 0,5 s (a 100 Hz): el reposo previo
DOWNSAMPLE = 2      # 100 Hz → 50 Hz
STEPS = WIN // DOWNSAMPLE
CHANNELS = ["svm_g", "gyro_dps", "tilt_deg", "vertical_g"]
DEFAULT_CNN = Path(__file__).with_name("cnn.json")


def align_window(signal: np.ndarray, pre: int) -> np.ndarray:
    """Lleva la ventana a 400 muestras con el impacto en la 150 (repite los bordes si falta)."""
    s = np.asarray(signal, dtype=np.float32)
    idx = np.clip(np.arange(WIN) + (pre - PRE), 0, len(s) - 1)
    return s[idx]


def channels(windows: np.ndarray) -> np.ndarray:
    """(N, 400, 6) o (400, 6) en g y °/s → (N, 4, 200) o (4, 200), float32."""
    w = np.asarray(windows, dtype=np.float32)
    single = w.ndim == 2
    if single:
        w = w[None]
    acc, gyr = w[..., :3], w[..., 3:]
    svm = np.sqrt((acc ** 2).sum(-1))
    gm = np.sqrt((gyr ** 2).sum(-1))
    base = acc[:, :BASELINE].mean(1)
    bn = base / np.maximum(np.linalg.norm(base, axis=-1, keepdims=True), 1e-6)
    vert = (acc * bn[:, None, :]).sum(-1)
    tilt = np.degrees(np.arccos(np.clip(vert / np.maximum(svm, 1e-6), -1.0, 1.0)))
    out = np.stack([svm, gm, tilt, vert], 1).astype(np.float32)
    out = out.reshape(out.shape[0], out.shape[1], STEPS, DOWNSAMPLE).mean(-1)
    return out[0] if single else out


# --- inferencia en numpy ---------------------------------------------------------

def _conv1d(x: np.ndarray, w: np.ndarray, b: np.ndarray) -> np.ndarray:
    """x (C, L), w (O, C, k), padding k//2: (O, L). Correlación, como MindSpore/PyTorch."""
    k = w.shape[-1]
    p = k // 2
    L = x.shape[1]
    xp = np.pad(x, ((0, 0), (p, p)))
    out = np.zeros((w.shape[0], L), np.float64)
    for j in range(k):  # sin sliding_window_view: anda con numpy viejos (runtimes de ModelArts)
        out += w[:, :, j].astype(np.float64) @ xp[:, j:j + L]
    return (out + b[:, None]).astype(np.float32)


def _pool2(x: np.ndarray) -> np.ndarray:
    L = x.shape[1] // 2 * 2
    return x[:, :L].reshape(x.shape[0], -1, 2).max(-1)


def forward(params: dict, ch: np.ndarray) -> float:
    """ch: (4, 200) ya normalizado. Devuelve el logit."""
    relu = lambda v: np.maximum(v, 0.0)  # noqa: E731
    h = _pool2(relu(_conv1d(ch, params["conv1.w"], params["conv1.b"])))
    h = _pool2(relu(_conv1d(h, params["conv2.w"], params["conv2.b"])))
    h = relu(_conv1d(h, params["conv3.w"], params["conv3.b"]))
    z = np.concatenate([h.mean(1), h.max(1)])
    z = relu(params["fc1.w"] @ z + params["fc1.b"])
    return float((params["fc2.w"] @ z + params["fc2.b"])[0])


class CnnModel:
    """Misma interfaz que FallModel (predictor.py): threshold y predict_window(signal, pre)."""

    def __init__(self, path: str | Path = DEFAULT_CNN):
        spec = json.loads(Path(path).read_text(encoding="utf-8"))
        if spec.get("format") != "guardlife-cnn-v1" or spec.get("channels") != CHANNELS:
            raise ValueError("cnn.json no es de esta versión de la red: reentrenar")
        self.spec = spec
        self.threshold = float(spec["threshold"])
        self.mean = np.asarray(spec["norm_mean"], np.float32)[:, None]
        self.std = np.asarray(spec["norm_std"], np.float32)[:, None]
        self.params = {k: np.asarray(v, np.float32) for k, v in spec["params"].items()}

    def logit_window(self, signal: np.ndarray, pre: int) -> float:
        ch = (channels(align_window(signal, pre)) - self.mean) / self.std
        return forward(self.params, ch)

    def predict_window(self, signal: np.ndarray, pre: int) -> float:
        return 1.0 / (1.0 + math.exp(-self.logit_window(signal, pre)))


class EnsembleModel:
    """Promedio de las probabilidades de los árboles (FallModel) y de la red (CnnModel)."""

    def __init__(self, models, threshold: float = 0.5):
        self.models = list(models)
        self.threshold = threshold

    def predict_window(self, signal: np.ndarray, pre: int) -> float:
        return float(np.mean([m.predict_window(signal, pre) for m in self.models]))
