import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { runInNewContext } from "node:vm";

test("offline explorer imports, filters, and clears a lifecycle timeline", async () => {
  const handlers = new Map();
  const rows = [];
  const fileInput = { files: [], addEventListener: (_, fn) => handlers.set("file", fn) };
  const search = { value: "", disabled: true, addEventListener: (_, fn) => handlers.set("search", fn) };
  const status = { textContent: "" };
  const makeTable = rows => ({
    replaceChildren() { rows.length = 0; },
    insertRow() {
      const cells = [];
      rows.push(cells);
      return { insertCell() { const cell = { textContent: "" }; cells.push(cell); return cell; } };
    },
  });
  const elements = new Map([["#trace-file", fileInput], ["#trace-search", search], ["#trace-status", status], ["#trace-events", makeTable(rows)]]);
  const comparisonFile = { files: [], addEventListener: (_, fn) => handlers.set("comparison", fn) };
  const comparisonStatus = { textContent: "" };
  const comparison = { hidden: true };
  const comparisonRows = [];
  elements.set("#comparison-file", comparisonFile);
  elements.set("#comparison-status", comparisonStatus);
  elements.set("#comparison", comparison);
  elements.set("#comparison-rows", makeTable(comparisonRows));
  const source = await readFile(new URL("./trace.js", import.meta.url), "utf8");
  runInNewContext(source, { document: { querySelector: selector => elements.get(selector) } });

  fileInput.files = [{ text: async () => JSON.stringify({
    threads: [{ thread: 1, parent: null }, { thread: 2, parent: 1 }],
    events: [{ thread: 1, event: "Started", elapsed_ms: 0 }, { thread: 2, event: "Completed", elapsed_ms: 2500 }],
    coverage_reason: "incomplete_child",
  }) }];
  await handlers.get("file")();
  assert.equal(search.disabled, false);
  assert.match(status.textContent, /2 of 2 events.*incomplete_child/);
  search.value = "thread 2 completed";
  handlers.get("search")();
  assert.deepEqual(rows.map(row => row.map(cell => cell.textContent)), [["2.5", "2", "1", "Completed"]]);
  const snapshot = (elapsed, input, format = "codex_response_exclusive_v1") => ({
    threads: [{ thread: 1, parent: null }], events: [{ thread: 1, event: "Started", elapsed_ms: elapsed }],
    coverage_reason: null, counter_format: format, request_count: 1, counters: { input },
  });
  const file = report => ({ text: async () => JSON.stringify(report) });
  comparisonFile.files = [file(snapshot(600, 12))];
  await handlers.get("comparison")();
  assert.equal(comparison.hidden, false);
  const values = () => comparisonRows.map(row => row.map(cell => cell.textContent));
  assert.deepEqual(values()[0], ["Last observed event (ms)", "2500", "600", "-1900"]);
  assert.equal(values().length, 3);
  fileInput.files = [file(snapshot(800, 20))];
  await handlers.get("file")();
  assert.deepEqual(values().at(-1), ["Tokens · input", "20", "12", "-8"]);
  comparisonFile.files = [file(snapshot(600, 12, "claude_message_v1"))];
  await handlers.get("comparison")();
  assert.equal(values().length, 3);
  fileInput.files = [{ text: async () => "{}" }];
  await handlers.get("file")();
  assert.equal(search.disabled, true);
  assert.deepEqual(rows, []);
  assert.equal(comparison.hidden, true);
  assert.match(status.textContent, /exported with --timeline/);
});
