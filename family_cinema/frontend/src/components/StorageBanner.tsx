import type { Storage } from "../types";
import { Link } from "react-router-dom";
import { AdminHint, Icon, bytes } from "./ui";
export default function StorageBanner({ storage }: { storage: Storage }) {
  if (storage.unavailable)
    return (
      <div className="storage warning">
        <Icon name="warning" />
        <div>
          <strong>Storage unavailable</strong>
          <small><AdminHint viewer="Library storage is offline. Ask a household admin to check it.">
            Check the selected media root in <Link to="/settings">Settings</Link>.</AdminHint></small>
        </div>
      </div>
    );
  const used = Math.max(0, storage.total - storage.free);
  const percent = storage.total
    ? Math.round((100 * used) / storage.total)
    : null;
  return (
    <div className="storage-bar">
      <div className="storage">
        <Icon name="disk" />
        <div>
          <div className="split">
            <strong>Storage</strong>
            <strong>
              {percent === null ? "Unknown capacity" : percent + "% used"}
            </strong>
          </div>
          <progress
            aria-label="Disk space used"
            max={100}
            value={percent ?? undefined}
          />
          <small>
            {bytes(used)} of {bytes(storage.total)} · {bytes(storage.managed)}{" "}
            in library
          </small>
        </div>
      </div>
      {storage.warning && (
        <div className="storage warning">
          <Icon name="warning" />
          <div>
            <strong>Low storage</strong>
            <small>{bytes(storage.free)} remaining</small>
          </div>
        </div>
      )}
    </div>
  );
}
