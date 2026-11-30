"""
Variables del modelo de GuardLife AI, calculadas SOLO a partir de la ventana de
señal que manda el collar (protocolo ESP-NOW v2, ver modelo/window_format.py).

La ventana tiene 400 muestras a 100 Hz: `pre` (150) antes del impacto y el resto
después. Todas las variables son módulos o ángulos relativos, así que no dependen
de cómo esté montado el sensor en el collar.

Este archivo se usa igual al entrenar (entrenamiento/train_model.py) y al
inferir en la nube (FunctionGraph / ModelArts): si cambia, hay que reentrenar.
"""

from __future__ import annotations

import numpy as np

HZ = 100
BASELINE_SAMPLES = 50       # primeros 0,5 s de la ventana (1,5 a 1,0 s antes del impacto)
SETTLE_SAMPLES = 50         # se ignoran 0,5 s después del impacto para "quietud" e "inclinación"
FREEFALL_G = 0.6            # mismo umbral que la máquina de estados
STILL_BAND_G = 0.15         # ídem

FEATURES = [
    "svm_max", "svm_min_pre", "svm_mean_pre", "svm_std_pre", "ff_samples", "ff_longest",
    "svm_mean_post", "svm_std_post", "still_frac_late", "still_frac_post", "jerk_max",
    "gyro_max", "gyro_mean_pre", "gyro_mean_late", "gyro_std_late", "tilt_late", "tilt_post",
]


def _longest_run(mask: np.ndarray) -> int:
    best = run = 0
    for m in mask:
        run = run + 1 if m else 0
        best = max(best, run)
    return best


def _angle_deg(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na < 1e-9 or nb < 1e-9:
        return 0.0
    return float(np.degrees(np.arccos(np.clip(np.dot(a, b) / (na * nb), -1.0, 1.0))))


def window_features(signal: np.ndarray, pre: int) -> np.ndarray:
    """signal: (n, 6) en g y °/s; pre: índice del impacto dentro de la ventana."""
    signal = np.asarray(signal, dtype=np.float64)
    if signal.ndim != 2 or signal.shape[1] != 6:
        raise ValueError("la ventana tiene que ser (n, 6)")
    if not (BASELINE_SAMPLES <= pre < len(signal) - SETTLE_SAMPLES - 10):
        raise ValueError(f"impacto fuera de rango: pre={pre}, n={len(signal)}")
    acc, gyr = signal[:, :3], signal[:, 3:]
    svm = np.sqrt((acc ** 2).sum(1))
    gm = np.sqrt((gyr ** 2).sum(1))
    pre_s, post_s = svm[:pre], svm[pre:]
    late = slice(pre + SETTLE_SAMPLES, len(signal))
    ff = pre_s < FREEFALL_G
    baseline = acc[:BASELINE_SAMPLES].mean(0)
    return np.array([
        svm.max(), pre_s.min(), pre_s.mean(), pre_s.std(), ff.sum(), _longest_run(ff),
        post_s.mean(), post_s.std(),
        np.mean(np.abs(svm[late] - 1) <= STILL_BAND_G), np.mean(np.abs(post_s - 1) <= STILL_BAND_G),
        np.abs(np.diff(svm)).max() * HZ,
        gm.max(), gm[:pre].mean(), gm[late].mean(), gm[late].std(),
        _angle_deg(baseline, acc[late].mean(0)), _angle_deg(baseline, acc[pre:].mean(0)),
    ], dtype=np.float64)
