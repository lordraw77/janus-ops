import assert from "node:assert/strict";
import test from "node:test";

import { parseMib, recommendNode } from "./proxmox.ts";

test("memory sizes are converted to MiB, a bare number is GB", () => {
  assert.equal(parseMib("1gb"), 1024);
  assert.equal(parseMib("16 GB"), 16384);
  assert.equal(parseMib("512mb"), 512);
  assert.equal(parseMib("1,5g"), 1536);
  assert.equal(parseMib("8"), 8192);
  assert.equal(parseMib("lots"), null);
  assert.equal(parseMib("4 parsec"), null);
  assert.equal(parseMib(""), null);
});

const GiB = 1024 ** 3;
const node = (name, status, mem, cpu, maxmem = 64 * GiB) => ({ node: name, status, mem: mem * GiB, maxmem, cpu });

test("the recommended node is the least loaded one that fits the VM", () => {
  const nodes = [node("a", "online", 40, 0.5), node("b", "online", 10, 0.2), node("c", "online", 5, 0.9)];
  assert.equal(recommendNode(nodes, 4096), "b");
});

test("offline nodes and nodes without room are skipped", () => {
  const nodes = [node("a", "offline", 1, 0), node("b", "online", 60, 0.1), node("c", "online", 30, 0.8)];
  assert.equal(recommendNode(nodes, 8192), "c");
  assert.equal(recommendNode(nodes, 64 * 1024), null);
  assert.equal(recommendNode([], 1024), null);
});

test("without a valid size the node is chosen on load alone", () => {
  assert.equal(recommendNode([node("a", "online", 30, 0.1), node("b", "online", 10, 0.1)], null), "b");
});
