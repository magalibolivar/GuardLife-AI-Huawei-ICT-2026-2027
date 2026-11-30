"""
Evaluador del modelo de GuardLife AI sin scikit-learn (solo numpy).

El modelo se entrena con HistGradientBoostingClassifier y se exporta a JSON
(model.json) con entrenamiento/train_model.py. Este evaluador recorre esos
mismos árboles, así la inferencia no depende de la versión de scikit-learn que
haya en FunctionGraph o en ModelArts. El entrenamiento verifica que dé lo mismo
que scikit-learn.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from .features import FEATURES, window_features

DEFAULT_MODEL = Path(__file__).with_name("model.json")


class FallModel:
    def __init__(self, path: str | Path = DEFAULT_MODEL):
        spec = json.loads(Path(path).read_text(encoding="utf-8"))
        if spec["features"] != FEATURES:
            raise ValueError("model.json se entrenó con otras variables: reentrenar")
        self.spec = spec
        self.threshold = float(spec["threshold"])
        self.baseline = float(spec["baseline"])
        self.trees = [
            {k: np.asarray(v) for k, v in tree.items()} for tree in spec["trees"]
        ]

    def _tree_value(self, tree: dict, x: np.ndarray) -> float:
        node = 0
        while not tree["is_leaf"][node]:
            v = x[tree["feature_idx"][node]]
            if math.isnan(v):
                go_left = bool(tree["missing_go_to_left"][node])
            else:
                go_left = v <= tree["num_threshold"][node]
            node = int(tree["left"][node] if go_left else tree["right"][node])
        return float(tree["value"][node])

    def predict_proba_features(self, x: np.ndarray) -> float:
        raw = self.baseline + sum(self._tree_value(t, x) for t in self.trees)
        return 1.0 / (1.0 + math.exp(-raw))

    def predict_window(self, signal: np.ndarray, pre: int) -> float:
        """Probabilidad de que la ventana sea una caída real."""
        return self.predict_proba_features(window_features(signal, pre))
