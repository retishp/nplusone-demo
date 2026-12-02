/* Settings page: admin controls, plus a live query trace.
 *
 * Saving writes to the server, so the report page picks the change up on its
 * next load. Running a trace does not touch the saved settings. */

const LANE_H = 104;
const LANE_GAP = 10;
const PAD_RIGHT = 18;
const AXIS_H = 28;
const DEPTH = { 1: 1.0, 2: 0.62, 3: 0.38 };
const ALPHA = { 1: 1.0, 2: 0.8, 3: 0.55 };

/* The stream sends a level rather than repeating a table name 1,195 times. */
const TABLES = { 1: "customers", 2: "orders", 3: "order_items" };

/* Short lane tags for phones, where a 132px label gutter would eat the plot.
   The full wording stays in the key underneath the canvas. */
const SHORT = { "n+1": "Per row", efficient: "Single" };
const gutterFor = (width) => (width < 560 ? 76 : 132);

/* Each entry: { queries: [], sql: {level: text}, stats } */
const runs = { "n+1": null, efficient: null };

const canvas = $("#canvas");
const ctx = canvas.getContext("2d");
const tooltip = $("#tooltip");

let pending = [];
let frame = null;
let source = null;

/* ----------------------------------------------------------------- draw -- */

function timeMax() {
  let max = 0;
  for (const strategy of STRATEGIES) {
    const run = runs[strategy];
    if (!run || !run.queries.length) continue;
    const last = run.queries[run.queries.length - 1];
    max = Math.max(max, last.offset_ms + last.duration_ms);
  }
  return max || 1;
}

/* Sits above the largest value so the final mark is never clipped. */
function niceCeil(value) {
  const mag = 10 ** Math.floor(Math.log10(value));
  for (const step of [1, 1.5, 2, 2.5, 3, 4, 5, 7.5, 10]) {
    if (value <= step * mag) return step * mag;
  }
  return 10 * mag;
}

function layout() {
  const width = canvas.parentElement.clientWidth;
  const height = LANE_H * 2 + LANE_GAP + AXIS_H;
  const dpr = window.devicePixelRatio || 1;

  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  canvas.style.height = `${height}px`;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const gutter = gutterFor(width);
  return { width, height, gutter, plotW: Math.max(40, width - gutter - PAD_RIGHT) };
}

function laneTop(index) {
  return index * (LANE_H + LANE_GAP);
}

function draw() {
  frame = null;

  const { width, height, gutter, plotW } = layout();
  const narrow = width < 560;
  const tMax = niceCeil(timeMax());
  const ink = css("--ink");
  const muted = css("--muted");
  const rule = css("--rule");
  const colors = { "n+1": css("--slow"), efficient: css("--fast") };
  const face = 'Archivo, "Helvetica Neue", Arial, sans-serif';

  ctx.clearRect(0, 0, width, height);
  ctx.textBaseline = "alphabetic";

  const x = (ms) => gutter + (ms / tMax) * plotW;

  STRATEGIES.forEach((strategy, i) => {
    const top = laneTop(i);
    const base = top + LANE_H - 18;
    const run = runs[strategy];
    const count = run ? run.queries.length : 0;

    ctx.fillStyle = ink;
    ctx.textAlign = "left";
    ctx.font = `500 12px ${face}`;
    ctx.fillText(narrow ? SHORT[strategy] : LABELS[strategy], 0, top + 16);

    ctx.fillStyle = muted;
    ctx.font = `400 11px ${face}`;
    ctx.fillText(
      count ? plural(count, "query", "queries") : "not run yet",
      0,
      top + 33
    );

    ctx.strokeStyle = rule;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(gutter, base + 0.5);
    ctx.lineTo(gutter + plotW, base + 0.5);
    ctx.stroke();

    if (!count) return;

    const full = LANE_H - 46;

    /* One vertical mark per round trip; height encodes hierarchy depth. */
    ctx.strokeStyle = colors[strategy];
    for (const q of run.queries) {
      const px = Math.round(x(q.offset_ms)) + 0.5;
      ctx.globalAlpha = ALPHA[q.level];
      ctx.beginPath();
      ctx.moveTo(px, base);
      ctx.lineTo(px, base - full * DEPTH[q.level]);
      ctx.stroke();
    }
    ctx.globalAlpha = 1;

    /* A lone query is invisible as a hairline, so draw it to scale. */
    if (count === 1) {
      const q = run.queries[0];
      const w = Math.max(3, x(q.offset_ms + q.duration_ms) - x(q.offset_ms));
      ctx.fillStyle = colors[strategy];
      ctx.fillRect(x(q.offset_ms), base - full, w, full);
    }

    /* Direct label at the end of the trace. */
    const end = run.queries[count - 1];
    const endX = x(end.offset_ms + end.duration_ms);
    const total = run.stats ? run.stats.elapsed_ms : end.offset_ms + end.duration_ms;
    ctx.fillStyle = colors[strategy];
    ctx.font = `600 12px ${face}`;
    if (endX + 64 < width) {
      ctx.textAlign = "left";
      ctx.fillText(dur(total), endX + 7, base - 3);
    } else {
      ctx.textAlign = "right";
      ctx.fillText(dur(total), endX - 7, base - 3);
    }
  });

  /* Shared time axis. */
  const axisY = laneTop(2) - LANE_GAP + 4;
  ctx.strokeStyle = rule;
  ctx.fillStyle = muted;
  ctx.font = `400 11px ${face}`;

  /* Fewer ticks on a phone, where six labels would overlap into a smear. */
  const steps = narrow ? 2 : 5;
  for (let s = 0; s <= steps; s++) {
    const value = (tMax / steps) * s;
    const px = Math.round(x(value)) + 0.5;
    ctx.beginPath();
    ctx.moveTo(px, axisY);
    ctx.lineTo(px, axisY + 5);
    ctx.stroke();
    ctx.textAlign = s === 0 ? "left" : s === steps ? "right" : "center";
    ctx.fillText(dur(value), px, axisY + 18);
  }

  ctx.textAlign = "left";
  ctx.fillText("elapsed", 0, axisY + 18);
}

function scheduleDraw() {
  if (frame === null) frame = requestAnimationFrame(draw);
}

/* -------------------------------------------------------------- tooltip -- */

function nearest(list, ms) {
  if (!list || !list.length) return null;

  let lo = 0;
  let hi = list.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (list[mid].offset_ms < ms) lo = mid + 1;
    else hi = mid;
  }
  const after = list[lo];
  const before = list[Math.max(0, lo - 1)];
  return Math.abs(after.offset_ms - ms) < Math.abs(before.offset_ms - ms)
    ? after
    : before;
}

canvas.addEventListener("pointermove", (event) => {
  const rect = canvas.getBoundingClientRect();
  const px = event.clientX - rect.left;
  const py = event.clientY - rect.top;

  const index = py < laneTop(1) - LANE_GAP / 2 ? 0 : py < laneTop(2) ? 1 : -1;
  const gutter = gutterFor(rect.width);
  const plotW = Math.max(40, rect.width - gutter - PAD_RIGHT);
  const run = index < 0 ? null : runs[STRATEGIES[index]];

  if (!run || !run.queries.length || px < gutter - 4 || px > gutter + plotW + 4) {
    tooltip.hidden = true;
    return;
  }

  const ms = ((px - gutter) / plotW) * niceCeil(timeMax());
  const q = nearest(run.queries, ms);
  if (!q) {
    tooltip.hidden = true;
    return;
  }

  const sql = run.sql ? run.sql[q.level] : "";
  const params = q.params && q.params.length ? ` — ${q.params.join(", ")}` : "";
  const target =
    STRATEGIES[index] === "efficient"
      ? "customers, orders and order items, joined"
      : TABLES[q.level];

  tooltip.innerHTML =
    `<div class="tip-head"><span>Query ${fmtInt.format(q.n)}</span>` +
    `<span>${dur(q.duration_ms)}</span></div>` +
    `<div>${target}${params}</div>` +
    `<div>${plural(q.rows, "row", "rows")} at ${dur(q.offset_ms)}</div>` +
    (sql ? `<div class="tip-sql">${sql.replace(/</g, "&lt;")}</div>` : "");

  tooltip.hidden = false;
  const tw = tooltip.offsetWidth;
  tooltip.style.left = `${Math.min(Math.max(8, px - tw / 2), rect.width - tw - 8)}px`;
  tooltip.style.top = `${laneTop(index) + LANE_H - 6}px`;
});

canvas.addEventListener("pointerleave", () => {
  tooltip.hidden = true;
});

/* --------------------------------------------------------------- panels -- */

function setReadout(strategy, stats) {
  $("#readout-for").textContent =
    `${LABELS[strategy]}, at ${dur(stats.latency_ms)} of simulated latency`;

  const cells = {
    queries: [fmtInt.format(stats.queries), ""],
    elapsed: durParts(stats.elapsed_ms),
    db: durParts(stats.db_time_ms),
    per: durParts(stats.per_query_ms),
  };
  for (const [key, [value, unit]] of Object.entries(cells)) {
    $(`[data-stat="${key}"]`).innerHTML = unit
      ? `${value}<span class="unit"> ${unit}</span>`
      : value;
  }
}

function setKey() {
  for (const strategy of STRATEGIES) {
    const run = runs[strategy];
    const cell = $(`[data-key="${strategy}"]`);
    if (!run) {
      cell.textContent = "not run yet";
    } else if (!run.stats) {
      cell.textContent = "running…";
    } else {
      cell.textContent =
        `${plural(run.stats.queries, "query", "queries")} ` +
        `in ${dur(run.stats.elapsed_ms)}`;
    }
  }
}

function setCompare() {
  const done = STRATEGIES.filter((s) => runs[s] && runs[s].stats);
  if (!done.length) return;

  $("#compare").hidden = false;
  const max = Math.max(...done.map((s) => runs[s].stats.elapsed_ms));

  $("#bars").innerHTML = done
    .map((strategy) => {
      const stats = runs[strategy].stats;
      const pct = Math.max(0.6, (stats.elapsed_ms / max) * 100);
      const swatch = strategy === "n+1" ? "slow" : "fast";
      return (
        `<div class="bar-row" data-series="${strategy}">` +
        `<div class="bar-label"><span class="swatch swatch-${swatch}"></span>` +
        `${LABELS[strategy]}</div>` +
        `<div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>` +
        `<div class="bar-value">${dur(stats.elapsed_ms)}</div>` +
        `</div>`
      );
    })
    .join("");

  const note = $("#compare-note");
  if (done.length === 2) {
    const slow = runs["n+1"].stats;
    const fast = runs.efficient.stats;
    const ratio = slow.elapsed_ms / Math.max(fast.elapsed_ms, 0.001);
    note.textContent =
      `${fmtInt.format(slow.queries)} queries against 1, for an identical report — ` +
      `${ratio.toFixed(ratio < 10 ? 1 : 0)}× the wall-clock time at ` +
      `${dur(slow.latency_ms)} of simulated latency. Each of those ` +
      `${fmtInt.format(slow.queries)} round trips pays the latency again, and ` +
      `every customer added to the table buys one more.`;
  } else {
    note.textContent = "Run the other strategy to compare.";
  }
}

/* ------------------------------------------------------------ run trace -- */

function flush(strategy) {
  if (!pending.length) return;
  const run = runs[strategy];
  if (run) for (const record of pending) run.queries.push(record);
  pending = [];
  scheduleDraw();
}

function runTrace() {
  if (source) source.close();

  const strategy = new FormData($("#settings-form")).get("strategy");
  const latencyMs = $("#latency").value;

  runs[strategy] = { queries: [], sql: null, stats: null };
  pending = [];
  setKey();
  scheduleDraw();

  const button = $("#run");
  const status = $("#status");
  button.disabled = true;
  status.textContent = "Connecting…";

  source = new EventSource(
    `/api/run?strategy=${encodeURIComponent(strategy)}` +
      `&latency_ms=${encodeURIComponent(latencyMs)}`
  );

  const finish = () => {
    button.disabled = false;
    if (source) source.close();
    source = null;
  };

  source.addEventListener("meta", (e) => {
    runs[strategy].sql = JSON.parse(e.data).sql;
  });

  source.addEventListener("query", (e) => {
    pending.push(JSON.parse(e.data));
    const seen = runs[strategy].queries.length + pending.length;
    status.textContent = `Running — ${plural(seen, "query", "queries")}`;
    flush(strategy);
  });

  source.addEventListener("done", (e) => {
    const data = JSON.parse(e.data);
    flush(strategy);
    runs[strategy].stats = data.stats;

    setReadout(strategy, data.stats);
    setKey();
    setCompare();
    scheduleDraw();

    status.textContent =
      `Done — ${plural(data.stats.queries, "query", "queries")} ` +
      `in ${dur(data.stats.elapsed_ms)}`;
    finish();
  });

  source.addEventListener("failed", (e) => {
    status.textContent = JSON.parse(e.data).error;
    finish();
  });

  source.onerror = () => {
    if (!source) return;
    status.textContent = "Lost the connection. Is server.py still running?";
    finish();
  };
}

/* ------------------------------------------------------------- settings -- */

const STRATEGY_NOTES = {
  "n+1":
    "Fetches each customer, then each of their orders, then each order's items " +
    "with its own query. Correct, and slow in proportion to the table size.",
  efficient:
    "Fetches the whole report in one joined query. Same numbers, one round trip.",
};

function showStrategyNote() {
  const chosen = new FormData($("#settings-form")).get("strategy");
  $("#strategy-note").textContent = STRATEGY_NOTES[chosen] || "";
}

/* Filled in by loadSchema, so the estimate below can use real row counts. */
let schemaCounts = null;

function showLatency() {
  const latency = Number($("#latency").value);
  $("#latency-out").textContent = `${latency.toFixed(1)} ms`;
  showEstimate(latency);
}

/* At the top of the range a per-row fetch takes minutes, which is the lesson but
   also a good way to think the page has hung. Say the number up front. */
function showEstimate(latency) {
  const note = $("#latency-estimate");
  const strategy = new FormData($("#settings-form")).get("strategy");

  if (!schemaCounts || !latency) {
    note.textContent = "";
    return;
  }

  const queries =
    strategy === "efficient"
      ? 1
      : 1 + schemaCounts.customers + schemaCounts.orders;
  const projected = queries * latency;

  note.textContent =
    `${plural(queries, "query", "queries")} × ${latency.toFixed(1)} ms ` +
    `≈ ${dur(projected)} of latency alone on the report page.`;
  note.classList.toggle("is-warning", projected >= 30000);
}

function showTop() {
  $("#top-out").textContent = $("#top").value;
}

function applySettings(data) {
  const radio = $(`input[name="strategy"][value="${data.strategy}"]`);
  if (radio) radio.checked = true;

  // The server owns the ceiling; the markup only carries a fallback.
  if (data.max_latency_ms) $("#latency").max = data.max_latency_ms;

  $("#latency").value = data.latency_ms;
  $("#top").value = data.top;
  showStrategyNote();
  showLatency();
  showTop();
}

function save(event) {
  event.preventDefault();
  const button = $("#save");
  button.disabled = true;
  $("#saved").textContent = "Saving…";

  putSettings({
    strategy: new FormData($("#settings-form")).get("strategy"),
    latency_ms: Number($("#latency").value),
    top: Number($("#top").value),
  })
    .then((data) => {
      applySettings(data);
      $("#saved").innerHTML =
        `Saved. <a href="/">See it on the report</a>`;
    })
    .catch(() => {
      $("#saved").textContent = "Could not save. Is server.py still running?";
    })
    .finally(() => {
      button.disabled = false;
    });
}

/* ----------------------------------------------------------------- init -- */

$("#settings-form").addEventListener("submit", save);
$("#settings-form").addEventListener("change", (event) => {
  if (event.target.name === "strategy") {
    showStrategyNote();
    showLatency(); // the estimate depends on which strategy is selected
  }
});
$("#run").addEventListener("click", runTrace);
$("#latency").addEventListener("input", showLatency);
$("#top").addEventListener("input", showTop);

window.addEventListener("resize", scheduleDraw);
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", scheduleDraw);

getSettings().then(applySettings).catch(showStrategyNote);

loadSchema().then((counts) => {
  schemaCounts = counts;
  showLatency(); // row counts just arrived, so the estimate can be computed
});

scheduleDraw();
