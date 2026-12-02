/* Helpers used by both pages. */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const STRATEGIES = ["n+1", "efficient"];
const LABELS = { "n+1": "One query per row", efficient: "One query total" };

const fmtInt = new Intl.NumberFormat("en-US");
const fmtMoney = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 2,
});
const fmtMoney0 = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 0,
});
const fmtDate = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  year: "numeric",
});

function dur(ms) {
  if (ms === 0) return "0";
  if (ms < 1) return `${ms.toFixed(2)} ms`;
  if (ms < 1000) return `${ms < 10 ? ms.toFixed(2) : Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(2)} s`;
  // 100 ms per query over 1,195 queries lands here; "119.50 s" does not read.
  return `${(ms / 60000).toFixed(1)} min`;
}

function durParts(ms) {
  if (ms < 1000) return [ms < 10 ? ms.toFixed(2) : String(Math.round(ms)), "ms"];
  return [(ms / 1000).toFixed(2), "s"];
}

function plural(n, one, many) {
  return `${fmtInt.format(n)} ${n === 1 ? one : many}`;
}

function css(name) {
  return getComputedStyle(document.body).getPropertyValue(name).trim();
}

function getSettings() {
  return fetch("/api/settings").then((r) => r.json());
}

function putSettings(changes) {
  return fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  }).then((r) => r.json());
}

function loadSchema() {
  return fetch("/api/schema")
    .then((r) => r.json())
    .then((counts) => {
      for (const [table, n] of Object.entries(counts)) {
        const cell = $(`[data-count="${table}"]`);
        if (cell) cell.textContent = fmtInt.format(n);
      }
      return counts;
    })
    .catch(() => null);
}

/* Most recent order across a customer's orders, or null. */
function lastOrder(customer) {
  let latest = null;
  for (const order of customer.orders) {
    const at = new Date(order.placed_at);
    if (!latest || at > latest) latest = at;
  }
  return latest;
}
