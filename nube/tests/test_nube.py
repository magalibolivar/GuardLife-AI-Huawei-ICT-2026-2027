"""
Prueba de punta a punta de la parte de nube de GuardLife AI, sin cuenta de Huawei Cloud.

  1. Genera líneas del Master con el código C real (tests_host/window_pipeline.c)
     sobre ensayos de FallAllD.
  2. Puente en modo local (--replay --local): una decisión por ventana.
  3. Función de FunctionGraph con un evento como el que reenvía IoTDA.
  4. Servicio de ModelArts (customize_service.py) en un servidor HTTP local, llamado
     desde FunctionGraph; y qué pasa si ModelArts no responde.
  5. Puente con --iotda contra un broker MQTT local (amqtt): tópico y formato.
  6. Respaldo: sin conexión a IoTDA y caída confirmada por el collar -> alerta sin verificar.

Uso (desde la raíz del repo): python nube/tests/test_nube.py
     o: python nube/tests/test_nube.py <npz de FallAllD> <raíz del repo>
"""
import asyncio
import importlib
import json
import subprocess
import sys
import tempfile
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np

NUBE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NUBE))
sys.path.insert(0, str(NUBE / "puente"))
sys.path.insert(0, str(NUBE / "functiongraph"))

results = {}


def check(name, ok, detail=""):
    results[name] = ok
    print(f"[{'OK' if ok else 'FALLA'}] {name} {detail}")


def master_lines(npz, repo, n_falls=40, n_adl=40):
    """Corre la cadena C collar->Master sobre ensayos de FallAllD y junta sus líneas."""
    tests_host = repo / "tests_host"
    binary = Path(tempfile.gettempdir()) / "window_pipeline_nube"
    subprocess.run(["gcc", "-std=c11", "-O2", f"-I{tests_host/'stubs'}", f"-I{repo/'pulsera/main'}",
                    f"-I{repo/'master/main'}", str(tests_host / "window_pipeline.c"),
                    str(repo / "pulsera/main/fall_detector.c"), str(repo / "pulsera/main/window_capture.c"),
                    str(repo / "master/main/window_reassembly.c"), "-lm", "-o", str(binary)], check=True)
    d = np.load(npz)
    sig, act = d["sig"].copy(), d["activity"]
    sig[:, :, 3:] = np.clip(sig[:, :, 3:], -500, 500)
    falls = np.where((act >= 101) & (act <= 135))[0][::17][:n_falls]
    adl = np.where(act < 101)[0][::37][:n_adl]
    lines, truth = [], {}
    for t in list(falls) + list(adl):
        with tempfile.NamedTemporaryFile(suffix=".f32", delete=False) as f:
            f.write(sig[t].astype("<f4").tobytes())
        out = subprocess.run([str(binary), f.name], capture_output=True, text=True, check=True).stdout
        Path(f.name).unlink()
        for line in out.splitlines():
            if line.startswith('{"type":"window"'):
                lines.append(line)
                truth[len(lines) - 1] = (int(t), bool(101 <= act[t] <= 135))
    return lines, truth


def test_local_bridge(lines, truth):
    import serial_bridge
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write("I (123) master: log del firmware que se ignora\n")
        f.write("\n".join(lines) + "\n")
    with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as lf:
        log_path = lf.name
    serial_bridge.main(["--replay", f.name, "--local", "--log", log_path])
    decisions = [json.loads(x) for x in open(log_path, encoding="utf-8")]
    check("puente local: una decisión por ventana", len(decisions) == len(lines), f"({len(decisions)}/{len(lines)})")
    # A nivel ensayo: ¿se detectó cada caída? ¿hubo falsas alarmas?
    alert_trials = {truth[i][0] for i, d in enumerate(decisions) if d["action"].startswith("alert")}
    fall_trials = {t for t, is_fall in truth.values() if is_fall}
    adl_trials = {t for t, is_fall in truth.values() if not is_fall}
    det = len(alert_trials & fall_trials) / max(1, len(fall_trials))
    fa = len(alert_trials & adl_trials)
    check("puente local: decide caídas", det > 0.8, f"(caídas con ventana detectadas {det:.0%}, falsas alarmas {fa})")
    return decisions


def iotda_event(line, device="guardlife-collar-001"):
    import serial_bridge
    body = json.loads(serial_bridge.iotda_payload(json.loads(line)))
    return {"resource": "device.message", "event": "report", "event_time": "20261126T170000Z",
            "notify_data": {"header": {"device_id": device, "product_id": "guardlife"}, "body": body}}


class FakeContext:
    def __init__(self, env):
        self.env = env

    def getUserData(self, key):
        return self.env.get(key)


def test_functiongraph(lines):
    import index
    ctx = FakeContext({"GUARDLIFE_HISTORY_FILE": str(Path(tempfile.mkdtemp()) / "h.jsonl")})
    r = json.loads(index.handler(iotda_event(lines[0]), ctx)["body"])
    check("FunctionGraph: procesa una ventana", r["decision"]["action"] in ("alert", "alert_collar", "alert_ai", "no_alert")
          and r["model_source"] == "modelo local", f"({r['decision']['action']}, {r['latency_ms']} ms)")
    if r["notify"]:
        check("FunctionGraph: sin contactos configurados no rompe", r["incident"] is None and "reason_no_alert" in r)
    ev = iotda_event('{"type":"status","active":true}')
    r2 = json.loads(index.handler(ev, ctx)["body"])
    check("FunctionGraph: otros mensajes se registran", r2.get("stored") is True)


def start_fake_modelarts():
    # Imita el entorno de ModelArts: el módulo model_service con la clase base.
    base = types.ModuleType("model_service.python_model_service")

    class XgSklServingBaseService:
        def __init__(self, model_name="", model_path=""):
            self.model_name, self.model_path = model_name, model_path

    base.XgSklServingBaseService = XgSklServingBaseService
    sys.modules["model_service"] = types.ModuleType("model_service")
    sys.modules["model_service.python_model_service"] = base
    sys.path.insert(0, str(NUBE / "modelarts"))
    cs = importlib.import_module("customize_service")
    svc = cs.UserService("guardlife", str(NUBE / "guardlife_ai" / "model.json"))

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            out = svc._postprocess(svc._inference(svc._preprocess(body)))
            data = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, svc


def test_modelarts(lines):
    import index
    from guardlife_ai import analyze_window_message
    srv, svc = start_fake_modelarts()
    url = f"http://127.0.0.1:{srv.server_port}/"
    r = json.loads(index.handler(iotda_event(lines[1]), FakeContext({"MODELARTS_URL": url}))["body"])
    local = analyze_window_message(lines[1])
    check("ModelArts: FunctionGraph usa el servicio", r["model_source"] == "ModelArts"
          and abs(r["decision"]["probability"] - local["decision"]["probability"]) < 1e-12)
    batch = svc._postprocess(svc._inference(svc._preprocess(json.dumps({"windows": [json.loads(x) for x in lines[:3]]}))))
    check("ModelArts: acepta varias ventanas", len(batch["results"]) == 3)
    r = json.loads(index.handler(iotda_event(lines[1]), FakeContext({"MODELARTS_URL": "http://127.0.0.1:9/",
                                                                      "MODELARTS_TIMEOUT_S": "1"}))["body"])
    check("ModelArts caído: sigue con el modelo local", r["model_source"].endswith("modelo local")
          and r["decision"]["probability"] is not None)
    srv.shutdown()


def test_mqtt(lines):
    from amqtt.broker import Broker
    import serial_bridge
    import paho.mqtt.client as mqtt

    port = 18830
    config = {"listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{port}"}},
              "plugins": {"amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}}}
    holder = {}

    def run():
        async def serve():
            broker = Broker(config)          # se crea dentro de su propio bucle
            await broker.start()
            holder["loop"], holder["stop"] = asyncio.get_running_loop(), asyncio.Event()
            await holder["stop"].wait()
            await broker.shutdown()
        asyncio.run(serve())

    threading.Thread(target=run, daemon=True).start()
    time.sleep(1.5)

    got = []
    sub = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="test-sub")
    sub.on_message = lambda c, u, m: got.append((m.topic, m.payload.decode()))
    sub.connect("127.0.0.1", port)
    sub.subscribe("test/oc/devices/+/sys/messages/up", qos=1)
    sub.loop_start()
    time.sleep(0.5)

    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write("\n".join(lines[:3] + ['{"type":"event","event":"impact_detected","state":"impact_confirm"}']) + "\n")
    serial_bridge.main(["--replay", f.name, "--iotda", "--host", "127.0.0.1", "--mqtt-port", str(port),
                        "--device-id", "guardlife-collar-001", "--secret", "secreto-de-prueba",
                        "--topic", "test/oc/devices/guardlife-collar-001/sys/messages/up"])
    time.sleep(1.5)
    sub.loop_stop()
    topics = {t for t, _ in got}
    payload = json.loads(got[0][1]) if got else {}
    check("MQTT: publica cada mensaje", len(got) == 4, f"({len(got)}/4)")
    check("MQTT: llega al tópico pedido", topics == {"test/oc/devices/guardlife-collar-001/sys/messages/up"}, str(topics))
    check("MQTT: tópico de IoTDA", serial_bridge.iotda_topic("guardlife-collar-001")
          == "$oc/devices/guardlife-collar-001/sys/messages/up")
    check("MQTT: formato de sistema (name + content)", payload.get("name") == "window"
          and payload.get("content", {}).get("type") == "window")
    creds = serial_bridge.iotda_credentials("dev123", "abc")
    check("MQTT: ClientId de IoTDA", creds["client_id"].startswith("dev123_0_0_") and len(creds["client_id"]) == 21
          and len(creds["password"]) == 64)
    if "loop" in holder:
        holder["loop"].call_soon_threadsafe(holder["stop"].set)


def test_fallback(lines):
    import serial_bridge
    # Ventana confirmada por el collar, sin conexión a IoTDA
    msg = json.loads(lines[0])
    msg["outcome"] = "fall_confirmed"

    class Offline:
        def publish(self, m):
            return False

    args = types.SimpleNamespace(local=False, device_id="collar")
    out = serial_bridge.handle(msg, args, Offline(), lambda x: None)
    check("Respaldo: sin nube, decide el puente con el modelo local; lo que confirmó el collar avisa",
          out and out["action"] in ("alert", "alert_collar"), out and out["action"])
    msg["outcome"] = "false_alarm_not_still"
    out = serial_bridge.handle(msg, args, Offline(), lambda x: None)
    check("Respaldo: sin nube y descartada por el collar -> decide la IA local",
          out and out["action"] in ("alert_ai", "no_alert"), out and out["action"])
    ev = {"type": "event", "event": "fall_confirmed", "state": "fall_confirmed", "ts_ms": 5000}
    out = serial_bridge.handle(ev, args, Offline(), lambda x: None)
    check("Respaldo: el evento del collar avisa al instante", out and out["action"] == "alert_collar_live")


def main():
    repo = Path(sys.argv[2]) if len(sys.argv) > 2 else NUBE.parent
    npz = Path(sys.argv[1]) if len(sys.argv) > 1 else repo / "dataset/convertido/fallalld_neck_full_100hz.npz"
    lines, truth = master_lines(npz, repo)
    print(f"{len(lines)} ventanas generadas por el código C del collar y el Master\n")
    test_local_bridge(lines, truth)
    test_functiongraph(lines)
    test_modelarts(lines)
    test_mqtt(lines)
    test_fallback(lines)
    ok = all(results.values())
    print(f"\nRESULTADO: {'OK' if ok else 'HAY FALLAS'} ({sum(results.values())}/{len(results)})")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
