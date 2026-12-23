"use client";

import { useState } from "react";

import { TextInput } from "@/components/ui";
import { useResource } from "@/lib/api";

const VALID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/;

/** Tags of a host: click the ones that already exist, or type a new one. */
export function TagPicker({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const { data } = useResource<{ name: string }[]>("/tags");
  const [draft, setDraft] = useState("");
  const [invalid, setInvalid] = useState<string | null>(null);
  const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();
  const known = (data ?? []).map((t) => t.name);
  const all = [...known, ...value.filter((v) => !known.some((k) => same(k, v)))];
  const needle = draft.trim().toLowerCase();

  function add() {
    const typed = draft.split(",").map((t) => t.trim()).filter(Boolean);
    const bad = typed.find((t) => !VALID.test(t));
    if (bad) return setInvalid(bad);
    const next = [...value];
    // an existing tag keeps its spelling: "Web" typed where "web" exists is "web"
    for (const t of typed) if (!next.some((v) => same(v, t))) next.push(known.find((k) => same(k, t)) ?? t);
    onChange(next);
    setDraft("");
    setInvalid(null);
  }

  return (
    <div className="space-y-1">
      <span className="text-xs font-medium text-fg-secondary">Tags</span>
      {all.length > 0 && (
        <div className="flex max-h-24 flex-wrap gap-1 overflow-y-auto">
          {all
            .filter((t) => value.some((v) => same(v, t)) || t.toLowerCase().includes(needle))
            .map((t) => {
              const on = value.some((v) => same(v, t));
              return (
                <button
                  key={t}
                  type="button"
                  aria-pressed={on}
                  onClick={() => onChange(on ? value.filter((v) => !same(v, t)) : [...value, t])}
                  className={`rounded border px-1.5 py-0.5 font-mono text-[11px] ${on ? "border-primary bg-primary/15 text-primary" : "border-line text-fg-secondary hover:border-line-strong"}`}
                >
                  #{t}
                </button>
              );
            })}
        </div>
      )}
      <TextInput
        value={draft}
        aria-label="New tag"
        placeholder="New tag, then Enter"
        onChange={(e) => {
          setDraft(e.target.value);
          setInvalid(null);
        }}
        onBlur={add}
        onKeyDown={(e) => {
          if (e.key !== "Enter" && e.key !== ",") return;
          if (e.key === "Enter" && !draft.trim()) return; // Enter on the empty field saves the form
          e.preventDefault();
          add();
        }}
        className="font-mono"
      />
      <span className={`block text-[11px] ${invalid ? "text-danger" : "text-fg-muted"}`}>
        {invalid
          ? `“${invalid}” is not a valid tag: letters, digits and . _ : - (no spaces).`
          : "Click to add or remove an existing tag. Typing also filters the list."}
      </span>
    </div>
  );
}
