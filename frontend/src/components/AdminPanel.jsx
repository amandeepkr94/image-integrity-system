import { useCallback, useEffect, useState } from "react";
import {
  createUser,
  deleteUser,
  errorMessage,
  fetchAuditLog,
  fetchSystemStatus,
  fetchUsers,
  parseServerDate,
  updateUser,
} from "../lib/api";
import DevicesPanel from "./DevicesPanel";
import { Card, Field, Pill } from "./ui";

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "devices_access", label: "Devices & access" },
  { id: "users", label: "Users" },
  { id: "audit", label: "Audit log" },
];

export default function AdminPanel() {
  const [tab, setTab] = useState("overview");
  const [system, setSystem] = useState(null);
  const [users, setUsers] = useState([]);
  const [audit, setAudit] = useState({ entries: [], total: 0 });
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [sys, userList] = await Promise.all([fetchSystemStatus(), fetchUsers()]);
      setSystem(sys);
      setUsers(userList);
    } catch (err) {
      setError(errorMessage(err, "Could not load admin data."));
    }
  }, []);

  useEffect(() => {
    // Fetching admin state is this effect's synchronization with the API.
    // oxlint-disable-next-line react/set-state-in-effect
    load();
  }, [load]);

  useEffect(() => {
    if (tab === "audit") {
      fetchAuditLog({ limit: 100 })
        .then(setAudit)
        .catch((err) => setError(errorMessage(err)));
    }
  }, [tab]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap gap-2">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            onClick={() => setTab(t.id)}
            className={`rounded-lg border px-3.5 py-2 text-sm transition-colors ${
              tab === t.id
                ? "border-cyan-500/50 bg-cyan-500/10 text-cyan-300"
                : "border-slate-800 text-slate-400 hover:border-slate-600"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {error && (
        <p className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-sm text-rose-400">
          {error}
        </p>
      )}
      {notice && (
        <p className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-sm text-emerald-400">
          {notice}
        </p>
      )}

      {tab === "overview" && <Overview system={system} />}
      {tab === "devices_access" && <DevicesPanel onError={setError} />}
      {tab === "users" && (
        <UsersTab
          users={users}
          onChanged={(message) => {
            setNotice(message);
            load();
            setTimeout(() => setNotice(null), 4000);
          }}
          onError={setError}
        />
      )}
      {tab === "audit" && <AuditTab audit={audit} />}
    </div>
  );
}

function Overview({ system }) {
  if (!system) return <p className="text-sm text-slate-500">Loading…</p>;
  const c = system.counts;

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {[
          ["Users", c.users],
          ["Cases", c.cases],
          ["Retained", c.cases_retained],
          ["Under TTL", c.cases_expiring],
          ["Audit entries", c.audit_entries],
          ["Active sessions", c.active_sessions],
        ].map(([label, value]) => (
          <div key={label} className="rounded-xl border border-slate-800 bg-slate-900/60 p-3">
            <p className="text-xl font-bold text-slate-100">{value}</p>
            <p className="text-xs text-slate-500">{label}</p>
          </div>
        ))}
      </div>

      <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
        <Card title="Report & session lifecycle">
          <Field label="Report TTL" value={`${system.lifecycle.report_ttl_hours} hours`} />
          <Field label="Session TTL" value={`${system.lifecycle.session_ttl_minutes} minutes`} />
          <p className="mt-3 text-xs leading-relaxed text-slate-500">
            Case reports auto-destruct once the TTL elapses — the record and every generated
            artifact (upload, ELA heatmap, annotated images, enhancement preview) are deleted.
            The audit entry is kept. Retaining a report inside the window exempts it.
          </p>
        </Card>

        <Card title="Integrations">
          {Object.entries(system.integrations).map(([key, value]) => {
            const ok =
              !String(value).includes("not configured") && !String(value).includes("unavailable");
            return (
              <div
                key={key}
                className="flex items-baseline justify-between gap-3 border-b border-slate-800/70 py-1.5 text-sm last:border-none"
              >
                <span className="text-slate-500">{key.replace(/_/g, " ")}</span>
                <span className="text-right">
                  <Pill tone={ok ? "ok" : "not_available"}>{value}</Pill>
                </span>
              </div>
            );
          })}
        </Card>
      </div>
    </div>
  );
}

function UsersTab({ users, onChanged, onError }) {
  const [form, setForm] = useState({
    username: "",
    password: "",
    full_name: "",
    role: "investigator",
  });
  const [busy, setBusy] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    try {
      await createUser(form);
      onChanged(`Account "${form.username}" provisioned.`);
      setForm({ username: "", password: "", full_name: "", role: "investigator" });
    } catch (err) {
      onError(errorMessage(err, "Could not create that account."));
    } finally {
      setBusy(false);
    }
  };

  const toggleActive = async (user) => {
    try {
      await updateUser(user.id, { is_active: !user.is_active });
      onChanged(`"${user.username}" ${user.is_active ? "deactivated" : "reactivated"}.`);
    } catch (err) {
      onError(errorMessage(err));
    }
  };

  // Two-step: the first click arms the row, the second deletes. Cheaper than a
  // modal and still hard to do by accident.
  const [confirming, setConfirming] = useState(null);

  const remove = async (user) => {
    if (confirming !== user.id) {
      setConfirming(user.id);
      setTimeout(() => setConfirming((c) => (c === user.id ? null : c)), 5000);
      return;
    }
    setConfirming(null);
    try {
      await deleteUser(user.id);
      onChanged(`Account "${user.username}" deleted. Their cases and audit entries are kept.`);
    } catch (err) {
      onError(errorMessage(err, "Could not delete that account."));
    }
  };

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-[1fr_340px]">
      <Card title="Accounts" subtitle="Admin-provisioned only — there is no public signup route">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="text-xs uppercase text-slate-500">
                <th className="pb-2 pr-3">Username</th>
                <th className="pb-2 pr-3">Role</th>
                <th className="pb-2 pr-3">Last login</th>
                <th className="pb-2 pr-3">Status</th>
                <th className="pb-2"></th>
              </tr>
            </thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.id} className="border-t border-slate-800">
                  <td className="py-2 pr-3">
                    <p className="text-slate-200">{u.username}</p>
                    {u.full_name && <p className="text-xs text-slate-500">{u.full_name}</p>}
                  </td>
                  <td className="py-2 pr-3">
                    <Pill tone={u.role === "admin" ? "warning" : "neutral"}>{u.role}</Pill>
                  </td>
                  <td className="py-2 pr-3 whitespace-nowrap text-xs text-slate-500">
                    {u.last_login_at ? parseServerDate(u.last_login_at).toLocaleString() : "never"}
                  </td>
                  <td className="py-2 pr-3">
                    <button
                      type="button"
                      onClick={() => toggleActive(u)}
                      className={`rounded-md border px-2 py-1 text-xs transition-colors ${
                        u.is_active
                          ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-400 hover:bg-emerald-500/20"
                          : "border-slate-700 text-slate-500 hover:border-slate-500"
                      }`}
                    >
                      {u.is_active ? "active" : "inactive"}
                    </button>
                  </td>
                  <td className="py-2 text-right">
                    <button
                      type="button"
                      onClick={() => remove(u)}
                      title="Delete this account. Its cases and audit entries are kept."
                      className={`rounded-md border px-2 py-1 text-xs transition-colors ${
                        confirming === u.id
                          ? "border-rose-500/60 bg-rose-500/15 text-rose-300"
                          : "border-slate-800 text-slate-500 hover:border-rose-500/40 hover:text-rose-400"
                      }`}
                    >
                      {confirming === u.id ? "Confirm?" : "Delete"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <Card title="Provision an account">
        <form onSubmit={submit} className="space-y-3">
          {[
            { key: "username", label: "Username", type: "text", placeholder: "officer.rao" },
            { key: "full_name", label: "Full name (optional)", type: "text", placeholder: "Officer S. Rao" },
            { key: "password", label: "Password (min 8 chars)", type: "password", placeholder: "••••••••" },
          ].map(({ key, label, type, placeholder }) => (
            <div key={key}>
              <label className="mb-1 block text-xs text-slate-400">{label}</label>
              <input
                type={type}
                value={form[key]}
                placeholder={placeholder}
                onChange={(e) => setForm((f) => ({ ...f, [key]: e.target.value }))}
                className="w-full rounded-lg border border-slate-700 bg-slate-950/60 px-3 py-2 text-sm text-slate-100 outline-none placeholder:text-slate-600 focus:border-cyan-500"
              />
            </div>
          ))}

          <div>
            <label className="mb-1 block text-xs text-slate-400">Role</label>
            <select
              value={form.role}
              onChange={(e) => setForm((f) => ({ ...f, role: e.target.value }))}
              className="w-full rounded-lg border border-slate-700 bg-slate-950/60 px-3 py-2 text-sm text-slate-100 outline-none focus:border-cyan-500"
            >
              <option value="investigator">investigator</option>
              <option value="admin">admin</option>
            </select>
          </div>

          <button
            type="submit"
            disabled={busy || !form.username || form.password.length < 8}
            className="w-full rounded-lg bg-cyan-500 px-4 py-2 text-sm font-semibold text-slate-950 transition-colors hover:bg-cyan-400 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {busy ? "Creating…" : "Create account"}
          </button>
        </form>
      </Card>
    </div>
  );
}

function AuditTab({ audit }) {
  return (
    <Card
      title="Audit log"
      subtitle={`${audit.total} recorded event(s) — append-only, never overwritten`}
    >
      <div className="max-h-[560px] overflow-auto">
        <table className="w-full text-left text-sm">
          <thead className="sticky top-0 bg-slate-900">
            <tr className="text-xs uppercase text-slate-500">
              <th className="pb-2 pr-3">Time</th>
              <th className="pb-2 pr-3">Actor</th>
              <th className="pb-2 pr-3">Action</th>
              <th className="pb-2 pr-3">Case</th>
              <th className="pb-2">Detail</th>
            </tr>
          </thead>
          <tbody>
            {audit.entries.map((e) => (
              <tr key={e.id} className="border-t border-slate-800 align-top">
                <td className="py-2 pr-3 whitespace-nowrap text-xs text-slate-500">
                  {parseServerDate(e.created_at).toLocaleString()}
                </td>
                <td className="py-2 pr-3 whitespace-nowrap text-slate-300">{e.actor}</td>
                <td className="py-2 pr-3 whitespace-nowrap">
                  <span className="font-mono text-xs text-cyan-300">{e.action}</span>
                </td>
                <td className="py-2 pr-3 text-xs text-slate-500">{e.case_id ?? "—"}</td>
                <td className="py-2 text-xs text-slate-400">{e.detail || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {audit.entries.length === 0 && <p className="text-sm text-slate-500">No entries yet.</p>}
      </div>
    </Card>
  );
}
