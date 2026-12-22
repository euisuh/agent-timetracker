import assert from "node:assert/strict";
import { test } from "node:test";
import { refreshAccessJwks } from "./index.js";

test("repeated JWKS failures cannot extend the last successful refresh", async () => {
  const fetcher = async () => { throw new Error("offline"); };
  let cached = await refreshAccessJwks("test", async () => ({ json: async () => ({ keys: [{ kid: "old" }] }) }), null, 0);
  for (const now of [300_000, 600_000, 899_999]) {
    cached = await refreshAccessJwks("test", fetcher, cached, now);
    assert.equal(cached.lastSuccess, 0);
    assert.equal(cached.value.keys[0].kid, "old");
  }
  assert.equal((await refreshAccessJwks("test", fetcher, cached, 900_000)).value, null);
});
