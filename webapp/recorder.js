/*
 * Grabador de sesiones etiquetadas (dataset de GuardLife AI).
 *
 * Mientras hay una toma activa, guarda cada muestra y cada evento que llega a
 * la webapp y al detener la exporta como CSV (un archivo por toma).
 *
 * Para que la toma sirva para entrenar hace falta ~100 Hz: eso solo llega
 * conectando la webapp al MASTER con el modo debug prendido (el grabador lo
 * prende solo y lo apaga al terminar). Por cable directo el pendant decima a
 * ~10 Hz y el grabador avisa que la tasa es baja.
 *
 * Columnas del CSV:
 *   take_id, participant, label, source, t_host_ms, seq,
 *   ax, ay, az, gx, gy, gz, temp, fall_state, event, event_data
 * - Filas de muestra: event y event_data vacíos.
 * - Filas de evento: seq y ejes vacíos; event = nombre del evento y
 *   event_data = el resto de los campos del evento en JSON.
 * - t_host_ms es el momento en que la webapp recibió la línea (tiene el
 *   jitter del puerto serie); el orden real de las muestras lo da seq.
 */

export const LABEL_GROUPS = [
  {
    group: "Caídas (sobre colchón)",
    target: 20,
    items: [
      ["caida_adelante", "Caída hacia adelante"],
      ["caida_atras", "Caída hacia atrás"],
      ["caida_lateral", "Caída lateral"],
    ],
  },
  {
    group: "Actividades cotidianas",
    target: 20,
    items: [
      ["caminar", "Caminar"],
      ["correr", "Correr"],
      ["sentarse_brusco", "Sentarse brusco"],
      ["acostarse", "Acostarse"],
      ["agacharse", "Agacharse"],
      ["saltar", "Saltar"],
      ["escaleras", "Subir o bajar escaleras"],
    ],
  },
  {
    group: "Trampas",
    target: 10,
    items: [
      ["collar_soltado", "Soltar el collar"],
      ["collar_levantado", "Levantar y dejar caer el collar"],
      ["golpe_mesa", "Golpear el collar contra una mesa"],
      ["quitarse_collar", "Sacarse el collar"],
    ],
  },
];

const MIN_RATE_HZ = 50;
const COUNTDOWN_S = 3;
const COUNTS_KEY = "guardlife.recorder.counts.v1";
const PARTICIPANT_KEY = "guardlife.recorder.participant";
const PARTICIPANT_RE = /^[A-Za-z0-9_-]{1,16}$/;

const CSV_COLUMNS = [
  "take_id", "participant", "label", "source", "t_host_ms", "seq",
  "ax", "ay", "az", "gx", "gy", "gz", "temp", "fall_state", "event", "event_data",
];
const INDEX_COLUMNS = [
  "take_id", "file", "participant", "label", "source", "start_iso",
  "duration_s", "samples", "events", "rate_hz", "lost_samples", "notes",
];

/**
 * @param {object} deps
 * @param {() => "idle"|"serial"|"sim"} deps.getMode
 * @param {() => boolean} deps.isMaster   true si la webapp habla con el master
 * @param {() => boolean} deps.isDebugOn
 * @param {(on: boolean) => void} deps.setDebugMode
 * @param {() => void} [deps.resetAlert]  manda reset_alert al collar (vía Master)
 */
export function createRecorder({ getMode, isMaster, isDebugOn, setDebugMode, resetAlert }) {
  const $ = (id) => document.getElementById(id);
  const ui = {
    participant: $("recParticipant"),
    label: $("recLabel"),
    notes: $("recNotes"),
    countdown: $("recCountdown"),
    autoDownload: $("recAutoDownload"),
    startBtn: $("recStartBtn"),
    cancelBtn: $("recCancelBtn"),
    state: $("recState"),
    duration: $("recDuration"),
    samples: $("recSamples"),
    rate: $("recRate"),
    lost: $("recLost"),
    warn: $("recWarn"),
    progress: $("recProgress"),
    takes: $("recTakes"),
    indexBtn: $("recDownloadIndexBtn"),
    allBtn: $("recDownloadAllBtn"),
    resetCountsBtn: $("recResetCountsBtn"),
  };

  let state = "idle"; // "idle" | "countdown" | "recording"
  let take = null;
  let countdownTimer = null;
  let statsTimer = null;
  let debugEnabledByUs = false;
  const takes = []; // tomas de esta sesión del navegador (en memoria)
  let counts = loadCounts();

  // --- Armado de la UI ----------------------------------------------------

  for (const g of LABEL_GROUPS) {
    const og = document.createElement("optgroup");
    og.label = g.group;
    for (const [value, text] of g.items) {
      const opt = document.createElement("option");
      opt.value = value;
      opt.textContent = text;
      og.appendChild(opt);
    }
    ui.label.appendChild(og);
  }

  try {
    ui.participant.value = localStorage.getItem(PARTICIPANT_KEY) || "";
  } catch { /* storage no disponible: se sigue sin recordar */ }

  ui.participant.addEventListener("input", () => {
    try { localStorage.setItem(PARTICIPANT_KEY, ui.participant.value.trim()); } catch { /* idem */ }
    renderProgress();
  });
  ui.startBtn.addEventListener("click", () => {
    if (state === "idle") start();
    else if (state === "recording") stop();
  });
  ui.cancelBtn.addEventListener("click", cancel);
  ui.indexBtn.addEventListener("click", downloadIndex);
  ui.allBtn.addEventListener("click", downloadAll);
  ui.resetCountsBtn.addEventListener("click", () => {
    const p = ui.participant.value.trim();
    if (!PARTICIPANT_RE.test(p)) return;
    if (!confirm(`¿Poner en cero los contadores de ${p}? Los CSV ya descargados no se tocan.`)) return;
    delete counts[p];
    saveCounts();
    renderProgress();
  });

  renderProgress();
  renderTakes();

  // --- Ciclo de una toma ----------------------------------------------------

  function start() {
    const participant = ui.participant.value.trim();
    if (!PARTICIPANT_RE.test(participant)) {
      showWarn("Poné un código de participante (letras, números, - o _), por ejemplo P01.");
      ui.participant.focus();
      return;
    }
    if (getMode() === "idle") {
      showWarn("Conectá el Master (o tocá Simular datos) antes de grabar.");
      return;
    }
    hideWarn();
    if (isMaster() && !isDebugOn()) {
      setDebugMode(true);
      debugEnabledByUs = true;
    }
    // Después de una caída confirmada el collar queda trabado en fall_confirmed hasta un
    // reset: sin esto, la toma siguiente no mediría lo que hace el firmware. El reset vuelve
    // la máquina a "idle" al instante (no repite el warmup).
    if (isMaster() && resetAlert) resetAlert();
    setInputsDisabled(true);
    ui.cancelBtn.classList.remove("hidden");

    if (!ui.countdown.checked) {
      beginTake(participant);
      return;
    }
    state = "countdown";
    ui.startBtn.disabled = true;
    let left = COUNTDOWN_S;
    setState(`Arranca en ${left}…`, "status-simulating");
    countdownTimer = setInterval(() => {
      left -= 1;
      if (left > 0) {
        setState(`Arranca en ${left}…`, "status-simulating");
        return;
      }
      clearInterval(countdownTimer);
      countdownTimer = null;
      ui.startBtn.disabled = false;
      beginTake(participant);
    }, 1000);
  }

  function beginTake(participant) {
    const label = ui.label.value;
    const n = getCount(participant, label) + 1;
    take = {
      take_id: `${participant}-${label}-${String(n).padStart(3, "0")}`,
      participant,
      label,
      notes: ui.notes.value.trim(),
      source: getMode(),
      startIso: new Date().toISOString(),
      t0: performance.now(),
      rows: [],
      samples: 0,
      events: 0,
      lost: 0,
      lastSeq: null,
      firstSampleT: null,
      lastSampleT: null,
    };
    state = "recording";
    setState(`Grabando ${take.take_id}`, "status-disconnected");
    ui.startBtn.textContent = "■ Detener y guardar";
    ui.startBtn.classList.add("recording");
    statsTimer = setInterval(renderStats, 250);
    renderStats();
  }

  function stop(note = "") {
    if (state !== "recording") return;
    clearInterval(statsTimer);
    statsTimer = null;
    renderStats();

    const t = take;
    take = null;
    const hz = rateHz(t);
    finish();

    if (t.samples === 0) {
      setState("Toma vacía, no se guardó", "status-paused");
      showWarn("No llegó ninguna muestra durante la toma. ¿El collar está activo y emparejado?");
      return;
    }

    const stamp = t.startIso.replace(/[-:]/g, "").replace(/\..*$/, "").replace("T", "-");
    const record = {
      take_id: t.take_id,
      file: `${t.take_id}_${stamp}.csv`,
      participant: t.participant,
      label: t.label,
      source: t.source,
      start_iso: t.startIso,
      duration_s: ((performance.now() - t.t0) / 1000).toFixed(1),
      samples: t.samples,
      events: t.events,
      rate_hz: hz === null ? "" : hz.toFixed(1),
      lost_samples: t.lost,
      notes: [t.notes, note].filter(Boolean).join(" | "),
      rows: t.rows,
    };
    takes.push(record);
    bumpCount(t.participant, t.label, 1);
    if (ui.autoDownload.checked) downloadText(record.file, toCsv([CSV_COLUMNS, ...record.rows]));

    setState(`Guardada ${record.take_id}`, "status-connected");
    const low = lowRateMessage(hz, t.source);
    if (low) showWarn(low);
    else hideWarn();
    renderTakes();
    renderProgress();
  }

  function cancel() {
    if (state === "idle") return;
    if (countdownTimer) {
      clearInterval(countdownTimer);
      countdownTimer = null;
    }
    if (statsTimer) {
      clearInterval(statsTimer);
      statsTimer = null;
    }
    take = null;
    finish();
    setState("Toma cancelada", "status-paused");
  }

  function finish() {
    state = "idle";
    ui.startBtn.disabled = false;
    ui.startBtn.textContent = "● Grabar";
    ui.startBtn.classList.remove("recording");
    ui.cancelBtn.classList.add("hidden");
    setInputsDisabled(false);
    if (debugEnabledByUs) {
      debugEnabledByUs = false;
      setDebugMode(false);
    }
  }

  // --- Entradas desde app.js ------------------------------------------------

  function onSample(s) {
    if (state !== "recording") return;
    const t = performance.now();
    if (Number.isFinite(s.seq)) {
      // Solo cuenta huecos hacia adelante: si seq vuelve a empezar (reinicio
      // del pendant) no se suma como pérdida.
      if (take.lastSeq !== null && s.seq > take.lastSeq + 1) take.lost += s.seq - take.lastSeq - 1;
      take.lastSeq = s.seq;
    }
    if (take.firstSampleT === null) take.firstSampleT = t;
    take.lastSampleT = t;
    take.samples += 1;
    take.rows.push([
      take.take_id, take.participant, take.label, take.source, (t - take.t0).toFixed(1), s.seq,
      s.ax, s.ay, s.az, s.gx, s.gy, s.gz, s.temp, s.fall_state ?? "", "", "",
    ]);
  }

  function onEvent(evt) {
    if (state !== "recording") return;
    const t = performance.now();
    const { type, event, ...rest } = evt; // eslint-disable-line no-unused-vars
    take.events += 1;
    take.rows.push([
      take.take_id, take.participant, take.label, take.source, (t - take.t0).toFixed(1), "",
      "", "", "", "", "", "", "", evt.state ?? "", event ?? "", JSON.stringify(rest),
    ]);
  }

  function onModeChange(mode) {
    if (mode !== "idle" || state === "idle") return;
    if (state === "recording") stop("conexión cortada durante la toma");
    else cancel();
  }

  // --- Render ---------------------------------------------------------------

  function renderStats() {
    if (!take) return;
    const dur = (performance.now() - take.t0) / 1000;
    const hz = rateHz(take);
    ui.duration.textContent = dur.toFixed(1);
    ui.samples.textContent = take.samples;
    ui.rate.textContent = hz === null ? "--" : hz.toFixed(0);
    ui.lost.textContent = take.lost;
    if (dur < 2) return;
    if (take.samples === 0) showWarn("No están llegando muestras. ¿El collar está activo y emparejado?");
    else {
      const low = lowRateMessage(hz, take.source);
      if (low) showWarn(low);
      else hideWarn();
    }
  }

  function renderProgress() {
    ui.progress.replaceChildren();
    const p = ui.participant.value.trim();
    ui.resetCountsBtn.disabled = !PARTICIPANT_RE.test(p);
    if (!PARTICIPANT_RE.test(p)) {
      ui.progress.textContent = "Poné un código de participante para ver su progreso.";
      return;
    }
    for (const g of LABEL_GROUPS) {
      for (const [value, text] of g.items) {
        const n = getCount(p, value);
        const span = document.createElement("span");
        span.textContent = `${text}: ${n} / ${g.target}`;
        if (n >= g.target) span.className = "done";
        ui.progress.appendChild(span);
      }
    }
  }

  function renderTakes() {
    ui.takes.replaceChildren();
    ui.indexBtn.disabled = takes.length === 0;
    ui.allBtn.disabled = takes.length === 0;
    for (const rec of [...takes].reverse()) {
      const li = document.createElement("li");
      const hz = rec.rate_hz === "" ? null : Number(rec.rate_hz);
      if (lowRateMessage(hz, rec.source)) li.className = "low-rate";
      const text = document.createElement("span");
      text.textContent =
        `${rec.take_id} · ${rec.duration_s} s · ${rec.samples} muestras · ` +
        `${rec.rate_hz || "--"} Hz · ${rec.lost_samples} perdidas` +
        (rec.source === "sim" ? " · simulada" : "");
      const dl = document.createElement("button");
      dl.textContent = "Descargar";
      dl.addEventListener("click", () => downloadText(rec.file, toCsv([CSV_COLUMNS, ...rec.rows])));
      const del = document.createElement("button");
      del.textContent = "Descartar";
      del.addEventListener("click", () => {
        if (!confirm(`¿Descartar ${rec.take_id}? Si ya la descargaste, borrá también el archivo.`)) return;
        takes.splice(takes.indexOf(rec), 1);
        bumpCount(rec.participant, rec.label, -1);
        renderTakes();
        renderProgress();
      });
      li.append(text, dl, del);
      ui.takes.appendChild(li);
    }
  }

  function setState(text, cls) {
    ui.state.textContent = text;
    ui.state.className = `status ${cls}`;
  }

  function showWarn(text) {
    ui.warn.textContent = text;
    ui.warn.classList.remove("hidden");
  }

  function hideWarn() {
    ui.warn.classList.add("hidden");
  }

  function setInputsDisabled(disabled) {
    for (const el of [ui.participant, ui.label, ui.notes, ui.countdown, ui.autoDownload]) el.disabled = disabled;
  }

  // --- Descargas -----------------------------------------------------------

  function downloadIndex() {
    const rows = takes.map((r) => INDEX_COLUMNS.map((c) => r[c]));
    downloadText(`indice_${fileStamp()}.csv`, toCsv([INDEX_COLUMNS, ...rows]));
  }

  function downloadAll() {
    const rows = takes.flatMap((r) => r.rows);
    downloadText(`tomas_${fileStamp()}.csv`, toCsv([CSV_COLUMNS, ...rows]));
  }

  // --- Contadores por participante (persisten en el navegador) --------------

  function getCount(p, label) {
    return counts[p]?.[label] ?? 0;
  }

  function bumpCount(p, label, delta) {
    counts[p] = counts[p] || {};
    counts[p][label] = Math.max(0, getCount(p, label) + delta);
    saveCounts();
  }

  function saveCounts() {
    try { localStorage.setItem(COUNTS_KEY, JSON.stringify(counts)); } catch { /* sin storage */ }
  }

  return { onSample, onEvent, onModeChange };
}

// --- Utilidades ---------------------------------------------------------------

function rateHz(t) {
  if (!t || t.samples < 2 || t.lastSampleT === t.firstSampleT) return null;
  return (t.samples - 1) / ((t.lastSampleT - t.firstSampleT) / 1000);
}

function lowRateMessage(hz, source) {
  if (hz === null || hz >= MIN_RATE_HZ) return null;
  if (source === "sim") return "Simulación: la tasa es baja a propósito, sirve solo para probar el grabador.";
  return `Tasa baja (${hz.toFixed(0)} Hz). Para el dataset hacen falta ~100 Hz: grabá conectada al Master con el modo debug prendido.`;
}

function loadCounts() {
  try {
    const parsed = JSON.parse(localStorage.getItem(COUNTS_KEY) || "{}");
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function csvCell(v) {
  if (v === null || v === undefined) return "";
  const s = String(v);
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function toCsv(rows) {
  return rows.map((r) => r.map(csvCell).join(",")).join("\n") + "\n";
}

function fileStamp() {
  return new Date().toISOString().replace(/[-:]/g, "").replace(/\..*$/, "").replace("T", "-");
}

function downloadText(filename, text) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
