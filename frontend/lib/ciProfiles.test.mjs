import assert from "node:assert/strict";
import test from "node:test";

import { customJson, emptyBlocks, enabledBlocks, familyOfImage, parseCustomJson } from "./ciProfiles.ts";

test("the family is guessed from the image name", () => {
  assert.equal(familyOfImage("Rocky-10-GenericCloud-Base.latest.x86_64.qcow2"), "rhel");
  assert.equal(familyOfImage("CentOS-Stream-GenericCloud-10-latest.x86_64.qcow2"), "rhel");
  assert.equal(familyOfImage("ubuntu-26.04-server-cloudimg-amd64.qcow2"), "debian");
  assert.equal(familyOfImage("debian-12-genericcloud-amd64.qcow2"), "debian");
});

test("enabledBlocks lists what is on, in the order of the editor", () => {
  const b = emptyBlocks();
  assert.deepEqual(enabledBlocks(b), []);
  b.proxy.enabled = true;
  b.guest_agent.enabled = true;
  b.sudo.enabled = true;
  assert.deepEqual(enabledBlocks(b), ["sudo", "guest_agent", "proxy"]);
});

test("the custom block goes to JSON text and back", () => {
  const c = { enabled: true, write_files: [{ path: "/etc/motd", content: "hi" }], runcmd: [], extra: { packages: ["htop"] } };
  const text = customJson(c);
  assert.deepEqual(parseCustomJson(text), { write_files: c.write_files, extra: c.extra });
  assert.equal(customJson({ enabled: false, write_files: [], runcmd: [], extra: {} }), "");
  assert.deepEqual(parseCustomJson(""), { write_files: [], extra: {} });
});

test("JSON that is not an object is refused", () => {
  assert.equal(parseCustomJson("[1]"), null);
  assert.equal(parseCustomJson("{oops"), null);
  assert.equal(parseCustomJson('{"write_files": 3}'), null);
});
