import { useState } from "react";
import { useResource } from "../api/useResource";
import { errorText, send } from "../api/client";
import { type Receiver, type ReceiverSelection, type CastSession } from "../types";
import { Icon, Loading, Notice, human, time } from "./ui";

type Choice = string | null;

/** Custom handler for mockable tests */
export interface CustomHandler<T> {
  (path: string): T | null;
}

/** Cast selector for selecting and monitoring playback devices */
export function useCastSelector<T = void>(
  preferred?: ReceiverSelection | null,
  custom?: CustomHandler<string>,
) {
  const receivers = useResource<Receiver[]>("receivers", 30000, 0, custom);
  const [choice, setChoice] = useState<Choice>(preferred?.registry_id ?? null);

  return {
    receivers,
    selected: choice,
    setChoice,
  };
}

export type CastSelector = ReturnType<typeof useCastSelector>;

/** UI component for selecting a TV receiver for playback */
export function CastSelector({ cast }: { cast: CastSelector }) {
  return (
    <>
      <label>
        Select a device
        <select
          value={cast.selected ?? ""}
          onChange={(e) => cast.setChoice(e.target.value)}
        >
          <option value="">Choose a device</option>
          {cast.receivers.data?.map((r) => (
            <option key={r.registry_id} value={r.registry_id}>
              {r.name} ·{" "}
              {cast.receivers.error ? "last known " + r.state : r.state}
              {cast.selected === r.registry_id && (
                <span className="highlighted">(preferred)</span>
              )}
            </option>
          ))}
        </select>
      </label>
      {cast.receivers.loading && <Loading label="Finding receivers…" />}
      <Notice message={cast.receivers.error} retry={cast.receivers.reload} />
      {!cast.receivers.data?.length && (
        <p className="hint">No devices found.</p>
      )}
    </>
  );
}
