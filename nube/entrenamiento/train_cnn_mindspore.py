"""
Entrena la red convolucional 1D de GuardLife AI con MindSpore y la exporta.

Mismas ventanas que el modelo de árboles (train_model.py): las que manda el collar en
cada impacto que detecta la máquina de estados. Entrada y arquitectura en
guardlife_ai/cnn.py.

1. Valida dejando una persona afuera por vez y lo compara, toma por toma, con la
   máquina de estados sola, con el modelo de árboles y con el promedio de los dos
   (los árboles necesitan scikit-learn; sin él se saltean).
2. Entrena con todo y exporta:
     cnn.mindir   para servir con MindSpore (ModelArts)
     cnn.json     pesos para guardlife_ai/cnn.py (numpy, sin MindSpore)
   y verifica que las dos den lo mismo.

En la PC:
  python entrenamiento/train_cnn_mindspore.py --data_url ../dataset/convertido --train_url salida/ \\
      --state-machine ../modelo
En ModelArts (trabajo de entrenamiento, imagen predefinida de MindSpore, CPU alcanza):
  archivo de arranque: entrenamiento/train_cnn_mindspore.py; entrada data_url = carpeta de OBS con
  fallalld_neck_full_100hz.npz (y propio_100hz.npz si hay); salida train_url. Ver nube/README.md.

--data_url es una carpeta: usa fallalld_neck_full_100hz.npz y, si está, propio_100hz.npz.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
NUBE = HERE.parent
sys.path.insert(0, str(NUBE))
sys.path.insert(0, str(HERE))
from guardlife_ai.cnn import CHANNELS, STEPS, CnnModel, channels  # noqa: E402
from train_model import (metrics, policy_predictions, trial_predictions, windows_fallalld,  # noqa: E402
                         windows_propio)

THRESHOLD = 0.5
HP = dict(epochs=30, batch=64, lr=1e-3, weight_decay=1e-4, dropout=0.3, shift=10, seed=0)


def build_net(dropout: float):
    import mindspore.nn as nn
    import mindspore.ops as ops

    class GuardLifeCNN(nn.Cell):
        def __init__(self):
            super().__init__()
            self.conv1 = nn.Conv1d(len(CHANNELS), 8, 7, pad_mode="pad", padding=3, has_bias=True)
            self.conv2 = nn.Conv1d(8, 16, 5, pad_mode="pad", padding=2, has_bias=True)
            self.conv3 = nn.Conv1d(16, 16, 5, pad_mode="pad", padding=2, has_bias=True)
            self.pool = nn.MaxPool1d(kernel_size=2, stride=2)
            self.relu = nn.ReLU()
            self.fc1 = nn.Dense(32, 16)
            self.fc2 = nn.Dense(16, 1)
            self.drop = nn.Dropout(p=dropout)
            self.cat = ops.Concat(axis=1)

        def construct(self, x):
            h = self.pool(self.relu(self.conv1(x)))
            h = self.pool(self.relu(self.conv2(h)))
            h = self.relu(self.conv3(h))
            z = self.cat((h.mean(axis=2), h.max(axis=2)))
            z = self.drop(self.relu(self.fc1(z)))
            return self.fc2(z).squeeze(-1)

    return GuardLifeCNN()


def shift_batch(W: np.ndarray, rng, max_shift: int) -> np.ndarray:
    """Aumentación: corre cada ventana hasta ±max_shift muestras (repite el borde)."""
    if max_shift <= 0:
        return W
    n, L, _ = W.shape
    s = rng.integers(-max_shift, max_shift + 1, n)
    idx = np.clip(np.arange(L)[None, :] + s[:, None], 0, L - 1)
    return W[np.arange(n)[:, None], idx]


def train(W: np.ndarray, y: np.ndarray, hp: dict, verbose=False):
    """Entrena una red con ventanas crudas W (N, 400, 6). Devuelve (red, media, desvío)."""
    import mindspore as ms
    import mindspore.nn as nn

    ms.set_context(mode=ms.GRAPH_MODE)  # en CPU es unas 2 veces más rápido que PyNative

    ms.set_seed(hp["seed"])
    rng = np.random.default_rng(hp["seed"])
    C = channels(W)
    mean = C.mean((0, 2)).astype(np.float32)
    std = (C.std((0, 2)) + 1e-6).astype(np.float32)
    pos = max(1, int(y.sum()))
    loss_fn = nn.BCEWithLogitsLoss(pos_weight=ms.Tensor(np.array([(len(y) - pos) / pos], np.float32)))
    net = build_net(hp["dropout"])
    opt = nn.Adam(net.trainable_params(), learning_rate=hp["lr"], weight_decay=hp["weight_decay"])

    def forward(x, t):
        return loss_fn(net(x), t)

    grad_fn = ms.value_and_grad(forward, None, opt.parameters)

    def step(x, t):
        loss, grads = grad_fn(x, t)
        opt(grads)
        return loss

    net.set_train(True)
    for ep in range(hp["epochs"]):
        order = rng.permutation(len(W))
        tot = 0.0
        for i in range(0, len(order), hp["batch"]):
            b = order[i:i + hp["batch"]]
            xb = (channels(shift_batch(W[b], rng, hp["shift"])) - mean[:, None]) / std[:, None]
            tot += float(step(ms.Tensor(xb.astype(np.float32)), ms.Tensor(y[b].astype(np.float32)))) * len(b)
        if verbose and (ep + 1) % 10 == 0:
            print(f"  época {ep + 1}: pérdida {tot / len(W):.4f}")
    net.set_train(False)
    return net, mean, std


def predict(net, mean, std, W: np.ndarray) -> np.ndarray:
    import mindspore as ms

    out = []
    for i in range(0, len(W), 256):
        xb = (channels(W[i:i + 256]) - mean[:, None]) / std[:, None]
        out.append(net(ms.Tensor(xb.astype(np.float32))).asnumpy())
    logits = np.concatenate(out) if out else np.zeros(0)
    return 1.0 / (1.0 + np.exp(-logits))


def loso(W, y, g, hp) -> np.ndarray:
    prob = np.full(len(W), np.nan)
    for k, grp in enumerate(sorted(set(g.tolist()))):
        te = g == grp
        tr = ~te
        if len(set(y[tr].tolist())) < 2:
            continue
        t0 = time.time()
        net, mean, std = train(W[tr], y[tr], hp)
        prob[te] = predict(net, mean, std, W[te])
        print(f"  [{k + 1}] {grp}: {te.sum()} ventanas, {time.time() - t0:.0f} s")
    return prob


def export(net, mean, std, out_dir: Path, extra: dict) -> dict:
    import mindspore as ms

    params = {}
    for p in net.trainable_params():
        name = p.name.replace(".weight", ".w").replace(".bias", ".b")
        v = p.asnumpy()
        if name.startswith("conv") and v.ndim == 4:  # MindSpore guarda (out, in, 1, k)
            v = v.reshape(v.shape[0], v.shape[1], v.shape[3])
        params[name] = v.tolist()
    spec = {"format": "guardlife-cnn-v1", "channels": CHANNELS, "threshold": THRESHOLD,
            "norm_mean": mean.tolist(), "norm_std": std.tolist(), "params": params, **extra}
    (out_dir / "cnn.json").write_text(json.dumps(spec), encoding="utf-8")
    ms.export(net, ms.Tensor(np.zeros((1, len(CHANNELS), STEPS), np.float32)), file_name=str(out_dir / "cnn"),
              file_format="MINDIR")
    return spec


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data_url", type=Path, required=True, help="carpeta con los .npz")
    ap.add_argument("--train_url", type=Path, required=True, help="carpeta de salida")
    ap.add_argument("--state-machine", type=Path, default=NUBE.parent / "modelo",
                    help="carpeta con state_machine.py (en ModelArts, subirla junto con el código)")
    ap.add_argument("--epochs", type=int, default=HP["epochs"])
    ap.add_argument("--no-loso", action="store_true", help="solo entrenar y exportar (sin validar)")
    args, _unknown = ap.parse_known_args(argv)  # ModelArts agrega parámetros propios
    hp = {**HP, "epochs": args.epochs}
    sys.path.insert(0, str(args.state_machine))
    import state_machine as SM

    args.train_url.mkdir(parents=True, exist_ok=True)
    parts = [windows_fallalld(args.data_url / "fallalld_neck_full_100hz.npz", SM)]
    if (args.data_url / "propio_100hz.npz").exists():
        parts.append(windows_propio(args.data_url / "propio_100hz.npz", SM))
    W = np.concatenate([p["W"] for p in parts])
    X = np.concatenate([p["X"] for p in parts])
    y = np.concatenate([p["y"] for p in parts])
    g = np.concatenate([p["g"] for p in parts])
    print(f"{len(W)} ventanas ({y.sum()} de caída): " + "; ".join(p["desc"] for p in parts))

    report = {"hyperparameters": hp}
    if not args.no_loso:
        print("Validación dejando una persona afuera (red):")
        p_cnn = loso(W, y, g, hp)
        try:
            from train_model import loso_prob
            p_gbm = loso_prob(X, y, g)
        except ImportError:
            p_gbm = None
            print("(sin scikit-learn: no se compara con los árboles)")
        np.savez_compressed(args.train_url / "loso_probs.npz", prob_cnn=p_cnn,
                            prob_gbm=p_gbm if p_gbm is not None else np.full(len(p_cnn), np.nan),
                            y=y, g=g, t=np.concatenate([p["t"] for p in parts]),
                            collar_trial=parts[0]["collar_trial"], y_trial=parts[0]["y_trial"])
        k0 = 0
        for k, part in enumerate(parts):
            sl = slice(k0, k0 + len(part["W"]))
            k0 += len(part["W"])
            name = "fallalld" if k == 0 else "propio"
            yt, tt, nt, ct = part["y_trial"], part["t"], part["n_trials"], part["collar_trial"]
            res = {"collar": metrics(yt, np.asarray(ct, int))}
            probs = {"cnn": p_cnn[sl]}
            if p_gbm is not None:
                probs["arboles"] = p_gbm[sl]
                probs["promedio"] = np.nanmean(np.stack([p_cnn[sl], p_gbm[sl]]), 0)
            for kname, pr in probs.items():
                res[kname] = metrics(yt, trial_predictions(pr, tt, nt))            # decide solo el modelo
                res[f"collar_o_{kname}"] = metrics(yt, policy_predictions(pr, tt, nt, ct))  # política del sistema
            report[name] = res
            print(f"  {part['desc']}:")
            for kname, m in res.items():
                print(f"    {kname:9s} recall {m['recall']:.1%}  precisión {m['precision']:.1%}  F1 {m['f1']:.3f}  "
                      f"(TP {m['tp']} FN {m['fn']} FP {m['fp']})")

    print("Entrenando con todo y exportando…")
    net, mean, std = train(W, y, hp, verbose=True)
    spec = export(net, mean, std, args.train_url, {
        "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "training_data": "; ".join(p["desc"] for p in parts) + f"; {len(W)} ventanas",
        "framework": "MindSpore " + __import__("mindspore").__version__,
        "validation_loso": report.get("fallalld", {}).get("collar_o_cnn"),
        "hyperparameters": hp,
    })
    (args.train_url / "report_cnn.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    # La versión numpy tiene que dar lo mismo que MindSpore
    ms_prob = predict(net, mean, std, W[:300])
    np_model = CnnModel(args.train_url / "cnn.json")
    np_prob = np.array([np_model.predict_window(w, 150) for w in W[:300]])
    diff = float(np.abs(ms_prob - np_prob).max())
    print(f"Exportado a {args.train_url} (cnn.json {len(json.dumps(spec)) // 1024} KB, cnn.mindir). "
          f"Diferencia máxima MindSpore vs numpy: {diff:.2e}")
    if diff > 1e-4:
        sys.exit("la inferencia en numpy no coincide con MindSpore")


if __name__ == "__main__":
    main()
