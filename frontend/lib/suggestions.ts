/** Suggested checks arranged as group → row (one disk, one service) → single check. */
import type { Suggestion } from "./monitoring.ts";

export type SuggestionItem = { label: string; s: Suggestion };
export type SuggestionRow = { label: string; items: SuggestionItem[] };
export type SuggestionGroup = { title: string; rows: SuggestionRow[] };

function place(s: Suggestion): [group: string, row: string, label: string] {
  const { kind, name, params } = s.check;
  const mount = (params.labels as Record<string, string> | undefined)?.mount;
  if (kind === "metric" && mount) return ["Disks", mount, params.metric === "mount.up" ? "mounted" : "usage"];
  if (kind === "port") {
    // the check is named "Port 22 (sshd)": one row per process
    const owner = /\((.*)\)$/.exec(name)?.[1] ?? "?";
    return ["Ports", owner === "?" ? "unknown process" : owner, String(params.port)];
  }
  return ["System", "", name];
}

export function groupSuggestions(list: Suggestion[]): SuggestionGroup[] {
  const groups = new Map<string, Map<string, SuggestionItem[]>>(["System", "Disks", "Ports"].map((t) => [t, new Map()]));
  for (const s of list) {
    const [group, row, label] = place(s);
    const rows = groups.get(group)!;
    rows.set(row, [...(rows.get(row) ?? []), { label, s }]);
  }
  return [...groups]
    .filter(([, rows]) => rows.size > 0)
    .map(([title, rows]) => ({ title, rows: [...rows].map(([label, items]) => ({ label, items })) }));
}
