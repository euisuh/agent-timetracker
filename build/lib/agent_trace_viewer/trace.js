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

traceFile.addEventListener("change", async () => {
  const file = traceFile.files[0];
  traceReport = null;
  traceSearch.disabled = true;
  traceStatus.textContent = "";
  renderTrace();
  if (!file) return;
  try {
    if (file.size > 10 * 1024 * 1024) throw new Error("Trace report exceeds 10 MiB.");
    const text = await file.text();
    if (file !== traceFile.files[0]) return;
    const report = JSON.parse(text);
    const reason = report?.coverage_reason;
    const hasReason = String(reason) === reason && /^[a-z_]+$/.test(reason);
    if (hasReason && !("events" in report)) {
      traceStatus.textContent = `Timeline unavailable: ${reason}.`;
      return;
    }
    if (!Array.isArray(report?.events) || !Array.isArray(report?.threads) || report.events.length > 10000
      || !report.threads.every(item => Number.isSafeInteger(item?.thread) && (item.parent === null || Number.isSafeInteger(item.parent)))
      || !report.events.every(item => Number.isSafeInteger(item?.thread) && Number.isSafeInteger(item.elapsed_ms)
        && item.elapsed_ms >= 0 && ["Started", "Completed", "Recorded response"].includes(item.event))
      || (reason !== null && !hasReason)) {
      throw new Error("Choose a trace timeline JSON file (up to 10,000 events), such as a native usage report exported with --timeline.");
    }
    traceReport = report;
    traceSearch.disabled = false;
    renderTrace();
  } catch (error) {
    if (file === traceFile.files[0]) traceStatus.textContent = error instanceof Error ? error.message : "Could not read trace report.";
  }
});

traceSearch.addEventListener("input", renderTrace);
