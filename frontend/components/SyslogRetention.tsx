"use client";

import { type FormEvent, useState } from "react";

import { Alert, Button, Card, Field, TextInput } from "@/components/ui";
import { api, message, useResource } from "@/lib/api";
import { useAuth } from "@/lib/auth";

export function SyslogRetentionCard() {
  const { can } = useAuth();
  const manage = can("archive.manage");
  const status = useResource<{ keep_days: number }>("/syslog/status");
  const [typed, setTyped] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const current = status.data?.keep_days;
  const value = typed ?? String(current ?? "");
  const days = Number(value);
  const valid = /^\d+$/.test(value) && days >= 1 && days <= 3650;

  async function save(e: FormEvent) {
    e.preventDefault();
    if (current && days < current && !window.confirm(`Delete the syslog messages older than ${days} day(s)? This cannot be undone.`))
      return;
    setError(null);
    setSaved(false);
    const r = await api("/syslog/settings", { method: "PUT", body: { keep_days: days } });
    if (!r.ok) return setError(message(r.code));
    setSaved(true);
    status.reload();
  }

  return (
    <Card title="Syslog retention">
      <form onSubmit={(e) => void save(e)} className="flex flex-wrap items-end gap-3">
        <div className="w-56">
          <Field label="Keep the messages for (days)" hint="Older messages are deleted.">
            <TextInput
              type="number"
              min={1}
              max={3650}
              value={value}
              disabled={!manage}
              onChange={(e) => {
                setTyped(e.target.value);
                setSaved(false);
              }}
            />
          </Field>
        </div>
        {manage && (
          <Button type="submit" variant="primary" disabled={!valid || days === current}>
            Save
          </Button>
        )}
      </form>
      {(error ?? status.error) && <Alert>{error ?? status.error}</Alert>}
      {saved && <p className="mt-2 text-xs text-fg-secondary">Saved. The receiver applies it within a minute.</p>}
    </Card>
  );
}
