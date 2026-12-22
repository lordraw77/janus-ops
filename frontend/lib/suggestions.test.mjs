import assert from "node:assert/strict";
import test from "node:test";

import { groupSuggestions } from "./suggestions.ts";

const s = (name, kind, params = {}) => ({ reason: "", check: { name, kind, params } });
const shape = (list) =>
  groupSuggestions(list).map((g) => [g.title, g.rows.map((r) => [r.label, r.items.map((i) => i.label)])]);

test("disks group by mount and ports by process", () => {
  const list = [
    s("CPU", "metric", { metric: "cpu.usage_pct" }),
    s("File system /data", "metric", { metric: "fs.used_pct", labels: { mount: "/data" } }),
    s("Volume /data mounted", "metric", { metric: "mount.up", labels: { mount: "/data" } }),
    s("Port 6800 (ceph-osd)", "port", { port: 6800 }),
    s("Port 22 (sshd)", "port", { port: 22 }),
    s("Port 6801 (ceph-osd)", "port", { port: 6801 }),
    s("Port 9000 (?)", "port", { port: 9000 }),
    s("SSH reachable", "tcp", { port: 22 }),
  ];
  assert.deepEqual(shape(list), [
    ["System", [["", ["CPU", "SSH reachable"]]]],
    ["Disks", [["/data", ["usage", "mounted"]]]],
    ["Ports", [["ceph-osd", ["6800", "6801"]], ["sshd", ["22"]], ["unknown process", ["9000"]]]],
  ]);
});

test("empty groups are left out", () => {
  assert.deepEqual(groupSuggestions([]), []);
});
