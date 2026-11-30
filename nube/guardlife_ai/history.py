"""
Historial de GuardLife: todo lo que pasó, para que el agente lo pueda consultar.

Cada mensaje del Master (eventos del collar, SOS, estado, enlace) y cada
decisión del modelo sobre una ventana se guarda como un registro:

    {"id": "r-1764180000123-0001", "t": 1764180000.123, "device": "guardlife-master-001",
     "type": "event" | "status" | "link" | "decision", ...campos del mensaje}

Los registros "decision" no llevan la señal cruda (400 muestras por ventana):
solo lo que hace falta para explicar una alerta (probabilidad, acción, motivo).
Los incidentes (quién atendió, cuándo) viven en el escalador, no acá.

Dónde se guarda:
  MemoryHistory  pruebas
  JsonlHistory   puente en la PC (un archivo, una línea por registro)
  ObsHistory     FunctionGraph (un objeto por registro, agrupados por día). SIN PROBAR contra OBS real.
"""

from __future__ import annotations

import itertools
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Tipos de mensaje del Master que se guardan (las muestras no: son 10-100 por segundo)
RECORDED_TYPES = {"event", "status", "link", "window_incomplete"}

_counter = itertools.count(1)


def make_record(msg: dict, device: str, t: float | None = None, rtype: str | None = None) -> dict:
    t = time.time() if t is None else t
    rec = {k: v for k, v in msg.items() if k not in ("signal", "data")}
    rec.update({"id": f"r-{int(t * 1000)}-{next(_counter) % 10000:04d}", "t": round(t, 3), "device": device,
                "type": rtype or msg.get("type", "unknown")})
    return rec


def decision_record(result: dict, window_msg: dict, device: str, t: float | None = None) -> dict:
    """Registro de una decisión del modelo (salida de analyze_window_message)."""
    d = result["decision"]
    return make_record({"window_id": result.get("window_id"), "impact_ts_ms": window_msg.get("impact_ts_ms"),
                        "action": d["action"], "probability": d["probability"],
                        "collar_outcome": d["collar_outcome"], "reason": d["reason"],
                        "model_source": result.get("model_source", "modelo local")},
                       device, t, "decision")


class _Base:
    def add(self, rec: dict) -> dict:
        raise NotImplementedError

    def all(self) -> list[dict]:
        raise NotImplementedError

    def record(self, msg: dict, device: str, t: float | None = None) -> dict | None:
        """Guarda un mensaje del Master si es de un tipo que interesa."""
        if msg.get("type") not in RECORDED_TYPES:
            return None
        return self.add(make_record(msg, device, t))

    def query(self, since: float | None = None, until: float | None = None, device: str | None = None,
              types=None, events=None) -> list[dict]:
        out = []
        for r in self.all():
            if since is not None and r["t"] < since:
                continue
            if until is not None and r["t"] > until:
                continue
            if device and r.get("device") != device:
                continue
            if types and r["type"] not in types:
                continue
            if events and r.get("event") not in events:
                continue
            out.append(r)
        return sorted(out, key=lambda r: r["t"])

    def get(self, rec_id: str) -> dict | None:
        for r in self.all():
            if r["id"] == rec_id:
                return r
        return None


class MemoryHistory(_Base):
    def __init__(self):
        self._recs: list[dict] = []
        self._lock = threading.Lock()

    def add(self, rec: dict) -> dict:
        with self._lock:
            self._recs.append(dict(rec))
        return rec

    def all(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._recs]


class JsonlHistory(_Base):
    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def add(self, rec: dict) -> dict:
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        with self._lock:
            # si la última línea quedó cortada (corte de luz), no pegarle este registro atrás
            try:
                with open(self.path, "rb") as f:
                    f.seek(-1, 2)
                    if f.read(1) != b"\n":
                        line = "\n" + line
            except (FileNotFoundError, OSError):
                pass
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line)
        return rec

    def all(self) -> list[dict]:
        try:
            with self._lock, open(self.path, encoding="utf-8") as f:
                lines = f.readlines()
        except FileNotFoundError:
            return []
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # línea cortada (corte de luz): se saltea
        return out


class ObsHistory(_Base):
    """Un objeto por registro en {prefix}/AAAA-MM-DD/{id}.json; las consultas leen solo los días pedidos.

    Necesita esdk-obs-python. SIN PROBAR contra OBS real."""

    def __init__(self, bucket: str, prefix: str, server: str, ak: str, sk: str, token: str | None = None,
                 max_days: int = 31):
        from obs import ObsClient  # esdk-obs-python

        self.bucket, self.prefix, self.max_days = bucket, prefix.rstrip("/"), max_days
        self.client = ObsClient(access_key_id=ak, secret_access_key=sk, security_token=token, server=server)

    @staticmethod
    def _day(t: float) -> str:
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")

    def add(self, rec: dict) -> dict:
        key = f"{self.prefix}/{self._day(rec['t'])}/{rec['id']}.json"
        resp = self.client.putContent(self.bucket, key, json.dumps(rec, ensure_ascii=False))
        if resp.status >= 300:
            raise RuntimeError(f"OBS putContent {resp.status}: {resp.errorMessage}")
        return rec

    def _read_day(self, day: str) -> list[dict]:
        out, marker = [], None
        while True:
            resp = self.client.listObjects(self.bucket, prefix=f"{self.prefix}/{day}/", marker=marker, max_keys=1000)
            if resp.status >= 300:
                return out
            for c in resp.body.contents:
                obj = self.client.getObject(self.bucket, c.key, loadStreamInMemory=True)
                if obj.status < 300:
                    out.append(json.loads(obj.body.buffer.decode("utf-8")))
            if not resp.body.is_truncated:
                return out
            marker = resp.body.next_marker

    def query(self, since=None, until=None, device=None, types=None, events=None):
        until_t = until or time.time()
        since_t = since if since is not None else until_t - 7 * 86400
        start = datetime.fromtimestamp(since_t, timezone.utc).date()
        end = datetime.fromtimestamp(until_t, timezone.utc).date()
        recs, day, n = [], start, 0
        while day <= end and n < self.max_days:
            recs += self._read_day(day.isoformat())
            day += timedelta(days=1)
            n += 1
        mem = MemoryHistory()
        for r in recs:
            mem.add(r)
        return mem.query(since, until, device, types, events)

    def all(self):
        return self.query()

    def get(self, rec_id: str):
        try:  # el id lleva el timestamp en ms: se sabe qué día buscar
            t = int(rec_id.split("-")[1]) / 1000
        except (IndexError, ValueError):
            return None
        for r in self._read_day(self._day(t)):
            if r["id"] == rec_id:
                return r
        return None
