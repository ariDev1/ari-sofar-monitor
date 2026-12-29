// Independent CHINT meter evidence. Browsers only render persisted observations
// and raw frames; this module never opens a meter interface or starts a worker.
import {meters, meterLatest, meterHistory, meterSessions, meterFrames,
  meterExchanges, meterComparison} from "./api.js";
import {electricalPresentation} from "./color-semantics.js";

const body = () => document.getElementById("meter-body");
const summary = () => document.getElementById("meter-summary");
const summaryCache = new Map();
const num = value => value == null ? "—" : String(Number(Number(value).toPrecision(10)));
const utc = value => value ? value.replace("T", " ").replace("+00:00", "Z") : "—";
const label = value => value == null ? "—" : String(value).replaceAll("_", " ");

function card(title, values, className = "") {
  const section = document.createElement("section");
  section.className = `evidence-card ${className}`.trim();
  const h = document.createElement("h3");
  h.textContent = title;
  const dl = document.createElement("dl");
  for (const [key, value] of Object.entries(values)) {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = key.replaceAll("_", " ");
    dd.textContent = value == null ? "—" : String(value);
    dl.append(dt, dd);
  }
  section.append(h, dl);
  return section;
}

function table(headers, rows, className = "raw-table") {
  const tableElement = document.createElement("table");
  tableElement.className = className;
  const head = document.createElement("tr");
  for (const value of headers) {
    const th = document.createElement("th");
    th.textContent = value;
    head.append(th);
  }
  tableElement.append(head);
  for (const row of rows) {
    const tr = document.createElement("tr");
    for (const value of row) {
      const td = document.createElement("td");
      if (value && typeof value === "object" && !Array.isArray(value)) {
        td.textContent = value.text == null ? "—" : String(value.text);
        if (value.className) td.classList.add(...value.className.split(/\s+/).filter(Boolean));
        if (value.title) td.title = value.title;
      } else {
        td.textContent = value == null ? "—" : String(value);
      }
      tr.append(td);
    }
    tableElement.append(tr);
  }
  return tableElement;
}

function meterValueCell(text, registerId, rawValue, unit) {
  const info = electricalPresentation(registerId, rawValue, null, {valueText: text, unit});
  return {
    text,
    className: info.className,
    title: info.direction ? info.direction.accessibleLabel : "",
  };
}

function meterDeviceSelected(deviceId) {
  const select = document.getElementById("device-select");
  return !select || !select.value || select.value === deviceId;
}

function applyMeterMenuVisibility(configured) {
  const button = document.querySelector('#console-monitoring [data-open="meter"]');
  if (button) button.hidden = !configured;
}

export async function refreshMeterSummary(deviceId) {
  const element = summary();
  if (!element) return;
  const now = Date.now();
  const cached = summaryCache.get(deviceId);
  if (cached && now - cached.at < 30000) {
    if (meterDeviceSelected(deviceId)) {
      element.textContent = cached.text;
      element.title = cached.title;
    }
    return;
  }
  const previousText = element.textContent;
  const previousTitle = element.title;
  summaryCache.set(deviceId, {at: now, text: previousText, title: previousTitle});
  try {
    const listing = await meters();
    if (!meterDeviceSelected(deviceId)) return;
    applyMeterMenuVisibility(Boolean(listing.configured) ||
      (Array.isArray(listing.meters) && listing.meters.length > 0));
    const meter = listing.meters.find(item => item.installation_id === deviceId);
    let textValue, titleValue;
    if (!listing.configured) {
      textValue = "Not configured";
      titleValue = "No passive CHINT meter source is configured in this installation.";
    } else if (!meter) {
      textValue = "No meter for device";
      titleValue = "";
    } else {
      const data = meter.data || {};
      textValue = data.synthetic ? "Synthetic fixture" :
        data.observations ? `${data.observations} observations` : "No capture";
      titleValue = `${meter.name} · ${data.sessions || 0} session(s) · ` +
        `${data.frames || 0} raw frame(s) · passive receive-only`;
    }
    element.textContent = textValue;
    element.title = titleValue;
    summaryCache.set(deviceId, {at: Date.now(), text: textValue, title: titleValue});
  } catch {
    if (!meterDeviceSelected(deviceId)) return;
    const textValue = "Unavailable";
    element.textContent = textValue;
    summaryCache.set(deviceId, {at: Date.now(), text: textValue, title: ""});
  }
}

function statusSection(meter, latest) {
  const session = latest.latest_session || meter.data?.latest_session;
  const diagnostics = session?.diagnostics || {};
  const data = meter.data || {};
  const identity = card("Meter source identity · explicit persistent association", {
    meter_id: meter.meter_id,
    name: meter.name,
    installation: `${meter.installation_id} (${meter.installation_known ? "configured inverter" : "unknown installation"})`,
    model: meter.model,
    catalogue: `${meter.catalogue?.id}@${meter.catalogue?.version}`,
    measurement_point: meter.measurement_point,
    transport: meter.transport,
    passive_receive_only: meter.passive_receive_only ? "Yes" : "NO",
    transmit_capability: meter.transmit_capability,
    serial: meter.serial,
    slave_address: meter.slave_address,
    baud: meter.baud,
    parity: meter.parity,
    data_bits: meter.data_bits,
    stop_bits: meter.stop_bits,
    interface: meter.interface,
    notes: meter.notes ?? meter.note ?? "",
  });
  const communication = card("Passive communication diagnostics", {
    sessions_stored: data.sessions ?? diagnostics.sessions,
    observations_stored: data.observations,
    frames_observed: data.frames,
    exchanges_observed: data.exchanges,
    latest_session: session?.session_id,
    session_mode: session?.mode,
    source_label: session?.source_label,
    session_started: utc(session?.started_at),
    session_ended: utc(session?.ended_at),
    isolation: session?.isolation,
    transmit_capability: session?.transmit_capability,
    successful_exchanges: diagnostics.successful_exchanges,
    exceptions: diagnostics.exceptions,
    timeouts: diagnostics.timeouts,
    crc_errors: diagnostics.crc_errors,
    malformed_frames: diagnostics.malformed_frames,
    partial_frames: diagnostics.partial_frames,
    length_mismatches: diagnostics.length_mismatches,
    unmatched_responses: diagnostics.unmatched_responses,
    duplicates: diagnostics.duplicates,
    observed_definition_fraction: diagnostics.observed_definition_fraction == null ?
      "—" : `${(diagnostics.observed_definition_fraction * 100).toFixed(1)} %`,
    missing_definitions: (diagnostics.missing_register_ids || []).join(", ") || "None",
    note: "A framing or decode failure is recorded as evidence; it is not converted into a fabricated measurement.",
  });
  const ratio = card("CT/PT authority · no assumed ratio", {
    ratio_status: diagnostics.ratio_status,
    observed_ir_at: diagnostics.ratio_ir_at,
    observed_ur_at: diagnostics.ratio_ur_at,
    primary_values_qualified: diagnostics.primary_values_qualified ?? 0,
    calculation_eligible_observations: diagnostics.calculation_eligible_observations ?? 0,
    note: diagnostics.ratio_note || "Installed ratios unresolved; primary candidates are not qualified.",
  });
  return [identity, communication, ratio];
}

function latestMeasurements(latest) {
  const observations = latest.observations || [];
  if (!observations.length) {
    return card("Latest stored observations", {
      status: "No CHINT observations stored for this meter.",
      note: "Absence is not a zero measurement and does not prove meter absence.",
    });
  }
  const groups = new Map();
  for (const observation of observations) {
    const category = observation.category || "other";
    if (!groups.has(category)) groups.set(category, []);
    groups.get(category).push(observation);
  }
  const container = document.createElement("section");
  container.className = "meter-group";
  const heading = document.createElement("h3");
  heading.textContent = "Latest stored observation per register · independent source";
  container.append(heading);
  for (const [category, rows] of [...groups.entries()].sort()) {
    const details = document.createElement("details");
    details.open = true;
    details.className = "meter-category";
    const title = document.createElement("summary");
    title.textContent = `${label(category)} · ${rows.length} register(s)`;
    details.append(title);
    details.append(table(
      ["Quantity", "Secondary value", "Primary candidate", "Raw words",
        "Observed (UTC)", "Decode", "Semantic / sign", "Eligibility"],
      rows.sort((a, b) => a.register_id.localeCompare(b.register_id)).map(o => {
        const secondaryText = `${num(o.value_secondary)} ${o.unit} · scale ×${num(o.fixed_scale)}`;
        const primaryText = o.value_primary == null ? label(o.primary_status) :
          `${num(o.value_primary)} ${o.unit} · ${label(o.primary_status)}`;
        return [
          o.register_id,
          meterValueCell(secondaryText, o.register_id, o.value_secondary, o.unit),
          o.value_primary == null ? primaryText :
            meterValueCell(primaryText, o.register_id, o.value_primary, o.unit),
          JSON.stringify(o.raw_words),
          utc(o.observed_at),
          o.decode_status + (o.decode_error ? ` · ${o.decode_error}` : ""),
          `${o.semantic_status} · ${label(o.sign_status)}`,
          o.eligibility,
        ];
      })));
    container.append(details);
  }
  const calculated = latest.calculated || {};
  const rms = calculated.rms_apparent_power || [];
  if (rms.length) {
    const section = document.createElement("details");
    section.open = true;
    const title = document.createElement("summary");
    title.textContent = "RMS apparent power · S = Urms × Irms · PF = P/S · N unsigned";
    section.append(title);
    section.append(table(
      ["Phase", "S (VA)", "PF = P/S", "N (VA)", "P (W)", "Status",
        "Δt voltage→current (s)", "Δt P→voltage (s)", "Sources"],
      rms.map(item => [
        item.phase,
        meterValueCell(num(item.apparent_power_va), "chint_apparent_power", item.apparent_power_va, "VA"),
        item.power_factor == null ? "—" :
          meterValueCell(num(item.power_factor), "chint_power_factor", item.power_factor, "1"),
        meterValueCell(num(item.non_active_power_va), "chint_non_active_power", item.non_active_power_va, "VA"),
        meterValueCell(num(item.active_power_w), "grid_active_power_total", item.active_power_w, "W"),
        item.status,
        item.time_alignment?.voltage_to_current_offset_s ?? "—",
        item.time_alignment?.active_power_to_voltage_offset_s ?? "—",
        Object.entries(item.sources || {}).map(([key, value]) =>
          `${key}:${value}`).join(" · "),
      ])));
    const note = document.createElement("p");
    note.textContent = "S is Urms × Irms from near-time CHINT voltage and current, " +
      "not sqrt(P²+Q²). PF is undefined when S = 0. N is unsigned and expressed " +
      "in VA; if |P| > S the triangle is inconsistent and N is withheld. " +
      "Signed reactive power Q remains a separately reported quantity. " +
      "Voltage, current and power may be separate Modbus reads; the offsets are " +
      "shown and the result is not simultaneous or calculation-eligible.";
    section.append(note);
    container.append(section);
  }
  const pq = calculated.pq_vector_diagnostic || [];
  if (pq.length) {
    const section = document.createElement("details");
    section.open = true;
    const title = document.createElement("summary");
    title.textContent = "P/Q vector magnitude diagnostic · sqrt(P² + Q²) · NOT apparent power";
    section.append(title);
    section.append(table(
      ["Phase", "P (W)", "Q (var)", "sqrt(P²+Q²) (VA)", "Diagnostic only"],
      pq.map(item => [item.phase, num(item.active_power_w),
        num(item.reactive_power_var), num(item.pq_vector_magnitude_va),
        item.labelled_apparent_power ? "ERROR" : "Yes · not RMS S"])));
    const note = document.createElement("p");
    note.textContent = "sqrt(P²+Q²) is retained only as a separate diagnostic " +
      "quantity. It is not S = Urms × Irms, is not used as the PF denominator, " +
      "and is not substituted for apparent power.";
    section.append(note);
    container.append(section);
  }
  return container;
}

function historySection(meter, latest) {
  const container = document.createElement("section");
  container.className = "meter-history";
  const heading = document.createElement("h3");
  heading.textContent = "Historical CHINT channels · exact stored observations";
  container.append(heading);
  const controls = document.createElement("div");
  controls.className = "meter-controls";
  const channel = document.createElement("select");
  channel.id = "meter-history-channel";
  channel.setAttribute("aria-label", "CHINT history channel");
  for (const item of latest.available_channels || []) {
    const option = document.createElement("option");
    option.value = item.id;
    option.textContent = `${item.id} · ${item.category} · ${item.unit}`;
    channel.append(option);
  }
  const windowSelect = document.createElement("select");
  windowSelect.id = "meter-history-window";
  for (const [value, text] of [["60", "1 min"], ["300", "5 min"],
    ["900", "15 min"], ["3600", "60 min"]]) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = text;
    windowSelect.append(option);
  }
  windowSelect.value = "300";
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = "Load history";
  const chart = document.createElement("div");
  chart.className = "meter-chart";
  const chartSvg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  chartSvg.setAttribute("viewBox", "0 0 620 240");
  chartSvg.setAttribute("role", "img");
  chartSvg.setAttribute("aria-label", "Discrete CHINT stored observations");
  chart.append(chartSvg);
  const status = document.createElement("p");
  status.className = "meter-note";
  controls.append(channel, windowSelect, button);
  container.append(controls, chart, status);

  async function draw() {
    const observations = latest.observations || [];
    if (!observations.length) {
      status.textContent = "No stored CHINT observation to plot.";
      return;
    }
    const end = new Date(latest.latest_observation_at || observations[0].observed_at);
    const start = new Date(end.getTime() - Number(windowSelect.value) * 1000);
    try {
      const result = await meterHistory(meter.meter_id, channel.value,
        start.toISOString(), end.toISOString(), 600);
      drawChart(chartSvg, result.samples || [], channel.value,
        result.synthetic);
      status.textContent = `${result.samples.length} discrete stored sample(s) · ` +
        `${result.synthetic ? "SYNTHETIC FIXTURE" : "passive capture"} · ` +
        "no interpolation or resampling.";
    } catch (error) {
      status.textContent = `History unavailable: ${error.message}`;
    }
  }
  button.addEventListener("click", draw);
  channel.addEventListener("change", draw);
  windowSelect.addEventListener("change", draw);
  setTimeout(draw, 0);
  return container;
}

function drawChart(svg, samples, channel, synthetic) {
  svg.replaceChildren();
  const width = 620, height = 240, pad = 38;
  const ns = "http://www.w3.org/2000/svg";
  const axis = (x1, y1, x2, y2, cls = "meter-axis") => {
    const line = document.createElementNS(ns, "line");
    line.setAttribute("x1", x1); line.setAttribute("y1", y1);
    line.setAttribute("x2", x2); line.setAttribute("y2", y2);
    line.setAttribute("class", cls);
    svg.append(line);
  };
  if (!samples.length) {
    const text = document.createElementNS(ns, "text");
    text.setAttribute("x", width / 2); text.setAttribute("y", height / 2);
    text.setAttribute("text-anchor", "middle");
    text.textContent = "No samples in selected window";
    svg.append(text);
    return;
  }
  const times = samples.map(s => new Date(s.observed_at).getTime());
  const values = samples.map(s => s.value_secondary).filter(v => v != null);
  const minT = Math.min(...times), maxT = Math.max(...times);
  const minV = Math.min(...values), maxV = Math.max(...values);
  const spanT = maxT - minT || 1, spanV = maxV - minV || Math.max(1, Math.abs(maxV));
  const x = t => pad + (t - minT) / spanT * (width - pad * 2);
  const y = v => height - pad - (v - minV) / spanV * (height - pad * 2);
  axis(pad, height - pad, width - pad, height - pad);
  axis(pad, pad, pad, height - pad);
  for (const [index, sample] of samples.entries()) {
    if (sample.value_secondary == null) continue;
    const circle = document.createElementNS(ns, "circle");
    circle.setAttribute("cx", x(times[index]));
    circle.setAttribute("cy", y(sample.value_secondary));
    circle.setAttribute("r", "2.4");
    circle.setAttribute("class", "meter-point");
    const info = electricalPresentation(channel, sample.value_secondary, null, {
      valueText: "value", unit: sample.unit,
    });
    circle.classList.add(...info.className.split(/\s+/).filter(Boolean));
    const title = document.createElementNS(ns, "title");
    title.textContent = `${sample.observed_at} · ${num(sample.value_secondary)} ${sample.unit} · raw ${JSON.stringify(sample.raw_words)}` +
      (info.direction ? ` · ${info.direction.accessibleLabel}` : "");
    circle.append(title);
    svg.append(circle);
  }
  const title = document.createElementNS(ns, "text");
  title.setAttribute("x", pad); title.setAttribute("y", 18);
  title.setAttribute("class", "meter-chart-title");
  title.textContent = `${channel}${synthetic ? " · SYNTHETIC" : ""} · ${samples.length} points · min ${num(minV)} max ${num(maxV)}`;
  svg.append(title);
  const startLabel = document.createElementNS(ns, "text");
  startLabel.setAttribute("x", pad); startLabel.setAttribute("y", height - 12);
  startLabel.textContent = utc(samples[0].observed_at);
  svg.append(startLabel);
  const endLabel = document.createElementNS(ns, "text");
  endLabel.setAttribute("x", width - pad); endLabel.setAttribute("y", height - 12);
  endLabel.setAttribute("text-anchor", "end");
  endLabel.textContent = utc(samples[samples.length - 1].observed_at);
  svg.append(endLabel);
}

async function rawSection(meter, latest) {
  const container = document.createElement("section");
  container.className = "meter-raw";
  const heading = document.createElement("h3");
  heading.textContent = "Original passive frames and request/response association";
  container.append(heading);
  const controls = document.createElement("div");
  controls.className = "meter-controls";
  const select = document.createElement("select");
  select.id = "meter-session-select";
  const sessionListing = await meterSessions(meter.meter_id, 20);
  for (const session of sessionListing.sessions) {
    const option = document.createElement("option");
    option.value = session.session_id;
    option.textContent = `${utc(session.started_at)} · ${session.mode} · ${session.source_label}`;
    select.append(option);
  }
  if (latest.latest_session) select.value = latest.latest_session.session_id;
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = "Load raw session";
  controls.append(select, button);
  const target = document.createElement("div");
  container.append(controls, target);

  async function load() {
    target.replaceChildren();
    try {
      const [frameResult, exchangeResult] = await Promise.all([
        meterFrames(meter.meter_id, select.value, 400),
        meterExchanges(meter.meter_id, select.value, 400),
      ]);
      target.append(table(
        ["Frame", "Observed (UTC)", "Direction", "Source", "Bytes", "CRC", "Parse",
          "Original bytes", "Error"],
        frameResult.frames.map(f => [f.frame_id, utc(f.observed_at), f.direction,
          f.session_source_label, f.byte_count, f.crc_valid ? "valid" : "INVALID",
          f.parse_status, f.raw_hex, f.error])));
      target.append(table(
        ["Exchange", "Start", "Count", "Outcome", "Source", "Duplicate",
          "Latency ms", "Request at", "Response at", "Error"],
        exchangeResult.exchanges.map(e => [e.exchange_id,
          e.start_address == null ? null : `0x${e.start_address.toString(16).toUpperCase()}`,
          e.register_count, e.outcome, e.session_source_label,
          e.duplicate ? "yes" : "no",
          e.latency_ms == null ? null : num(e.latency_ms), utc(e.request_observed_at),
          utc(e.response_observed_at), e.error])));
    } catch (error) {
      target.append(card("Raw evidence unavailable", {detail: error.message}));
    }
  }
  button.addEventListener("click", load);
  setTimeout(load, 0);
  return container;
}

function comparisonSection(meter, latest) {
  const container = document.createElement("section");
  container.className = "meter-comparison";
  const heading = document.createElement("h3");
  heading.textContent = "Offline comparison with inverter-reported PCC values";
  const controls = document.createElement("div");
  controls.className = "meter-controls";
  const tolerance = document.createElement("select");
  for (const value of ["0.5", "2", "10"]) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = `±${value} s pairing`;
    tolerance.append(option);
  }
  tolerance.value = "2";
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = "Compare stored evidence";
  const target = document.createElement("div");
  controls.append(tolerance, button);
  container.append(heading, controls, target);
  const note = document.createElement("p");
  note.className = "meter-note";
  note.textContent = "Nearest stored samples are paired only for analysis; they are not simultaneous. No source replaces another.";
  container.append(note);

  button.addEventListener("click", async () => {
    target.replaceChildren();
    const observations = latest.observations || [];
    if (!observations.length) {
      target.append(card("Comparison unavailable", {detail: "No CHINT observations stored."}));
      return;
    }
    const end = new Date(latest.latest_observation_at || observations[0].observed_at);
    const start = new Date(end.getTime() - 300_000);
    try {
      const result = await meterComparison(meter.meter_id,
        start.toISOString(), end.toISOString(), tolerance.value);
      target.append(table(
        ["CHINT register", "Inverter channel", "Pair status", "Meter obs",
          "Inverter obs", "Paired", "Coverage", "Median Δ", "Median relative Δ",
          "Median |Δt| s", "Sign disagreements"],
        result.comparisons.map(row => [row.meter, row.inverter, row.status,
          row.meter_observations, row.inverter_observations, row.paired,
          row.coverage_fraction == null ? null : `${(row.coverage_fraction * 100).toFixed(1)} %`,
          row.difference ? num(row.difference.median) : null,
          row.relative_difference ? num(row.relative_difference.median) : null,
          row.time_offset_s ? num(row.time_offset_s.median) : null,
          row.sign_disagreements])));
      const energy = result.energy || {};
      target.append(card("Energy comparison · counter semantics unresolved", {
        simultaneity: result.simultaneity,
        chint_integrated_net_kwh: energy.chint_integrated_active_power?.net_kwh,
        inverter_integrated_net_kwh: energy.inverter_integrated_pcc_active_power?.net_kwh,
        difference_kwh: energy.difference?.net_chint_minus_inverter_kwh,
        chint_coverage: energy.chint_integrated_active_power?.coverage_fraction,
        inverter_coverage: energy.inverter_integrated_pcc_active_power?.coverage_fraction,
        counter_note: energy.counter_note,
      }));
      for (const [name, counter] of Object.entries(energy.counter_deltas || {})) {
        target.append(card(`Counter · ${name}`, counter));
      }
    } catch (error) {
      target.append(card("Comparison failed", {detail: error.message}));
    }
  });
  return container;
}

export async function loadMeterDrawer(deviceId, isCurrent = null) {
  const current = () => !isCurrent || isCurrent();
  const target = body();
  target.replaceChildren(card("Loading stored CHINT evidence", {status: "Reading local SQLite only"}));
  const listing = await meters();
  if (!current()) return;
  const latest = await meterLatestForDevice(deviceId, listing);
  if (!current()) return;
  const meter = listing.meters.find(item => item.installation_id === deviceId);
  if (!meter) {
    target.replaceChildren(card("CHINT meter · awaiting physical capture", {
      device_id: deviceId,
      configured_meters: listing.meters.length,
      status: "No passive CHINT capture is configured for this installation.",
      note: "A meter requires an explicit persistent identity in the local meter registry " +
        "and an operator-approved receive-only capture. No synthetic meter values are " +
        "inserted into the operational workspace; the service opens no meter interface " +
        "and infers no value from the inverter.",
    }));
    return;
  }
  if (!latest) {
    target.replaceChildren(card("CHINT meter · awaiting physical capture", {
      meter_id: meter.meter_id,
      status: "No persisted meter observations were found.",
      note: "Absence is not a zero measurement and does not prove physical meter absence. " +
        "No synthetic values are shown in the operational workspace.",
    }));
    return;
  }
  target.replaceChildren();
  if (latest.synthetic) {
    target.append(card("SYNTHETIC EVIDENCE · NOT A PHYSICAL METER OBSERVATION",
      {source_labels: latest.source_labels.join(", "),
       statement: "Fixture frames exercise parsing, decoding, provenance and the UI offline. " +
         "They do not describe the installed meter or its wiring."}, "synthetic-notice"));
  }
  for (const section of statusSection(meter, latest)) target.append(section);
  target.append(latestMeasurements(latest));
  target.append(historySection(meter, latest));
  const raw = await rawSection(meter, latest);
  if (!current()) return;
  target.append(raw);
  target.append(comparisonSection(meter, latest));
}

async function meterLatestForDevice(deviceId, listing = null) {
  try {
    const resolvedListing = listing || await meters();
    const meter = resolvedListing.meters.find(item => item.installation_id === deviceId);
    return meter ? await meterLatest(meter.meter_id) : null;
  } catch {
    return null;
  }
}
