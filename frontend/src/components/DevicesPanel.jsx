import { useCallback, useEffect, useState } from "react";
import { deleteDevice, errorMessage, fetchDevices } from "../lib/api";
import { Card, Pill } from "./ui";

/**
 * Admin → Devices & access.
 *
 * Deployment accountability: when this software is handed to another
 * investigator or another office, this is where an administrator sees which
 * systems it actually ran on, when, and how much work each did.
 *
 * The panel states its own limits rather than leaving the reader to assume an
 * IP is a person — that note comes from the backend so the API and the UI
 * cannot drift apart on it.
 */
export default function DevicesPanel({ onError }) {
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(null);

  const load = useCallback(async () => {
    try {
      setData(await fetchDevices());
    } catch (err) {
      onError?.(errorMessage(err, "Could not load the device list."));
    }
  }, [onError]);

  useEffect(() => {
    // Fetching the server-owned device list is this effect's synchronization.
    // oxlint-disable-next-line react/set-state-in-effect
    load();
  }, [load]);

  const remove = async (device) => {
    setBusy(device.id);
    try {
      await deleteDevice(device.id);
      await load();
    } catch (err) {
      onError?.(errorMessage(err, "Could not remove that device record."));
    } finally {
      setBusy(null);
    }
  };

  if (!data) return <p className="text-sm text-slate-500">Loading…</p>;

  const { devices = [], totals = {}, note, tracking_enabled: tracking } = data;

  return (
    <div className="space-y-5">
      {!tracking && (
        <p className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-3 text-sm text-amber-200/90">
          Device tracking is switched off (<code>TRACK_DEVICE_ACCESS=false</code>). Nothing new is
          being recorded; any rows below are historical.
        </p>
      )}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {[
          ["Devices seen", totals.devices],
          ["Remote devices", totals.remote_devices],
          ["Total sign-ins", totals.logins],
          ["Cases analyzed", totals.cases],
        ].map(([label, value]) => (
          <div key={label} className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
            <p className="text-xl font-bold text-slate-100">{value ?? 0}</p>
            <p className="text-xs text-slate-500">{label}</p>
          </div>
        ))}
      </div>

      <Card title="Systems this software has been used from">
        {devices.length === 0 ? (
          <p className="text-sm text-slate-400">
            No device has signed in yet. A row appears on the first sign-in.
          </p>
        ) : (
          <div className="overflow-x-auto rounded-xl border border-slate-800/80 bg-slate-950/40">
            <table className="w-full min-w-[900px] text-left text-sm">
              <thead>
                <tr className="border-b border-slate-800 bg-slate-900/60 text-xs font-semibold uppercase tracking-wider text-slate-400">
                  <th className="px-4 py-3">IP address</th>
                  <th className="px-4 py-3">System</th>
                  <th className="px-4 py-3">Users</th>
                  <th className="w-44 px-4 py-3">First seen</th>
                  <th className="w-44 px-4 py-3">Last seen</th>
                  <th className="w-28 px-4 py-3 text-right">Activity</th>
                  <th className="w-16 px-4 py-3"></th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {devices.map((d) => (
                  <tr key={d.id} className="transition-colors hover:bg-slate-800/30">
                    <td className="px-4 py-3">
                      <span className="font-mono text-slate-200">{d.ip_address}</span>
                      <div className="mt-1 flex flex-wrap gap-1">
                        <Pill tone={d.is_local ? "neutral" : "warning"}>
                          {d.is_local ? "Local network" : "Remote"}
                        </Pill>
                      </div>
                      {d.hostname && (
                        <p className="mt-1 truncate text-[11px] text-slate-500" title={d.hostname}>
                          {d.hostname}
                        </p>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <p className="text-slate-200">
                        {d.browser || "Unknown browser"}
                        {d.operating_system ? ` · ${d.operating_system}` : ""}
                      </p>
                      <p className="text-[11px] text-slate-500">{d.device_type}</p>
                      {/* The raw string is the only unambiguous record; the
                          columns above are best-effort labels from it. */}
                      <p
                        className="mt-0.5 line-clamp-1 font-mono text-[10px] text-slate-600"
                        title={d.user_agent}
                      >
                        {d.user_agent}
                      </p>
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex flex-wrap gap-1">
                        {d.usernames.length ? (
                          d.usernames.map((u) => (
                            <span
                              key={u}
                              className="rounded-full border border-slate-700 bg-slate-800/60 px-2 py-0.5 text-[11px] text-slate-300"
                            >
                              {u}
                            </span>
                          ))
                        ) : (
                          <span className="text-xs text-slate-600">—</span>
                        )}
                      </div>
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-slate-400">
                      {fmt(d.first_seen_at)}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-slate-300">
                      {fmt(d.last_seen_at)}
                    </td>
                    <td className="px-4 py-3 text-right text-xs">
                      <span className="text-slate-300">{d.login_count}</span>
                      <span className="text-slate-600"> sign-ins</span>
                      <br />
                      <span className="text-slate-300">{d.case_count}</span>
                      <span className="text-slate-600"> cases</span>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <button
                        type="button"
                        disabled={busy === d.id}
                        onClick={() => remove(d)}
                        title="Remove this row. The audit log keeps its own record of every event."
                        className="rounded-lg border border-slate-800 px-2 py-1 text-xs text-slate-500 transition-colors hover:border-rose-500/40 hover:text-rose-400 disabled:opacity-40"
                      >
                        {busy === d.id ? "…" : "Remove"}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {note && (
          <p className="mt-4 flex items-start gap-2.5 rounded-xl border border-sky-900/40 bg-sky-950/20 p-3 text-xs leading-relaxed text-sky-300/90">
            <span className="shrink-0 text-sm">ℹ️</span>
            <span>{note}</span>
          </p>
        )}
      </Card>
    </div>
  );
}

function fmt(iso) {
  if (!iso) return "—";
  const d = new Date(iso.endsWith("Z") ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}
