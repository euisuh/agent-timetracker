const traceFile = document.querySelector("#trace-file");
const traceSearch = document.querySelector("#trace-search");
const traceStatus = document.querySelector("#trace-status");
const traceEvents = document.querySelector("#trace-events");
let traceReport;

function renderTrace() {
  traceEvents.replaceChildren();
  if (!traceReport) return;

  const search = traceSearch.value.trim().toLowerCase();
  const parents = new Map(traceReport.threads.map(thread => [thread.thread, thread.parent]));
  let visible = 0;
  for (const item of traceReport.events) {
    if (!`thread ${item.thread} ${item.event}`.toLowerCase().includes(search)) continue;
    const row = traceEvents.insertRow();
    for (const value of [item.elapsed_ms / 1000, item.thread, parents.get(item.thread) ?? "—", item.event]) {
      row.insertCell().textContent = String(value);
    }
    visible++;
  }
  const coverage = traceReport.coverage_reason ? ` Coverage issue: ${traceReport.coverage_reason}.` : "";
  traceStatus.textContent = `Showing ${visible} of ${traceReport.events.length} events.${coverage}`;
}

const comparisonFile = document.querySelector("#comparison-file");
const comparisonStatus = document.querySelector("#comparison-status");
const comparisonTable = document.querySelector("#comparison");
const comparisonRows = document.querySelector("#comparison-rows");
let comparisonReport;

function renderComparison() {
  comparisonRows.replaceChildren();
  comparisonTable.hidden = !traceReport || !comparisonReport;
  if (comparisonTable.hidden) return;

  const metrics = [
    ["Last observed event (ms)", report => report.events.reduce((last, event) => Math.max(last, event.elapsed_ms), 0)],
    ["Threads", report => report.threads.length],
    ["Events", report => report.events.length],
  ];
  const formats = ["claude_message_v1", "codex_response_exclusive_v1"];
  if (!traceReport.coverage_reason && !comparisonReport.coverage_reason
    && formats.includes(traceReport.counter_format) && traceReport.counter_format === comparisonReport.counter_format) {
    metrics.push(["Requests", report => report.request_count]);
    for (const key of ["input", "output", "reasoning", "cache_read", "cache_write"]) {
      metrics.push([`Tokens · ${key}`, report => report.counters?.[key]]);
    }
  }
  for (const [label, read] of metrics) {
    const left = read(traceReport);
    const right = read(comparisonReport);
    if (!Number.isSafeInteger(left) || left < 0 || !Number.isSafeInteger(right) || right < 0) continue;
    const row = comparisonRows.insertRow();
    for (const value of [label, left, right, right - left]) row.insertCell().textContent = String(value);
  }
}

function watchTrace(input, status, update) {
  input.addEventListener("change", async () => {
    const file = input.files[0];
    status.textContent = "";
    update(null);
    if (!file) return;
    try {
      if (file.size > 10 * 1024 * 1024) throw new Error("Trace report exceeds 10 MiB.");
      const text = await file.text();
      if (file !== input.files[0]) return;
      const report = JSON.parse(text);
      const reason = report?.coverage_reason;
      const hasReason = String(reason) === reason && /^[a-z_]+$/.test(reason);
      if (hasReason && !("events" in report)) {
        status.textContent = `Timeline unavailable: ${reason}.`;
        return;
      }
      if (!Array.isArray(report?.events) || !Array.isArray(report?.threads) || report.events.length > 10000
        || !report.threads.every(item => Number.isSafeInteger(item?.thread) && (item.parent === null || Number.isSafeInteger(item.parent)))
        || !report.events.every(item => Number.isSafeInteger(item?.thread) && Number.isSafeInteger(item.elapsed_ms)
          && item.elapsed_ms >= 0 && ["Started", "Completed", "Recorded response"].includes(item.event))
        || (reason !== null && !hasReason)) {
        throw new Error("Choose a trace timeline JSON file (up to 10,000 events), such as a native usage report exported with --timeline.");
      }
      update(report);
    } catch (error) {
      if (file === input.files[0]) status.textContent = error instanceof Error ? error.message : "Could not read trace report.";
    }
  });
}

watchTrace(traceFile, traceStatus, report => {
  traceReport = report;
  traceSearch.disabled = !report;
  renderTrace();
  renderComparison();
});
watchTrace(comparisonFile, comparisonStatus, report => {
  comparisonReport = report;
  if (report) {
    comparisonStatus.textContent = report.coverage_reason
      ? `Comparison loaded. Coverage issue: ${report.coverage_reason}.`
      : "Comparison loaded.";
  }
  renderComparison();
});
traceSearch.addEventListener("input", renderTrace);
