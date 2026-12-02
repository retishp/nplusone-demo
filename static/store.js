/* Reli Store — the customer report.
 *
 * Fetches /api/report, which runs whatever strategy the admin saved. With the
 * per-row strategy and any latency at all, that request takes seconds: the page
 * is honest about the wait rather than hiding it. */

const started = performance.now();
let ticker = null;

/* No New Relic SPA interaction handling here.
 *
 * An earlier version held the page-load interaction open across this fetch with
 * newrelic.interaction({targetPageLoad: true, waitForEnd: true}). It is out again
 * because it was never shown to help: the measurements that motivated it were
 * confounded (a console-triggered fetch plus a forced harvest, versus the page's
 * own load-time fetch plus a natural harvest), and it carries a real cost —
 * waitForEnd makes the page-load interaction's duration include this request.
 *
 * What is actually confirmed: with the fast strategy the AJAX and its distributed
 * trace show up in New Relic. Slow settings are unconfirmed either way.
 */

function showElapsed() {
  const seconds = (performance.now() - started) / 1000;
  $("#loading-text").textContent =
    seconds < 1.2
      ? "Building the report…"
      : `Building the report… ${seconds.toFixed(1)} s so far`;
}

function fillFigures(figures) {
  const average = figures.customers ? figures.value / figures.customers : 0;
  const cells = {
    customers: fmtInt.format(figures.customers),
    orders: fmtInt.format(figures.orders),
    value: fmtMoney0.format(figures.value),
    average: fmtMoney0.format(average),
  };
  for (const [key, value] of Object.entries(cells)) {
    $(`[data-figure="${key}"]`).textContent = value;
  }
}

function fillTable(report, top) {
  const ranked = [...report]
    .sort((a, b) => b.lifetime_value - a.lifetime_value)
    .slice(0, top);

  $("#tbody").innerHTML = ranked
    .map((customer, i) => {
      const last = lastOrder(customer);
      return (
        `<tr><td class="num rank">${i + 1}</td>` +
        `<td class="name">${customer.name}` +
        `<span class="sub">${customer.email}</span></td>` +
        `<td class="col-city">${customer.city}</td>` +
        `<td class="num">${fmtInt.format(customer.order_count)}</td>` +
        `<td class="col-last">${last ? fmtDate.format(last) : "—"}</td>` +
        `<td class="num value">${fmtMoney.format(customer.lifetime_value)}</td></tr>`
      );
    })
    .join("");

  $("#table-wrap").hidden = false;
  return ranked.length;
}

function fillFooter(stats, settings, shown, total) {
  const foot = $("#foot");
  foot.hidden = false;

  $("#foot-timing").textContent =
    `Showing ${shown} of ${plural(total, "customer", "customers")}. ` +
    `This page took ${dur(stats.elapsed_ms)} to build, using ` +
    `${plural(stats.queries, "database query", "database queries")}.`;

  const hint =
    settings.strategy === "n+1"
      ? `Each customer and each of their orders is fetched with its own query, ` +
        `so the wait grows with the size of the table. Change the strategy in ` +
        `Settings to compare.`
      : `The whole report comes from a single joined query. Switch to the ` +
        `per-row strategy in Settings to see what that costs.`;

  $("#foot-hint").innerHTML = `${hint} <a href="/settings">Open settings</a>`;
}

function fail(message) {
  $("#loading").hidden = true;
  $("#error").hidden = false;
  $("#error-text").textContent = message;
}

function loadReport() {
  fetch("/api/report")
    .then((response) =>
      response.json().then((data) => {
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        return data;
      })
    )
    .then((data) => {
      clearInterval(ticker);
      $("#loading").hidden = true;

      fillFigures(data.totals);
      const shown = fillTable(data.report, data.settings.top);
      fillFooter(data.stats, data.settings, shown, data.totals.customers);
    })
    .catch((err) => {
      clearInterval(ticker);
      fail(err.message || "The request failed.");
    });
}

showElapsed();
ticker = setInterval(showElapsed, 100);

/* Start the request after the load event rather than during page load.
 *
 * Measured against New Relic's browser agent on this page: a fetch issued while
 * the document is still loading never appears as an AjaxRequest, and so never
 * produces a browser distributed trace — regardless of how long it takes (tested
 * at 0.48 s, 13.4 s and 27 s) and regardless of when the agent harvests. The same
 * request issued after load is captured every time. The agent is loaded and has
 * already wrapped window.fetch in both cases, so this is about *when* the request
 * starts, not whether it is instrumented.
 *
 * Deferring costs a few milliseconds and makes the report visible to browser
 * monitoring. Note that window.load fires before this request completes either
 * way, since the table is rendered asynchronously.
 */
if (document.readyState === "complete") {
  setTimeout(loadReport, 0);
} else {
  window.addEventListener("load", () => setTimeout(loadReport, 0));
}
