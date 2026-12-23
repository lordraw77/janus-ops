"use client";

const FORMATS = [
  { id: "txt", label: "Text (.txt)" },
  { id: "json", label: "JSON (.json)" },
  { id: "cast", label: "asciicast (.cast)" },
] as const;

/** A native menu: it is not clipped by the scrolling tables it sits in. */
export function RecordingDownload({ sessionId }: { sessionId: string }) {
  return (
    <select
      value=""
      aria-label="Download the recording"
      onChange={(e) => {
        const a = document.createElement("a");
        a.href = `/api/v1/terminal/sessions/${sessionId}/recording?download=true&format=${e.target.value}`;
        a.download = "";
        a.click();
      }}
      className="rounded-md border border-line bg-elevated px-2 py-1 text-xs font-semibold hover:border-line-strong"
    >
      <option value="" disabled>
        Download…
      </option>
      {FORMATS.map((f) => (
        <option key={f.id} value={f.id}>
          {f.label}
        </option>
      ))}
    </select>
  );
}
