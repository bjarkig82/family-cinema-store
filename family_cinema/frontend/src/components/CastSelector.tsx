import { Loading, Notice } from "./ui";

export interface CastSelectorProps {
  label: string;
  devices: readonly { registry_id: string; name: string; state: string; detail?: string }[];
  value: string;
  onChange: (registryId: string) => void;
  preferredId?: string;
  error?: string;
  reload?: () => void;
  loading?: boolean;
  emptyMessage?: string;
}

const offline = new Set(["unknown", "unavailable", "disconnected", "standby"]);

export function isSelectableCastDevice(state: string) {
  return !offline.has(state);
}

const stateNames: Record<string, string> = {
  idle: "Ready",
  on: "Ready",
  off: "Off (turns on to play)",
  playing: "Playing now",
  paused: "Paused",
  buffering: "Loading",
  standby: "Asleep",
  unknown: "Offline",
  unavailable: "Offline",
  disconnected: "Offline",
};

/** Home Assistant player states in household words. */
export function deviceState(state: string) {
  return stateNames[state] ?? state.replaceAll("_", " ");
}

export function CastSelector({
  label, devices, value, onChange, preferredId, error, reload, loading,
  emptyMessage = "No playback devices found.",
}: CastSelectorProps) {
  if (error) return <Notice message={error} retry={reload} />;
  if (loading) return <Loading label="Finding playback devices." />;
  if (!devices.length) return <p className="hint">{emptyMessage}</p>;
  return (
    <label>
      {label}
      <select value={value} onChange={event => {
        const next = event.currentTarget.value;
        if (!next || devices.some(r => r.registry_id === next && isSelectableCastDevice(r.state)))
          onChange(next);
      }}>
        <option value="">Choose a device</option>
        {devices.map(r => (
          <option key={r.registry_id} value={r.registry_id} disabled={!isSelectableCastDevice(r.state)}>
            {[r.name, r.detail, deviceState(r.state)].filter(Boolean).join(" - ")}{r.registry_id === preferredId ? " (preferred)" : ""}
          </option>
        ))}
      </select>
    </label>
  );
}
