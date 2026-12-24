import { timingSafeEqual } from "node:crypto";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import worker from "./index.js";

// Workers exposes this comparison on SubtleCrypto; Node exposes it separately.
crypto.subtle.timingSafeEqual = timingSafeEqual;

function database(interleave) {
  const sqlite = new DatabaseSync(":memory:");
  for (const file of readdirSync("migrations").filter(file => file.endsWith(".sql")).sort()) sqlite.exec(readFileSync(`migrations/${file}`, "utf8"));
  sqlite.exec(`INSERT INTO users (id, username, role, active, token_hash) VALUES (2, 'alice', 'user', 1, '4c5dc9b7708905f77f5e5d16316b5dfb425e68cb326dcd55a860e90a7707031e');
    INSERT INTO timesheets (id, user_id, project_id, activity_id, task_id, description, purpose, begin, end, end_reason)
    VALUES (42, 2, 1, 1, 42, 'research task', 'research', '2026-01-01T00:00:00Z', '2026-01-01T01:00:00Z', 'paused');`);
  return {
    sqlite,
    prepare(sql) {
      return {
        bind(...values) {
          const statement = sqlite.prepare(sql);
          return {
            async first() {
              if (sql.startsWith("SELECT archived FROM projects")) interleave(sqlite);
              return statement.get(...values) ?? null;
            },
            async all() { return { results: statement.all(...values) }; },
            run() {
              const result = statement.run(...values);
              return { meta: { changes: Number(result.changes), last_row_id: Number(result.lastInsertRowid) } };
            },
          };
        },
      };
    },
    async batch(statements) {
      sqlite.exec("BEGIN");
      try {
        const results = statements.map(statement => statement.run());
        sqlite.exec("COMMIT");
        return results;
      } catch (error) {
        sqlite.exec("ROLLBACK");
        throw error;
      }
    },
  };
}

const mutation = (db, method, body, interleave, search = "") => {
  const options = { method, headers: { "X-AUTH-USER": "alice", "X-AUTH-TOKEN": "test-token", "content-type": "application/json" } };
  if (method !== "DELETE") options.body = JSON.stringify(search ? body : { identity: "2:42:2026-01-01T00:00:00.000Z", ...body });
  if (method === "DELETE" && !search) search = "?identity=2:42:2026-01-01T00:00:00.000Z";
  const request = new Request(`https://time-api.example.com/api/timesheets/42${search}`, options);
  if (interleave) {
    const stream = request.body;
    Object.defineProperty(request, "body", { get() { interleave(db.sqlite); return stream; } });
  }
  return worker.fetch(request, { DB: db });
};

function replaceOwner(sqlite) {
  sqlite.exec(`DELETE FROM timesheet_tokens WHERE timesheet_id = 42; DELETE FROM timesheets WHERE id = 42;
    INSERT INTO users (id, username, role, active, token_hash) VALUES (3, 'bob', 'user', 1, 'unused');
    INSERT INTO timesheets (id, user_id, project_id, activity_id, task_id, description, begin, tokens_input)
    VALUES (42, 3, 1, 1, 42, 'private task', '2026-01-02T00:00:00Z', 17);
    INSERT INTO timesheet_tokens (timesheet_id, user_id, input) VALUES (42, 3, 17);`);
}

function assertReplacementIntact(sqlite) {
  assert.equal(sqlite.prepare("SELECT description FROM timesheets WHERE id = 42").get().description, "private task");
  assert.equal(sqlite.prepare("SELECT tokens_input FROM timesheets WHERE id = 42").get().tokens_input, 17);
  assert.deepEqual(sqlite.prepare("SELECT user_id, input FROM timesheet_tokens WHERE timesheet_id = 42").all().map(row => [row.user_id, row.input]), [[3, 17]]);
}

test("PATCH cannot mutate a source ID reused by another owner", async () => {
  for (const body of [{ description: "wrong" }, { tokens: { input: 99 } }, { tokens_by_agent: { alice: { input: 99 } } }, { purpose: "business" }]) {
    const db = database(() => {});
    try {
      assert.equal((await mutation(db, "PATCH", body, replaceOwner)).status, 409);
      assertReplacementIntact(db.sqlite);
    } finally { db.sqlite.close(); }
  }
});

test("DELETE cannot remove a replaced source or its token rows", async () => {
  const db = database(() => {});
  const batch = db.batch.bind(db);
  db.batch = async statements => { replaceOwner(db.sqlite); return batch(statements); };
  try {
    assert.equal((await mutation(db, "DELETE")).status, 409);
    assertReplacementIntact(db.sqlite);
  } finally { db.sqlite.close(); }
});

test("PATCH and DELETE accept legacy raw begin timestamps without exposing them", async () => {
  const db = database(() => {});
  try {
    db.sqlite.exec("UPDATE timesheets SET begin = '2026-01-01 00:00:00.123456' WHERE id = 42");
    const result = await mutation(db, "PATCH", { description: "corrected" });
    assert.equal(result.status, 200);
    const entry = await result.json();
    assert.equal(entry.description, "corrected");
    assert.ok(!("stored_begin" in entry));
    assert.equal((await mutation(db, "DELETE", null, null, `?identity=2:42:${entry.begin}`)).status, 204);
    assert.equal(db.sqlite.prepare("SELECT COUNT(*) AS total FROM timesheets").get().total, 0);
  } finally { db.sqlite.close(); }
});

test("an unrelated batch failure remains a server error and rolls back mutations", async () => {
  const db = database(() => {});
  const batch = db.batch.bind(db);
  db.batch = statements => batch([...statements, db.prepare("SELECT json(?)").bind("invalid")]);
  const originalError = console.error;
  console.error = () => {};
  try {
    assert.equal((await mutation(db, "PATCH", { description: "wrong" })).status, 500);
    assert.equal(db.sqlite.prepare("SELECT description FROM timesheets WHERE id = 42").get().description, "research task");
  } finally { console.error = originalError; db.sqlite.close(); }
});

function recent(db) {
  const begin = new Date(Date.now() - 60000).toISOString();
  db.sqlite.prepare("UPDATE timesheets SET begin = ?, end = ? WHERE id = 42").run(begin, begin);
  return begin;
}

function running(sqlite, owner, begin) {
  sqlite.prepare("INSERT INTO timesheets (id, user_id, project_id, activity_id, task_id, description, begin) VALUES (43, ?, 1, 1, 42, 'running', ?)").run(owner, begin);
}

test("reopen distinguishes owners and legacy null task IDs", async () => {
  const db = database(() => {});
  try {
    const begin = recent(db);
    db.sqlite.exec("INSERT INTO users (id, username, role, active, token_hash) VALUES (3, 'bob', 'user', 1, 'unused')");
    running(db.sqlite, 3, begin);
    assert.equal((await mutation(db, "PATCH", { end: null, identity: `2:42:${begin}` })).status, 200);
    db.sqlite.prepare("UPDATE timesheets SET end = ?, task_id = NULL WHERE id = 42").run(begin);
    db.sqlite.exec("UPDATE timesheets SET user_id = 2 WHERE id = 43");
    assert.equal((await mutation(db, "PATCH", { end: null, identity: `2:42:${begin}` })).status, 409);
    assert.equal(db.sqlite.prepare("SELECT end FROM timesheets WHERE id = 42").get().end, begin);
  } finally { db.sqlite.close(); }
});

test("reopen rechecks competing running segments inside its atomic batch", async () => {
  const db = database(() => {});
  const begin = recent(db);
  const batch = db.batch.bind(db);
  db.batch = async statements => { running(db.sqlite, 2, begin); return batch(statements); };
  try {
    assert.equal((await mutation(db, "PATCH", { end: null, description: "wrong", identity: `2:42:${begin}` })).status, 409);
    const entry = db.sqlite.prepare("SELECT end, description FROM timesheets WHERE id = 42").get();
    assert.equal(entry.end, begin);
    assert.equal(entry.description, "research task");
  } finally { db.sqlite.close(); }
});

test("reopen rejects a later segment closed just before the batch", async () => {
  const db = database(() => {});
  const begin = recent(db);
  const batch = db.batch.bind(db);
  db.batch = async statements => {
    running(db.sqlite, 2, begin);
    db.sqlite.prepare("UPDATE timesheets SET end = ?, end_reason = 'done' WHERE id = 43").run(begin);
    return batch(statements);
  };
  try {
    assert.equal((await mutation(db, "PATCH", { end: null, description: "wrong", identity: `2:42:${begin}` })).status, 409);
    const entry = db.sqlite.prepare("SELECT end, description FROM timesheets WHERE id = 42").get();
    assert.equal(entry.end, begin);
    assert.equal(entry.description, "research task");
  } finally { db.sqlite.close(); }
});

test("PATCH rejects source deletion or same-owner identity replacement", async () => {
  for (const replacement of [
    "DELETE FROM timesheets WHERE id = 42",
    "UPDATE timesheets SET begin = '2026-01-02T00:00:00Z' WHERE id = 42",
    "UPDATE timesheets SET task_id = 99 WHERE id = 42",
  ]) {
    const db = database(() => {});
    try {
      assert.equal((await mutation(db, "PATCH", { description: "wrong" }, sqlite => sqlite.exec(replacement))).status, 409);
      const row = db.sqlite.prepare("SELECT description FROM timesheets WHERE id = 42").get();
      if (row) assert.equal(row.description, "research task");
    } finally { db.sqlite.close(); }
  }
});

const taskQuery = "?task=42&owner=2&begin=2026-01-01T00%3A00%3A00.000Z";

test("task metadata and deletion affect all owned segments and preserve another owner's task", async () => {
  const db = database(() => {});
  try {
    db.sqlite.exec("UPDATE timesheets SET task_id = NULL WHERE id = 42");
    db.sqlite.exec("INSERT INTO users (id, username, role, active, token_hash) VALUES (3, 'bob', 'user', 1, 'unused')");
    running(db.sqlite, 2, "2026-01-01T02:00:00Z");
    db.sqlite.exec(`INSERT INTO timesheets (id, user_id, project_id, activity_id, task_id, description, begin)
      VALUES (44, 3, 1, 1, 42, 'other owner', '2026-01-01T03:00:00Z');
      INSERT INTO timesheet_tokens (timesheet_id, user_id, input) VALUES (43, 2, 5), (44, 3, 10)`);
    assert.equal((await mutation(db, "PATCH", { description: "wrong", purpose: "invalid" }, null, taskQuery)).status, 400);
    assert.equal(db.sqlite.prepare("SELECT description FROM timesheets WHERE id = 42").get().description, "research task");
    assert.equal((await mutation(db, "PATCH", { description: "edited", purpose: "support" }, null, taskQuery)).status, 204);
    assert.deepEqual(db.sqlite.prepare("SELECT description, purpose FROM timesheets ORDER BY id").all().map(row => [row.description, row.purpose]),
      [["edited", "support"], ["edited", "support"], ["other owner", null]]);
    assert.equal((await mutation(db, "DELETE", null, null, taskQuery.replace("owner=2", "owner=3"))).status, 409);
    const batch = db.batch.bind(db);
    db.batch = statements => batch([...statements, db.prepare("SELECT json(?)").bind("invalid")]);
    assert.equal((await mutation(db, "DELETE", null, null, taskQuery)).status, 500);
    assert.equal(db.sqlite.prepare("SELECT count(*) AS total FROM timesheet_tokens").get().total, 2);
    assert.equal(db.sqlite.prepare("SELECT count(*) AS total FROM timesheets").get().total, 3);
    db.batch = batch;
    assert.equal((await mutation(db, "DELETE", null, null, taskQuery)).status, 204);
    assert.deepEqual(db.sqlite.prepare("SELECT id FROM timesheets").all().map(row => row.id), [44]);
    assert.deepEqual(db.sqlite.prepare("SELECT timesheet_id FROM timesheet_tokens").all().map(row => row.timesheet_id), [44]);
  } finally { db.sqlite.close(); }
});

test("stale sweep skips IDs reused after selection", async () => {
  const db = database(() => {});
  try {
    db.sqlite.exec("UPDATE timesheets SET end = NULL WHERE id = 42");
    const batch = db.batch.bind(db);
    db.batch = statements => { replaceOwner(db.sqlite); return batch(statements); };
    let sweep;
    await worker.scheduled({}, { DB: db }, { waitUntil(promise) { sweep = promise; } });
    await sweep;
    assertReplacementIntact(db.sqlite);
    assert.equal(db.sqlite.prepare("SELECT end FROM timesheets WHERE id = 42").get().end, null);
  } finally { db.sqlite.close(); }
});

test("stale sweep compares same-day legacy timestamps by time", async t => {
  const db = database(() => {});
  t.after(() => db.sqlite.close());
  t.mock.method(Date, "now", () => Date.parse("2026-01-01T04:00:00Z"));
  db.sqlite.exec(`UPDATE timesheets SET begin = '2026-01-01 03:00:00', end = NULL WHERE id = 42;
    INSERT INTO timesheets (id, user_id, project_id, activity_id, description, begin)
    VALUES (43, 2, 1, 1, 'stale', '2026-01-01 01:00:00');`);
  let sweep;
  await worker.scheduled({}, { DB: db }, { waitUntil(promise) { sweep = promise; } });
  await sweep;
  assert.deepEqual(db.sqlite.prepare("SELECT end FROM timesheets ORDER BY id").all().map(row => row.end), [
    null, "2026-01-01T03:00:00.000Z",
  ]);
});

test("listing includes only legacy starts within the requested time window", async t => {
  const db = database(() => {});
  t.after(() => db.sqlite.close());
  db.sqlite.exec(`UPDATE timesheets SET begin = '2026-01-01 01:00:00' WHERE id = 42;
    INSERT INTO timesheets (id, user_id, project_id, activity_id, description, begin)
    VALUES (43, 2, 1, 1, 'late', '2026-01-01 02:00:00');`);
  const result = await worker.fetch(new Request(
    "https://time-api.example.com/api/timesheets?begin=2026-01-01T01:00:00Z&end=2026-01-01T01:30:00Z",
    { headers: { "X-AUTH-USER": "alice", "X-AUTH-TOKEN": "test-token" } },
  ), { DB: db });
  assert.equal(result.status, 200);
  assert.deepEqual((await result.json()).map(row => row.id), [42]);
});

test("extending a segment checks a concurrent legacy successor before writing any edits", async t => {
  const db = database(() => {});
  t.after(() => db.sqlite.close());
  const batch = db.batch.bind(db);
  db.batch = statements => {
    db.batch = batch;
    db.sqlite.exec(`INSERT INTO timesheets (id, user_id, project_id, activity_id, task_id, description, begin)
      VALUES (43, 2, 1, 1, 42, 'successor', '2026-01-01 02:00:00');`);
    return batch(statements);
  };
  const original = db.sqlite.prepare("SELECT * FROM timesheets WHERE id = 42").get();
  const rejected = await mutation(db, "PATCH", {
    end: "2026-01-01T02:00:00.001Z", description: "must roll back", tokens_by_agent: { alice: { input: 99 } },
  });
  assert.equal(rejected.status, 409);
  assert.deepEqual(db.sqlite.prepare("SELECT * FROM timesheets WHERE id = 42").get(), original);
  assert.equal(db.sqlite.prepare("SELECT COUNT(*) AS total FROM timesheet_tokens").get().total, 0);
  assert.equal((await mutation(db, "PATCH", { end: "2026-01-01T02:00:00Z" })).status, 200);
});

test("oversized streaming JSON returns 413 and cancels without reading the rest", async () => {
  const db = database(() => {});
  let cancelled = false;
  let pulls = 0;
  const stream = new ReadableStream({
    pull(controller) {
      pulls += 1;
      if (pulls > 6) return controller.close();
      controller.enqueue(new Uint8Array(1024 * 1024));
    },
    cancel() { cancelled = true; },
  });
  try {
    const result = await worker.fetch(new Request("https://time-api.example.com/api/timesheets/42", {
      method: "PATCH", headers: { "X-AUTH-USER": "alice", "X-AUTH-TOKEN": "test-token" }, body: stream, duplex: "half",
    }), { DB: db });
    assert.equal(result.status, 413);
    assert.equal(cancelled, true);
    assert.ok(pulls < 7);
  } finally { db.sqlite.close(); }
});

test("lifecycle mutations require the client snapshot before writing", async () => {
  const db = database(() => {});
  try {
    assert.equal((await mutation(db, "PATCH", { end_reason: "done", identity: null })).status, 428);
    assert.equal((await mutation(db, "PATCH", { end_reason: "done", identity: "2:42:2026-01-02T00:00:00.000Z" })).status, 409);
    assert.equal(db.sqlite.prepare("SELECT end_reason FROM timesheets WHERE id = 42").get().end_reason, "paused");
  } finally { db.sqlite.close(); }
});

test("migration-only Assigned Task works and create never reissues a deleted ID", async () => {
  const db = database(() => {});
  const headers = { "X-AUTH-USER": "alice", "X-AUTH-TOKEN": "test-token", "content-type": "application/json" };
  const create = () => worker.fetch(new Request("https://time-api.example.com/api/timesheets", {
    method: "POST", headers, body: JSON.stringify({ project: 1, activity: "Assigned Task", description: "task" }),
  }), { DB: db });
  try {
    const first = await create();
    assert.equal(first.status, 200);
    const entry = await first.json();
    const deleted = await worker.fetch(new Request(
      `https://time-api.example.com/api/timesheets/${entry.id}?identity=2:${entry.id}:${entry.begin}`,
      { method: "DELETE", headers },
    ), { DB: db });
    assert.equal(deleted.status, 204);
    const second = await create();
    assert.equal(second.status, 200);
    assert.ok((await second.json()).id > entry.id);
  } finally { db.sqlite.close(); }
});

test("timesheet pages select overlapping entries before joining all their token rows", async () => {
  const db = database();
  db.sqlite.exec(`
    INSERT INTO users (id, username, role, active, token_hash) VALUES (3, 'other', 'user', 1, 'unused');
    WITH RECURSIVE ids(id) AS (SELECT 100 UNION ALL SELECT id + 1 FROM ids WHERE id < 350)
    INSERT INTO timesheets (id, user_id, project_id, activity_id, task_id, description, begin, end)
    SELECT id, 2, 1, 1, id, 'crosses midnight', '2026-02-01T23:30:00Z', '2026-02-02T00:30:00Z' FROM ids;
    INSERT INTO timesheets (id, user_id, project_id, activity_id, task_id, description, begin, end)
    VALUES (351, 2, 1, 1, 351, 'ends at lower boundary', '2026-02-01T23:30:00Z', '2026-02-02T00:00:00Z'),
           (352, 2, 1, 1, 352, 'starts at upper boundary', '2026-02-03T00:00:00Z', NULL),
           (353, 2, 1, 1, 353, 'zero duration', '2026-02-02T00:00:00Z', '2026-02-02T00:00:00Z'),
           (354, 3, 1, 1, 350, 'unrelated owner', '2026-02-02T00:00:00Z', NULL);
    INSERT INTO timesheet_tokens (timesheet_id, user_id, input) VALUES (349, 2, 1), (349, 3, 2);
  `);
  const list = (params) => worker.fetch(new Request(`https://time-api.example.com/api/timesheets?${params}`, {
    headers: { "X-AUTH-USER": "alice", "X-AUTH-TOKEN": "test-token" },
  }), { DB: db });
  const dates = "overlap_from=2026-02-02T00:00:00Z&overlap_to=2026-02-03T00:00:00Z";
  const first = await list(`after=0&${dates}`).then(res => res.json());
  assert.equal(first.length, 250);
  assert.equal(first[0].id, 100);
  assert.equal(first.at(-1).id, 349);
  assert.equal(first.at(-1).tokens_by_agent.length, 2);
  const second = await list(`after=349&${dates}`).then(res => res.json());
  assert.deepEqual(second.map(row => row.id), [350, 353]);
  const task = await list("after=0&task=42").then(res => res.json());
  assert.deepEqual(task.map(row => row.id), [42]);
  assert.equal((await list("after=-1")).status, 400);
});

test("dashboard views resolve owner-scoped lifecycle outside the overlap window", async () => {
  const db = database(() => {});
  db.sqlite.exec(`
    INSERT INTO users (id, username, role, active, token_hash) VALUES (3, 'bob', 'user', 1, 'unused');
    INSERT INTO timesheets (id, user_id, project_id, activity_id, task_id, description, begin, end, end_reason)
    VALUES (43, 2, 1, 1, 42, 'completed later', '2026-01-02T00:00:00Z', '2026-01-02T01:00:00Z', 'done'),
           (44, 3, 1, 1, 42, 'other owner', '2026-01-03T00:00:00Z', NULL, NULL),
           (45, 2, 1, 1, 45, 'old pause', '2025-01-01T00:00:00Z', '2025-01-01T01:00:00Z', 'paused');
  `);
  const list = async (params) => {
    const request = new Request(`https://time-api.example.com/api/timesheets?after=0&${params}`, {
      headers: { "X-AUTH-USER": "alice", "X-AUTH-TOKEN": "test-token" },
    });
    const response = await worker.fetch(request, { DB: db });
    assert.equal(response.status, 200);
    const rows = await response.json();
    return rows.map(row => row.id);
  };
  const dates = "overlap_from=2026-01-01T00:00:00Z&overlap_to=2026-01-02T00:00:00Z";
  assert.deepEqual(await list(dates), [42]);
  assert.deepEqual(await list(`view=current&${dates}`), [43]);
  assert.deepEqual(await list("view=attention"), [45]);
  assert.deepEqual(await list("view=last-seen"), [43]);
});

test("last-seen uses the owner and begin index without sorting owner history", async () => {
  const db = database();
  try {
    const prepare = db.prepare.bind(db);
    let plan;
    db.prepare = sql => {
      const statement = prepare(sql);
      return { bind(...values) {
        if (sql.includes("ORDER BY julianday(segment.begin) DESC, segment.id DESC LIMIT 1")) {
          plan = db.sqlite.prepare(`EXPLAIN QUERY PLAN ${sql}`).all(...values).map(row => row.detail);
        }
        return statement.bind(...values);
      } };
    };
    const request = new Request("https://time-api.example.com/api/timesheets?after=0&view=last-seen", {
      headers: { "X-AUTH-USER": "alice", "X-AUTH-TOKEN": "test-token" },
    });
    assert.equal((await worker.fetch(request, { DB: db })).status, 200);
    assert.ok(plan.some(step => /SEARCH segment USING (COVERING )?INDEX timesheets_owner_begin\b/.test(step)), plan.join("\n"));
    assert.ok(!plan.some(step => step.includes("TEMP B-TREE FOR") && step.includes("ORDER BY")), plan.join("\n"));
  } finally { db.sqlite.close(); }
});

test("an implicit end after a sweep preserves the estimate and attention status", async () => {
  const db = database();
  try {
    const begin = new Date(Date.now() - 24 * 3_600_000).toISOString();
    db.sqlite.prepare("UPDATE timesheets SET begin = ?, end = NULL, end_reason = NULL").run(begin);
    const jobs = [];
    await worker.scheduled({}, { DB: db }, { waitUntil: job => jobs.push(job) });
    await Promise.all(jobs);
    const swept = db.sqlite.prepare("SELECT end FROM timesheets").get();
    assert.ok(swept.end);
    const identity = `2:42:${begin}`;
    // Rewriting a cron-closed entry is refused rather than silently ignored; repeating "auto" stays idempotent.
    assert.equal((await mutation(db, "PATCH", { end_reason: "done", identity })).status, 409);
    const ended = await mutation(db, "PATCH", { end_reason: "auto", identity });
    assert.equal(ended.status, 200);
    const entry = await ended.json();
    assert.equal(entry.auto_closed, true);
    assert.equal(entry.end_reason, "auto");
    assert.equal(entry.end, swept.end);

    const attention = await worker.fetch(new Request("https://time-api.example.com/api/timesheets?after=0&view=attention", {
      headers: { "X-AUTH-USER": "alice", "X-AUTH-TOKEN": "test-token" },
    }), { DB: db });
    assert.deepEqual((await attention.json()).map(item => item.id), [42]);

    const corrected = await mutation(db, "PATCH", { end_reason: "done", end: new Date().toISOString(), identity });
    assert.equal(corrected.status, 200);
    const correctedEntry = await corrected.json();
    assert.equal(correctedEntry.auto_closed, false);
    assert.equal(correctedEntry.end_reason, "done");
  } finally { db.sqlite.close(); }
});

test("limited history picks newest starts and validates pagination parameters", async () => {
  const db = database();
  try {
    db.sqlite.exec(`INSERT INTO timesheets (id, user_id, project_id, activity_id, repo, description, begin)
      VALUES (51, 2, 1, 1, 'recent', 'task', '2026-02-01T02:00:00Z'),
             (52, 2, 1, 1, 'recent', 'task', '2026-02-01T02:00:00Z'),
             (53, 2, 1, 1, 'recent', 'task', '2026-02-01T01:00:00Z');`);
    const list = query => worker.fetch(new Request(`https://time-api.example.com/api/timesheets?${query}`, {
      headers: { "X-AUTH-USER": "alice", "X-AUTH-TOKEN": "test-token" },
    }), { DB: db });
    const latest = await list("repo=recent&limit=1");
    assert.equal(latest.status, 200);
    assert.deepEqual((await latest.json()).map(item => item.id), [52]);
    for (const query of ["task=1", "view=attention", "limit=0", "limit=251", "limit=1&after=0"]) {
      assert.equal((await list(query)).status, 400);
    }
  } finally { db.sqlite.close(); }
});

test("stale project and favorite IDs cannot delete replacements", async () => {
  const db = database();
  try {
    db.sqlite.exec("UPDATE users SET role = 'admin' WHERE id = 2");
    const headers = { "X-AUTH-USER": "alice", "X-AUTH-TOKEN": "test-token", "content-type": "application/json" };
    const request = (path, method, body) => {
      const options = { method, headers };
      if (body) options.body = JSON.stringify(body);
      return worker.fetch(new Request(`https://time-api.example.com/api/${path}`, options), { DB: db });
    };
    for (const [resource, first, second] of [
      ["projects", { name: "old" }, { name: "new" }],
      ["recommended-tasks", { project: "etc", description: "old" }, { project: "etc", description: "new" }],
    ]) {
      const original = await request(resource, "POST", first);
      assert.equal(original.status, 200);
      const id = (await original.json()).id;
      const stale = `${resource}/${id}`;
      assert.equal((await request(stale, "DELETE")).status, 204);
      const replacement = await request(resource, "POST", second);
      assert.equal(replacement.status, 200);
      assert.ok((await replacement.json()).id > id);
      assert.equal((await request(stale, "DELETE")).status, 404);
    }
  } finally { db.sqlite.close(); }
});

test("a late done end on an auto-closed entry keeps its tokens and repo with a warning", async () => {
  const db = database();
  try {
    const begin = new Date(Date.now() - 24 * 3_600_000).toISOString();
    db.sqlite.prepare("UPDATE timesheets SET begin = ?, end = NULL, end_reason = NULL").run(begin);
    const jobs = [];
    await worker.scheduled({}, { DB: db }, { waitUntil: job => jobs.push(job) });
    await Promise.all(jobs);
    const swept = db.sqlite.prepare("SELECT end FROM timesheets").get();
    const res = await mutation(db, "PATCH", { end_reason: "done", repo: "r", tokens_by_agent: { alice: { input: 5 } }, identity: `2:42:${begin}` });
    assert.equal(res.status, 200);
    const entry = await res.json();
    assert.match(entry.warning, /auto-closed/);
    assert.deepEqual([entry.tokens_input, entry.repo, entry.end_reason, entry.auto_closed, entry.end], [5, "r", "auto", true, swept.end]);
  } finally { db.sqlite.close(); }
});

test("scheduled closes another user's stale entry, keeps a fresh one, and swallows sweep failures", async () => {
  const db = database();
  try {
    db.sqlite.exec(`INSERT INTO users (id, username, role, active, token_hash) VALUES (3, 'bob', 'user', 1, 'x');
      INSERT INTO timesheets (id, user_id, project_id, activity_id, description, begin) VALUES (50, 3, 1, 1, 'old', '2026-01-01T00:00:00Z');`);
    db.sqlite.prepare("INSERT INTO timesheets (id, user_id, project_id, activity_id, description, begin) VALUES (51, 3, 1, 1, 'new', ?)").run(new Date().toISOString());
    const jobs = [];
    await worker.scheduled({}, { DB: db }, { waitUntil: job => jobs.push(job) });
    await Promise.all(jobs);
    const row = id => db.sqlite.prepare("SELECT end, end_reason FROM timesheets WHERE id = ?").get(id);
    assert.equal(row(50).end_reason, "auto");
    assert.equal(row(51).end, null);
    const errors = [];
    const original = console.error;
    console.error = message => errors.push(message);
    try {
      const failing = [];
      await worker.scheduled({}, { DB: { prepare() { throw new Error("boom"); } } }, { waitUntil: job => failing.push(job) });
      await Promise.all(failing);
    } finally { console.error = original; }
    assert.match(errors.join(), /sweep failed/);
  } finally { db.sqlite.close(); }
});

test("sweep closes a heartbeated entry at last_seen, adding no unworked time", async () => {
  const db = database();
  try {
    const begin = new Date(Date.now() - 48 * 3_600_000).toISOString();
    const seen = new Date(Date.now() - 3 * 3_600_000).toISOString();
    db.sqlite.prepare("UPDATE timesheets SET begin = ?, end = NULL, end_reason = NULL, last_seen = ?").run(begin, seen);
    const jobs = [];
    await worker.scheduled({}, { DB: db, TIMETRACKER_STALE_HOURS: "2" }, { waitUntil: job => jobs.push(job) });
    await Promise.all(jobs);
    assert.equal(db.sqlite.prepare("SELECT end FROM timesheets").get().end, seen);
    db.sqlite.prepare("UPDATE timesheets SET end = NULL, end_reason = NULL, auto_closed = 0, last_seen = ?").run(new Date().toISOString());
    await worker.scheduled({}, { DB: db, TIMETRACKER_STALE_HOURS: "2" }, { waitUntil: job => jobs.push(job) });
    await Promise.all(jobs);
    assert.equal(db.sqlite.prepare("SELECT end FROM timesheets").get().end, null);
  } finally { db.sqlite.close(); }
});

test("a crashed entry's report-visible duration stops at its last heartbeat", async () => {
  const db = database();
  try {
    const begin = new Date(Date.now() - 48 * 3_600_000);
    const seen = new Date(begin.getTime() + 3_600_000);
    db.sqlite.prepare("UPDATE timesheets SET begin = ?, end = NULL, end_reason = NULL, last_seen = ?").run(begin.toISOString(), seen.toISOString());
    const jobs = [];
    await worker.scheduled({}, { DB: db, TIMETRACKER_STALE_HOURS: "8" }, { waitUntil: job => jobs.push(job) });
    await Promise.all(jobs);
    const row = db.sqlite.prepare("SELECT begin, end, auto_closed FROM timesheets").get();
    assert.equal(Date.parse(row.end) - Date.parse(row.begin), 3_600_000);
    assert.equal(row.auto_closed, 1);
  } finally { db.sqlite.close(); }
});

test("heartbeat on an expired lease sweeps the entry and returns 409", async () => {
  const db = database();
  try {
    const seen = new Date(Date.now() - 9 * 3_600_000).toISOString();
    db.sqlite.prepare("UPDATE timesheets SET end = NULL, end_reason = NULL, last_seen = ?").run(seen);
    const res = await worker.fetch(new Request("https://time-api.example.com/api/timesheets/42/heartbeat", { method: "POST", headers: { "X-AUTH-USER": "alice", "X-AUTH-TOKEN": "test-token" } }), { DB: db });
    assert.equal(res.status, 409);
    const row = db.sqlite.prepare("SELECT end, end_reason FROM timesheets").get();
    assert.deepEqual([row.end, row.end_reason], [seen, "auto"]);
  } finally { db.sqlite.close(); }
});

test("reopen honors the lease, not begin", async () => {
  const db = database();
  try {
    const begin = new Date(Date.now() - 24 * 3_600_000).toISOString();
    const seen = new Date(Date.now() - 60_000).toISOString();
    db.sqlite.prepare("UPDATE timesheets SET begin = ?, end = ?, end_reason = 'paused', last_seen = ?").run(begin, seen, seen);
    const reopened = await mutation(db, "PATCH", { end: null, identity: `2:42:${begin}` });
    assert.equal(reopened.status, 200);
  } finally { db.sqlite.close(); }
});
