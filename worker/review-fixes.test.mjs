import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, before, beforeEach, test } from "node:test";
import worker from "./index.js";
import { accessJwt, headers, request, reset, sql, start, stop } from "./harness.mjs";

const auth = headers("alice", "test-token");
const admin = headers("admin", "test-token");
const create = async (body = {}) => (await request("/api/timesheets", { method: "POST", headers: auth, body: { project: "etc", activity: 1, description: "task", ...body } })).body;
const patch = (id, body) => request(`/api/timesheets/${id}`, { method: "PATCH", headers: auth, body });

before(start);
beforeEach(reset);
after(stop);

test("dashboard fails closed when OWNER_EMAIL is unset", async () => {
  const call = env => worker.fetch(new Request("https://time.example.com/api/projects", { headers: { host: "time.example.com", "cf-access-jwt-assertion": "x.y.z" } }), { DASHBOARD_HOST: "time.example.com", DB: {}, ...env });
  assert.equal((await call({})).status, 503);
  assert.equal((await call({ OWNER_EMAIL: "  " })).status, 503);
  // Waived explicitly: falls through to JWT verification, which rejects the junk token.
  assert.equal((await call({ ALLOW_ANY_ACCESS_USER: "true" })).status, 401);
});

test("dashboard rejects a valid JWT for a non-owner email", async () => {
  const dashboard = async email => ({ Host: "time.example.com", "Cf-Access-Jwt-Assertion": await accessJwt({ email }) });
  assert.equal((await request("/api/projects", { headers: await dashboard("owner@example.com") })).status, 200);
  assert.equal((await request("/api/projects", { headers: await dashboard("other@example.com") })).status, 401);
});

test("JWT with a future nbf is rejected", async () => {
  const jwt = await accessJwt({ nbf: Math.floor(Date.now() / 1000) + 3600 });
  assert.equal((await request("/api/projects", { headers: { Host: "time.example.com", "Cf-Access-Jwt-Assertion": jwt } })).status, 401);
});

test("unpaged timesheet list returns 250 rows and a cursor reaches the rest", async () => {
  const values = Array.from({ length: 300 }, (_, i) => `(${i + 1}, 2, 1, 1, ${i + 1}, 'bulk', '2026-01-01T00:00:00.000Z', '2026-01-01T00:01:00.000Z')`).join(",");
  await sql(`INSERT INTO timesheets (id, user_id, project_id, activity_id, task_id, description, begin, end) VALUES ${values};`);
  const first = (await request("/api/timesheets", { headers: auth })).body;
  assert.equal(first.length, 250);
  assert.equal(first.at(-1).id, 250);
  const rest = (await request(`/api/timesheets?cursor=${first.at(-1).id}`, { headers: auth })).body;
  assert.deepEqual(rest.map(row => row.id), Array.from({ length: 50 }, (_, i) => 251 + i));
  assert.equal((await request("/api/timesheets?cursor=1&limit=5", { headers: auth })).status, 400);
  assert.equal((await request("/api/timesheets?cursor=abc", { headers: auth })).status, 400);
});

test("token-only PATCH with identity keeps a running entry running", async () => {
  const entry = await create();
  for (const body of [{ tokens: { input: 5 } }, { tokens_by_agent: { alice: { input: 5 } } }]) {
    const res = await patch(entry.id, body);
    assert.equal(res.status, 200);
    assert.equal(res.body.end, null);
  }
  assert.notEqual((await patch(entry.id, {})).body.end, null);
});

test("racing duplicate project names map to 409", async () => {
  const results = await Promise.all(Array.from({ length: 6 }, () => request("/api/projects", { method: "POST", headers: admin, body: { name: "racy" } })));
  assert.ok(results.every(res => [200, 409].includes(res.status)), JSON.stringify(results.map(res => res.status)));
  assert.equal(results.filter(res => res.status === 200).length, 1);
});

test("explicit end with end_reason auto stores auto_closed", async () => {
  const entry = await create();
  const res = await patch(entry.id, { end: new Date().toISOString(), end_reason: "auto" });
  assert.equal(res.body.end_reason, "auto");
  assert.equal(res.body.auto_closed, true);
});

// Minimal draft-2020-12 subset check: enough for docs/task-segment.schema.json, no dependency.
function violations(value, schema, path = "$") {
  const types = [schema.type].flat().filter(Boolean);
  const kind = value === null ? "null" : Array.isArray(value) ? "array" : Number.isInteger(value) ? "integer" : typeof value;
  if (types.length && !types.includes(kind) && !(kind === "integer" && types.includes("number"))) return [`${path}: ${kind} not in ${types}`];
  if (schema.enum && !schema.enum.includes(value)) return [`${path}: ${value} not in enum`];
  if (schema.minimum != null && value < schema.minimum) return [`${path}: below minimum`];
  if (schema.format === "date-time" && value != null && Number.isNaN(Date.parse(value))) return [`${path}: bad date-time`];
  const found = [];
  if (kind === "object") {
    for (const key of schema.required ?? []) if (!(key in value)) found.push(`${path}.${key}: missing`);
    for (const [key, item] of Object.entries(value)) {
      if (schema.properties?.[key]) found.push(...violations(item, schema.properties[key], `${path}.${key}`));
      else if (schema.additionalProperties === false) found.push(`${path}.${key}: unexpected`);
    }
  }
  if (kind === "array" && schema.items) value.forEach((item, i) => found.push(...violations(item, schema.items, `${path}[${i}]`)));
  return found;
}

test("API entries conform to docs/task-segment.schema.json", async () => {
  const schema = JSON.parse(await readFile(new URL("../docs/task-segment.schema.json", import.meta.url), "utf8"));
  const entry = await create({ repo: "r", purpose: "research" });
  await patch(entry.id, { tokens_by_agent: { alice: { input: 1, output: 2, reasoning: 3, cache_read: 4, cache_write: 5, counter_format: (await request("/api/capabilities?feature=token_format", { headers: auth })).body.token_format[0] } } });
  await patch(entry.id, { end_reason: "paused" });
  await create();
  const rows = (await request("/api/timesheets", { headers: auth })).body;
  assert.equal(rows.length, 2);
  assert.deepEqual(rows.flatMap(row => violations(row, schema)), []);
  assert.deepEqual(violations({ ...rows[0], extra: 1 }, schema), ["$.extra: unexpected"]);
});

test("end_reason-only PATCH cannot rewrite an auto-closed or done entry", async () => {
  const auto = await create();
  await sql(`UPDATE timesheets SET end = '2026-01-01T02:00:00.000Z', end_reason = 'auto', auto_closed = 1 WHERE id = ${auto.id}`);
  const denied = await patch(auto.id, { end_reason: "done" });
  assert.equal(denied.status, 409);
  assert.equal((await patch(auto.id, { end_reason: "auto" })).status, 200);
  const stored = (await request("/api/timesheets", { headers: auth })).body.find(row => row.id === auto.id);
  assert.deepEqual([stored.end_reason, stored.auto_closed], ["auto", true]);

  const done = await create();
  assert.equal((await patch(done.id, { end_reason: "done" })).status, 200);
  assert.equal((await patch(done.id, { end_reason: "paused" })).body.end_reason, "done");
  assert.equal((await patch(done.id, { end_reason: "done" })).status, 200);
});

test("implicit close with end_reason auto sets auto_closed", async () => {
  const entry = await create();
  const res = await patch(entry.id, { end_reason: "auto" });
  assert.equal(res.body.end_reason, "auto");
  assert.equal(res.body.auto_closed, true);
});

test("dashboard writes require a JSON content type", async () => {
  const headers = { Host: "time.example.com", "Cf-Access-Jwt-Assertion": await accessJwt({ email: "owner@example.com" }), "content-type": "text/plain" };
  const res = await worker.fetch(new Request("https://time.example.com/api/projects", { method: "POST", headers, body: JSON.stringify({ name: "csrf" }) }), { DASHBOARD_HOST: "time.example.com", OWNER_EMAIL: "owner@example.com", DB: {} });
  assert.equal(res.status, 415);
});
