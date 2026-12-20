import type { SubtitleOptions } from "../types";
import { AdminHint } from "./ui";

const relayHint = "Subtitles need the Cast media relay. Ask an administrator to set it up.";

/** Subtitle language for a Flixtor cast; "Off" is the empty value and means null. */
export default function SubtitlePicker({ value, onChange, options, loading, error, disabled }: {
  value: string | null;
  onChange: (label: string | null) => void;
  options?: SubtitleOptions;
  loading: boolean;
  error?: string;
  disabled?: boolean;
}) {
  const choices = options?.choices ?? [];
  const relayOff = !!options && !options.available;
  const none = !!options && options.available && choices.length === 0;
  return (
    <div className="subtitle-picker">
      <label>Subtitles
        <select value={value ?? ""} disabled={disabled || relayOff}
          onChange={event => onChange(event.target.value || null)}>
          <option value="">Off</option>
          {choices.map(choice => <option key={choice.label} value={choice.label}>{choice.label}</option>)}
        </select>
      </label>
      {loading && <p className="hint">Loading subtitles…</p>}
      {!loading && error && <p className="hint">Subtitles couldn't be loaded. Casting without them is still possible.</p>}
      {relayOff && <p className="hint"><AdminHint viewer={relayHint}>{relayHint}</AdminHint></p>}
      {none && <p className="hint">No subtitles from Flixtor</p>}
    </div>
  );
}
