"""
Verifica que la red DENTRO del collar (pulsera/main/edge_ai.c) dé lo mismo que la red
de la nube (nube/guardlife_ai/cnn.py, numpy) sobre las mismas ventanas.

  python tests_host/test_edge_ai.py                       # ventanas guardadas (sin dataset)
  python tests_host/test_edge_ai.py dataset/convertido/fallalld_neck_full_100hz.npz
  python tests_host/test_edge_ai.py <npz> --write-small   # regenera las ventanas guardadas

Las ventanas se pasan a cuentas int16 como las guarda el collar (±8 g, ±500 °/s), así
que la comparación incluye la cuantización real del sensor.
"""

from __future__ import annotations

import argparse
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nube"))
from guardlife_ai.cnn import CnnModel  # noqa: E402

A_LSB, G_LSB = 4096.0, 65.5
SMALL = Path(__file__).with_name("edge_ai_vectors.dat")
TOL_PROB = 1e-4


def to_counts(w: np.ndarray) -> np.ndarray:
    c = np.empty_like(w, dtype=np.float64)
    c[:, :3] = w[:, :3] * A_LSB
    c[:, 3:] = w[:, 3:] * G_LSB
    return np.clip(np.round(c), -32768, 32767).astype("<i2")


def write_dat(path: Path, wins: list[tuple[np.ndarray, int]]) -> None:
    with open(path, "wb") as f:
        f.write(b"GLW1" + struct.pack("<I", len(wins)))
        for counts, pre in wins:
            f.write(struct.pack("<HHff", len(counts), pre, A_LSB, G_LSB))
            f.write(np.ascontiguousarray(counts, "<i2").tobytes())


def read_dat(path: Path) -> list[tuple[np.ndarray, int]]:
    b = path.read_bytes()
    assert b[:4] == b"GLW1"
    (count,), off, out = struct.unpack_from("<I", b, 4), 8, []
    for _ in range(count):
        n, pre, _a, _g = struct.unpack_from("<HHff", b, off)
        off += 12
        out.append((np.frombuffer(b, "<i2", n * 6, off).reshape(n, 6), pre))
        off += n * 12
    return out


def fallalld_windows(npz: Path):
    sys.path.insert(0, str(ROOT / "nube" / "entrenamiento"))
    sys.path.insert(0, str(ROOT / "modelo"))
    import state_machine as SM
    from train_model import windows_fallalld
    d = windows_fallalld(npz, SM)
    return [(to_counts(w), 150) for w in d["W"]], d["y"]


def build_runner(tmp: Path) -> Path:
    exe = tmp / "edge_ai_runner"
    cmd = ["gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", f"-I{ROOT / 'pulsera' / 'main'}",
           str(ROOT / "tests_host" / "edge_ai_runner.c"), str(ROOT / "pulsera" / "main" / "edge_ai.c"),
           "-lm", "-o", str(exe)]
    subprocess.run(cmd, check=True)
    return exe


def run_c(exe: Path, dat: Path) -> tuple[np.ndarray, int]:
    out = subprocess.run([str(exe), str(dat)], check=True, capture_output=True, text=True).stdout.split("\n")
    probs, macs = [], 0
    for line in out:
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "MACS":
            macs = int(parts[1])
        else:
            assert parts[1] != "ERROR", line
            probs.append(float(parts[2]))
    return np.asarray(probs), macs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("npz", nargs="?", type=Path)
    ap.add_argument("--write-small", action="store_true")
    a = ap.parse_args(argv)

    model = CnnModel()
    y = None
    if a.npz:
        wins, y = fallalld_windows(a.npz)
    else:
        wins = read_dat(SMALL)

    # casos de borde: ventana corta (impacto cerca del principio) y ventana más corta que 400
    extra = []
    if wins:
        c, _ = wins[0]
        extra = [(c[40:], 110), (c[:300], 150)]

    # referencia: la red de la nube sobre la ventana decodificada como en window.decode_window
    ref = np.array([model.predict_window(np.hstack([c[:, :3] / A_LSB, c[:, 3:] / G_LSB]), pre)
                    for c, pre in wins + extra])
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        dat = td / "w.dat"
        write_dat(dat, wins + extra)
        got, macs = run_c(build_runner(td), dat)

    diff = np.abs(got - ref)
    dec_ref, dec_c = ref >= 0.5, got >= 0.5
    mism = np.flatnonzero(dec_ref != dec_c)
    borderline = [i for i in mism if abs(ref[i] - 0.5) < TOL_PROB]
    print(f"{len(ref)} ventanas | diferencia máxima de probabilidad {diff.max():.2e} | "
          f"decisiones distintas {len(mism)} (en el borde: {len(borderline)}) | {macs:,} MAC por ventana")
    ok = diff.max() < TOL_PROB and len(mism) == len(borderline)
    if y is not None:
        n = len(y)
        print(f"FallAllD: {n} ventanas, {int(y.sum())} de caída; la red del collar marca caída en "
              f"{int(dec_c[:n].sum())} (ver results_cnn.json para la validación LOSO)")
    if a.write_small and a.npz:
        rng = np.random.default_rng(0)
        idx = np.r_[rng.choice(np.flatnonzero(y == 1), 6, replace=False),
                    rng.choice(np.flatnonzero(y == 0), 6, replace=False)]
        write_dat(SMALL, [wins[i] for i in idx])
        print(f"guardadas {len(idx)} ventanas en {SMALL.name}")
    print("OK" if ok else "FALLA")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
