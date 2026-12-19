import type { SpeechSessionDetail } from "@/lib/api";
import { formatMs } from "@/lib/utils";

// Every code the server may store (wyoming_server.STOP_CODES; src/test/logs-page.test.tsx keeps them in step).
const STOPPED: Record<string, string> = {
  timeout: "the connection was idle too long, or open too long",
  malformed_event: "the client sent an event that breaks the Wyoming format",
  stopped: "the connection ended",
  bad_audio_format: "the client's audio format was not usable",
  no_model: "no voice was available to the account the service acts as",
  refused: "the account the service acts as was refused",
  routing_error: "no rule could route a sentence",
  session_too_long: "the reply was longer than the emulation's limits",
  quota_exceeded: "a quota ran out",
  not_permitted: "the identity was no longer allowed",
  upstream_error: "a server failed",
  format_changed: "a sentence came back in an audio format that could not be converted",
  audio_too_long: "a sentence's audio was too long",
  unsupported_audio: "a server answered audio other than WAV",
  internal_error: "RMT failed (see its log)",
  access_removed: "the client's address was removed from the allow-list",
  shutting_down: "the emulation was stopped (switched off, or RMT shutting down)",
};

const formatOf = (f: { rate: number; width: number; channels: number }) => `${f.rate / 1000} kHz · ${f.width * 8}-bit · ${f.channels === 1 ? "mono" : `${f.channels} ch`}`;

/** A streamed-speech session (Wyoming): one logged request, one row per sentence. Never any text. */
export function SpeechSessionTable({ detail }: { detail: SpeechSessionDetail }) {
  return (
    <div className="grid gap-2 text-xs">
      <p className="text-muted-foreground">
        Streamed speech: {detail.count} {detail.count === 1 ? "sentence" : "sentences"}, counted as one request
        {detail.failures ? `, ${detail.failures} failed` : ""}
        {detail.stopped ? `; stopped early because ${STOPPED[detail.stopped] ?? detail.stopped}` : ""}.
      </p>
      <table className="w-full max-w-3xl text-left" aria-label="Sentences of this reply">
        <thead className="text-muted-foreground">
          <tr>
            <th className="py-1 pr-3 font-medium">#</th>
            <th className="py-1 pr-3 font-medium">Server</th>
            <th className="py-1 pr-3 font-medium">Status</th>
            <th className="py-1 pr-3 font-medium">Same server</th>
            <th className="py-1 pr-3 text-right font-medium">First byte</th>
            <th className="py-1 pr-3 text-right font-medium">Duration</th>
            <th className="py-1 pr-3 text-right font-medium">Characters</th>
            <th className="py-1 font-medium">Audio</th>
          </tr>
        </thead>
        <tbody>
          {detail.segments.map((s, index) => (
            <tr key={index} className="border-t border-border" data-testid="session-segment">
              <td className="py-1 pr-3 font-mono">{index + 1}</td>
              <td className="py-1 pr-3">
                {s.backend ?? "—"}
                {s.fallback ? " (fallback)" : ""}
              </td>
              <td className={s.status >= 400 ? "py-1 pr-3 text-red-500 dark:text-red-400" : "py-1 pr-3"}>{s.status}</td>
              <td className="py-1 pr-3">{s.affinity === "hit" ? "yes" : s.affinity === "miss" ? "no, it failed over" : "—"}</td>
              <td className="py-1 pr-3 text-right font-mono">{s.ttft_ms != null ? formatMs(s.ttft_ms) : "—"}</td>
              <td className="py-1 pr-3 text-right font-mono">{s.duration_ms != null ? formatMs(s.duration_ms) : "—"}</td>
              <td className="py-1 pr-3 text-right font-mono">{s.chars ?? "—"}</td>
              <td className="py-1">{s.converted ? `converted ${formatOf(s.converted.from)} ➔ ${formatOf(s.converted.to)}` : s.audio_bytes != null ? `${Math.round(s.audio_bytes / 1024)} KB` : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
