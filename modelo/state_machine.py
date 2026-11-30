"""
Port 1:1 a Python de pulsera/main/fall_detector.c (máquina de estados del collar).

Mismos estados, mismas transiciones y mismos valores por defecto que
pulsera/main/Kconfig.projbuild. Sirve para correr la máquina sobre datasets
grabados y compararla contra el modelo de IA con los mismos datos.

Si se cambia fall_detector.c o un default de Kconfig, hay que cambiarlo acá.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

WARMUP, IDLE, FREE_FALL, IMPACT_CONFIRM, FALL_CONFIRMED = range(5)
STATE_NAMES = ["warmup", "idle", "free_fall", "impact_confirm", "fall_confirmed"]


@dataclass
class Config:
    warmup_ms: int = 2000
    baseline_ema_time_constant_ms: int = 1000
    freefall_svm_threshold_g: float = 0.600
    freefall_min_samples: int = 3
    freefall_watch_window_ms: int = 1200
    impact_svm_threshold_g: float = 2.200
    confirm_window_ms: int = 2500
    still_svm_band_g: float = 0.150
    still_min_fraction: float = 0.70
    tilt_change_threshold_deg: float = 45.0
    min_impact_gyro_dps: float = 150.0


@dataclass
class Candidate:
    """Una detección de impacto y cómo la resolvió la máquina."""
    impact_idx: int
    baseline_vec: np.ndarray
    resolved_idx: int = -1
    confirmed: bool = False
    peak_impact_svm_g: float = 0.0
    peak_gyro_dps: float = 0.0
    tilt_change_deg: float = 0.0
    still_fraction: float = 0.0


@dataclass
class Result:
    confirmed: bool
    confirmed_idx: int
    candidates: list[Candidate] = field(default_factory=list)


def _normalize(v: np.ndarray) -> np.ndarray:
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    return v / n if n > 1e-6 else v


def _angle_deg(a: np.ndarray, b: np.ndarray) -> float:
    ua, ub = _normalize(a.copy()), _normalize(b.copy())
    dot = max(-1.0, min(1.0, float(ua @ ub)))
    return math.degrees(math.acos(dot))


def run(sig: np.ndarray, hz: int = 100, cfg: Config | None = None, stop_on_confirm: bool = True) -> Result:
    """sig: (n, 6) = ax, ay, az [g], gx, gy, gz [°/s], muestreado a `hz`.

    stop_on_confirm=True reproduce el firmware (se traba en FALL_CONFIRMED).
    stop_on_confirm=False sigue después de cada resolución, para listar todos los impactos.
    """
    cfg = cfg or Config()
    dt_ms = 1000 // hz
    acc = sig[:, :3].astype(np.float64)
    svm = np.sqrt((acc ** 2).sum(axis=1))
    gmag = np.sqrt((sig[:, 3:].astype(np.float64) ** 2).sum(axis=1))

    state = WARMUP
    baseline = None
    baseline_last = 0
    warmup_start = None
    ff_count = 0
    impact_deadline = 0
    confirm_deadline = 0
    peak_svm = peak_gyro = 0.0
    total = still = 0
    vec_sum = np.zeros(3)
    cands: list[Candidate] = []
    cur: Candidate | None = None

    def update_baseline(v, ts):
        nonlocal baseline, baseline_last
        if baseline is None:
            baseline = _normalize(v.copy())
            baseline_last = ts
            return
        d = ts - baseline_last
        baseline_last = ts
        if d == 0:
            return
        tau = cfg.baseline_ema_time_constant_ms
        alpha = 1.0 if tau == 0 else d / (tau + d)
        baseline = _normalize(baseline + alpha * (v - baseline))

    for i in range(len(sig)):
        ts = i * dt_ms
        v = acc[i]
        s = svm[i]
        g = gmag[i]

        if state == WARMUP:
            update_baseline(v, ts)
            if warmup_start is None:
                warmup_start = ts
            if ts - warmup_start >= cfg.warmup_ms:
                state = IDLE

        elif state == IDLE:
            update_baseline(v, ts)
            ff_count = ff_count + 1 if s < cfg.freefall_svm_threshold_g else 0
            if ff_count >= cfg.freefall_min_samples:
                ff_count = 0
                state = FREE_FALL
                impact_deadline = ts + cfg.freefall_watch_window_ms
                peak_svm, peak_gyro = s, g

        elif state == FREE_FALL:
            peak_svm = max(peak_svm, s)
            peak_gyro = max(peak_gyro, g)
            if s >= cfg.impact_svm_threshold_g:
                state = IMPACT_CONFIRM
                confirm_deadline = ts + cfg.confirm_window_ms
                total = still = 0
                vec_sum[:] = 0
                cur = Candidate(impact_idx=i, baseline_vec=baseline.copy())
            elif ts >= impact_deadline:
                state = IDLE

        elif state == IMPACT_CONFIRM:
            peak_svm = max(peak_svm, s)
            peak_gyro = max(peak_gyro, g)
            total += 1
            if abs(s - 1.0) <= cfg.still_svm_band_g:
                still += 1
            vec_sum += v
            if ts >= confirm_deadline:
                frac = still / total if total else 0.0
                avg = vec_sum / (total if total else 1)
                tilt = _angle_deg(baseline, avg)
                ok = (frac >= cfg.still_min_fraction and tilt >= cfg.tilt_change_threshold_deg
                      and peak_gyro >= cfg.min_impact_gyro_dps)
                cur.resolved_idx = i
                cur.confirmed = ok
                cur.peak_impact_svm_g = peak_svm
                cur.peak_gyro_dps = peak_gyro
                cur.tilt_change_deg = tilt
                cur.still_fraction = frac
                cands.append(cur)
                cur = None
                if ok and stop_on_confirm:
                    state = FALL_CONFIRMED
                    return Result(True, i, cands)
                # stop_on_confirm=False: sigue buscando impactos (para juntar todos
                # los candidatos de un ensayo); el firmware real se queda trabado.
                state = IDLE

        elif state == FALL_CONFIRMED:
            break

    confirmed = any(c.confirmed for c in cands)
    idx = next((c.resolved_idx for c in cands if c.confirmed), -1)
    return Result(confirmed, idx, cands)
