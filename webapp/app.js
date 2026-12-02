import * as THREE from "https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js";
import { createRecorder } from "./recorder.js";

const BAUD_RATE = 115200;
const SIM_INTERVAL_MS = 50; // más rápido que los 500 ms reales del firmware, solo para que el demo se vea fluido

const connectBtn = document.getElementById("connectBtn");
const simulateBtn = document.getElementById("simulateBtn");
const simulateFallBtn = document.getElementById("simulateFallBtn");
const simulateSosBtn = document.getElementById("simulateSosBtn");
const resetBtn = document.getElementById("resetBtn");
const resetGizmoBtn = document.getElementById("resetGizmoBtn");
const statusEl = document.getElementById("status");
const els = {
  ax: document.getElementById("ax"), ay: document.getElementById("ay"), az: document.getElementById("az"),
  gx: document.getElementById("gx"), gy: document.getElementById("gy"), gz: document.getElementById("gz"),
  temp: document.getElementById("temp"), seq: document.getElementById("seq"),
  fallState: document.getElementById("fallState"), eventLog: document.getElementById("eventLog"),
};
const fallBanner = document.getElementById("fallBanner");
const fallBannerText = document.getElementById("fallBannerText");
const fallBannerDismiss = document.getElementById("fallBannerDismiss");
const fallResetRemoteBtn = document.getElementById("fallResetRemoteBtn");
const activeStatusEl = document.getElementById("activeStatus");
const masterPanel = document.getElementById("masterPanel");
const linkStatusEl = document.getElementById("linkStatus");
const toggleActiveBtn = document.getElementById("toggleActiveBtn");
const toggleDebugBtn = document.getElementById("toggleDebugBtn");

let mode = "idle"; // "idle" | "serial" | "sim"
let port = null;
let keepReading = false;
let simTimer = null;
let writer = null; // TextEncoderStream writer hacia el puerto, solo en modo "serial"

// --- Modo remoto (master por ESP-NOW) -------------------------------------
// Solo se activa si llega al menos un "type":"link" — eso es lo único que
// distingue estar hablando con el master de estar hablando directo con el
// pendant por cable (ambos mandan el mismo sample/event/status).
let isMaster = false;
let deviceActive = null; // null = todavía no llegó ningún "type":"status"
let debugMode = false;

function resetMasterState() {
  isMaster = false;
  deviceActive = null;
  debugMode = false;
  masterPanel.classList.add("hidden");
  toggleDebugBtn.textContent = "Modo debug (100Hz): Off";
  toggleDebugBtn.classList.remove("active");
  activeStatusEl.textContent = "--";
  activeStatusEl.className = "status status-unknown";
}

// --- Conexión Web Serial ------------------------------------------------

connectBtn.addEventListener("click", async () => {
  if (!("serial" in navigator)) {
    alert("Este navegador no soporta Web Serial API. Usá Chrome, Edge u Opera de escritorio.");
    return;
  }
  if (mode === "sim") stopSimulation();
  try {
    port = await navigator.serial.requestPort();
    await port.open({ baudRate: BAUD_RATE });
    setMode("serial");
    resetMasterState();

    const encoder = new TextEncoderStream();
    encoder.readable.pipeTo(port.writable).catch(() => {});
    writer = encoder.writable.getWriter();

    keepReading = true;
    readLoop();
  } catch (err) {
    console.error(err);
  }
});

async function sendCommand(cmd) {
  if (!writer) return;
  try {
    await writer.write(JSON.stringify(cmd) + "\n");
  } catch (err) {
    console.error("No se pudo mandar el comando:", err);
  }
}

toggleActiveBtn.addEventListener("click", () => {
  // No actualiza el texto acá: se refleja solo cuando llega el "type":"status"
  // real, porque el pendant puede tardar el ciclo de ESP-NOW en confirmarlo.
  sendCommand({ cmd: "set_active", value: !(deviceActive === true) });
});

function setDebugMode(on) {
  debugMode = on;
  sendCommand({ cmd: "set_debug_mode", value: on });
  toggleDebugBtn.textContent = `Modo debug (100Hz): ${on ? "On" : "Off"}`;
  toggleDebugBtn.classList.toggle("active", on);
}

toggleDebugBtn.addEventListener("click", () => setDebugMode(!debugMode));

// --- Grabador de sesiones (dataset) ---------------------------------------
// Ver recorder.js. Prende el modo debug solo si está hablando con el master.
const recorder = createRecorder({
  getMode: () => mode,
  isMaster: () => isMaster,
  isDebugOn: () => debugMode,
  setDebugMode,
  resetAlert: () => sendCommand({ cmd: "reset_alert" }),
});

fallResetRemoteBtn.addEventListener("click", () => sendCommand({ cmd: "reset_alert" }));

simulateBtn.addEventListener("click", () => {
  if (mode === "sim") {
    stopSimulation();
    setMode("idle");
  } else if (mode === "idle") {
    startSimulation();
    setMode("sim");
  }
});

resetBtn.addEventListener("click", () => resetBoard(port));

resetGizmoBtn.addEventListener("click", () => {
  roll = 0;
  pitch = 0;
  yaw = 0;
  lastSampleT = performance.now();
});

simulateFallBtn.addEventListener("click", () => triggerSimulatedFall());
simulateSosBtn.addEventListener("click", () => triggerSimulatedSos());

fallBannerDismiss.addEventListener("click", () => {
  fallBanner.classList.add("hidden");
});

function setMode(next) {
  mode = next;
  connectBtn.disabled = mode === "serial";
  simulateBtn.disabled = mode === "serial";
  simulateBtn.textContent = mode === "sim" ? "Detener simulación" : "Simular datos";
  simulateBtn.classList.toggle("active", mode === "sim");
  simulateFallBtn.disabled = mode !== "sim";
  simulateSosBtn.disabled = mode !== "sim";
  resetBtn.disabled = mode !== "serial";

  if (mode === "serial") {
    statusEl.textContent = "Conectado";
    statusEl.className = "status status-connected";
  } else if (mode === "sim") {
    statusEl.textContent = "Simulando";
    statusEl.className = "status status-simulating";
  } else {
    statusEl.textContent = "Desconectado";
    statusEl.className = "status status-disconnected";
  }
  recorder.onModeChange(mode);
}

async function readLoop() {
  const textDecoder = new TextDecoderStream();
  const closed = port.readable.pipeTo(textDecoder.writable);
  const reader = textDecoder.readable.getReader();

  let buffer = "";
  try {
    while (keepReading) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      let idx;
      while ((idx = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, idx).trim();
        buffer = buffer.slice(idx + 1);
        if (line) handleLine(line);
      }
    }
  } catch (err) {
    console.error("Serial read error:", err);
  } finally {
    reader.releaseLock();
    await closed.catch(() => {});
    writer = null;
    resetMasterState();
    if (mode === "serial") setMode("idle");
  }
}

function handleLine(line) {
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    return; // línea de log humana (banner, ESP_LOGx, etc.) -- se ignora
  }
  if (msg.type === "sample") applySample(msg);
  else if (msg.type === "event") handleEvent(msg);
  else if (msg.type === "status") handleStatus(msg);
  else if (msg.type === "link") handleLink(msg);
  else if (msg.type === "window" || msg.type === "window_incomplete") handleWindow(msg);
}

// Ventana de señal alrededor de un impacto (protocolo ESP-NOW v2, la arma el
// master). Es la entrada del modelo de IA; acá solo se registra que llegó.
function handleWindow(msg) {
  const { data, ...meta } = msg; // los datos en base64 no se muestran ni se graban
  const complete = msg.type === "window";
  const evt = {
    type: "event",
    event: complete ? "window_received" : "window_incomplete",
    state: complete ? `${meta.n} muestras, ${meta.outcome}` : `${meta.received}/${meta.expected} fragmentos`,
    ...meta,
  };
  logEvent(evt);
  recorder.onEvent(evt);
}

function handleStatus(msg) {
  deviceActive = msg.active;
  activeStatusEl.textContent = msg.active ? "Detección activa" : "En pausa";
  activeStatusEl.className = `status ${msg.active ? "status-connected" : "status-paused"}`;
}

function handleLink(msg) {
  if (!isMaster) {
    isMaster = true;
    masterPanel.classList.remove("hidden");
  }
  linkStatusEl.textContent = msg.paired ? "🟢 Pendant conectado" : "🟠 Buscando pendant";
  linkStatusEl.className = `link-dot ${msg.paired ? "link-paired" : "link-searching"}`;
}

function applySample(sample) {
  recorder.onSample(sample);
  els.ax.textContent = sample.ax.toFixed(2);
  els.ay.textContent = sample.ay.toFixed(2);
  els.az.textContent = sample.az.toFixed(2);
  els.gx.textContent = sample.gx.toFixed(1);
  els.gy.textContent = sample.gy.toFixed(1);
  els.gz.textContent = sample.gz.toFixed(1);
  els.temp.textContent = sample.temp.toFixed(1);
  els.seq.textContent = sample.seq;
  setFallState(sample.fall_state);

  const { roll, pitch, yaw } = updateOrientation(sample);
  applyOrientation(roll, pitch, yaw);
}

// --- Estado y eventos de detección de caídas ------------------------------

function setFallState(state) {
  if (!state) return;
  const wasConfirmed = els.fallState.textContent === "fall_confirmed";
  els.fallState.textContent = state;
  els.fallState.className = `fall-badge fall-${state}`;
  // El dispositivo ya no está en fall_confirmed (reset remoto o manual):
  // el banner deja de tener sentido, se oculta solo.
  if (wasConfirmed && state !== "fall_confirmed") {
    fallBanner.classList.add("hidden");
  }
}

// El collar manda cada SOS 3 veces con el mismo ts_ms (ESP-NOW no garantiza
// entrega): las repeticiones se descartan acá.
let lastSosTs = null;

function handleEvent(evt) {
  if (evt.event === "sos") {
    if (evt.ts_ms === lastSosTs) return;
    lastSosTs = evt.ts_ms;
  }
  recorder.onEvent(evt);
  logEvent(evt);
  if (evt.event === "fall_confirmed" || evt.event === "ai_fall") showFallBanner(evt);
  if (evt.event === "sos") showSosBanner();
}

function logEvent(evt) {
  const li = document.createElement("li");
  const time = new Date().toLocaleTimeString();
  li.textContent = `${time} — ${evt.event} (${evt.state})`;
  li.className = evt.event === "fall_confirmed" || evt.event === "ai_fall" || evt.event === "sos" ? "event-fall_confirmed"
    : evt.event.startsWith("false_alarm") || evt.event === "window_incomplete" ? "event-warn" : "";
  els.eventLog.appendChild(li);
  while (els.eventLog.children.length > 20) {
    els.eventLog.removeChild(els.eventLog.firstChild);
  }
  els.eventLog.scrollTop = els.eventLog.scrollHeight;
}

function showFallBanner(evt) {
  const ai = evt.event === "ai_fall"; // la IA del collar la vio aunque las reglas la descartaron
  const impact = evt.impact_svm_g ?? evt.peak_impact_svm_g;
  fallBannerText.textContent =
    (ai ? "¡Caída detectada por la IA del collar! " : "¡Caída confirmada! ") +
    `impacto: ${impact?.toFixed(2)}g · ` +
    `giro pico: ${evt.peak_gyro_dps?.toFixed(0)}°/s · ` +
    `cambio de inclinación: ${evt.tilt_change_deg?.toFixed(0)}°`;
  fallResetRemoteBtn.classList.toggle("hidden", !isMaster);
  fallBanner.classList.remove("hidden");
}

function showSosBanner() {
  fallBannerText.textContent = "🆘 SOS: pidió ayuda con el botón del collar";
  fallResetRemoteBtn.classList.toggle("hidden", !isMaster);
  fallBanner.classList.remove("hidden");
}

async function resetBoard(activePort) {
  if (!activePort) return;
  try {
    // Misma secuencia de pulsos DTR/RTS que usa esptool para el auto-reset.
    await activePort.setSignals({ dataTerminalReady: false, requestToSend: true });
    await sleep(100);
    await activePort.setSignals({ dataTerminalReady: true, requestToSend: false });
    await sleep(100);
    await activePort.setSignals({ dataTerminalReady: false, requestToSend: false });
  } catch (err) {
    console.error("No se pudo resetear la placa:", err);
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// --- Modo simulación (sin hardware) ---------------------------------------

let simSeq = 0;
let simStartT = 0;
let simFallState = "idle";

function startSimulation() {
  simSeq = 0;
  simStartT = performance.now();
  simFallState = "idle";
  fallBanner.classList.add("hidden");
  simTimer = setInterval(() => {
    const t = (performance.now() - simStartT) / 1000;
    simSeq += 1;
    applySample({
      type: "sample",
      seq: simSeq,
      ax: 0.15 * Math.sin(t * 0.7),
      ay: 0.15 * Math.sin(t * 0.5 + 1),
      az: 1.0 + 0.05 * Math.sin(t * 0.9),
      gx: 20 * Math.sin(t * 0.7),
      gy: 15 * Math.sin(t * 0.5 + 1),
      gz: 5 * Math.sin(t * 0.3),
      temp: 25 + Math.sin(t * 0.1),
      fall_state: simFallState,
    });
  }, SIM_INTERVAL_MS);
}

function stopSimulation() {
  if (simTimer) {
    clearInterval(simTimer);
    simTimer = null;
  }
}

// Dispara una secuencia falsa de free_fall -> impacto -> caída confirmada,
// igual a la que manda main/fall_detector.c, para poder ver el banner y el
// log de eventos sin tener que tirar la placa al piso.
function triggerSimulatedFall() {
  if (mode !== "sim") return;
  const ts0 = performance.now();

  simFallState = "free_fall";
  handleEvent({ type: "event", event: "free_fall_suspected", state: "free_fall", ts_ms: Math.round(ts0), svm_g: 0.42 });

  setTimeout(() => {
    simFallState = "impact_confirm";
    handleEvent({ type: "event", event: "impact_detected", state: "impact_confirm", ts_ms: Math.round(performance.now() - ts0), svm_g: 2.35, peak_gyro_dps: 180.2 });
  }, 400);

  setTimeout(() => {
    simFallState = "fall_confirmed";
    handleEvent({ type: "event", event: "fall_confirmed", state: "fall_confirmed", ts_ms: Math.round(performance.now() - ts0), impact_svm_g: 3.1, tilt_change_deg: 58.4, peak_gyro_dps: 260.7 });
  }, 1200);
}

// SOS simulado: igual que el collar, 3 envíos con el mismo ts_ms (el banner
// y el log tienen que mostrar uno solo).
function triggerSimulatedSos() {
  if (mode !== "sim") return;
  const ts = Math.round(performance.now());
  for (let i = 0; i < 3; i++) {
    setTimeout(() => handleEvent({ type: "event", event: "sos", state: simFallState, ts_ms: ts }), i * 1000);
  }
}

// --- Filtro complementario (orientación) ---------------------------------

let roll = 0, pitch = 0, yaw = 0;
let lastSampleT = performance.now();

function updateOrientation(sample) {
  const now = performance.now();
  const dt = Math.max(0, (now - lastSampleT) / 1000);
  lastSampleT = now;

  const accelRoll = Math.atan2(sample.ay, sample.az) * 180 / Math.PI;
  const accelPitch = Math.atan2(-sample.ax, Math.hypot(sample.ay, sample.az)) * 180 / Math.PI;

  const alpha = 0.98;
  roll = alpha * (roll + sample.gx * dt) + (1 - alpha) * accelRoll;
  pitch = alpha * (pitch + sample.gy * dt) + (1 - alpha) * accelPitch;
  yaw = yaw + sample.gz * dt; // sin corrección posible: deriva con el tiempo

  return { roll, pitch, yaw };
}

// --- Escena 3D (Three.js) -------------------------------------------------

const viewport = document.getElementById("viewport");
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(50, viewport.clientWidth / viewport.clientHeight, 0.1, 100);
camera.position.set(2.5, 2, 3.5);
camera.lookAt(0, 0, 0);

const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setSize(viewport.clientWidth, viewport.clientHeight);
viewport.appendChild(renderer.domElement);

scene.add(new THREE.AmbientLight(0xffffff, 0.6));
const dirLight = new THREE.DirectionalLight(0xffffff, 0.8);
dirLight.position.set(3, 4, 2);
scene.add(dirLight);
scene.add(new THREE.AxesHelper(1.5));

const cube = new THREE.Mesh(
  new THREE.BoxGeometry(1.6, 0.3, 1.0),
  new THREE.MeshStandardMaterial({ color: 0x5eead4 })
);
scene.add(cube);

function applyOrientation(rollDeg, pitchDeg, yawDeg) {
  cube.rotation.x = THREE.MathUtils.degToRad(pitchDeg);
  cube.rotation.z = -THREE.MathUtils.degToRad(rollDeg);
  cube.rotation.y = THREE.MathUtils.degToRad(yawDeg); // referencia, deriva con el tiempo
}

function animate() {
  requestAnimationFrame(animate);
  renderer.render(scene, camera);
}
animate();

window.addEventListener("resize", () => {
  camera.aspect = viewport.clientWidth / viewport.clientHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(viewport.clientWidth, viewport.clientHeight);
});
