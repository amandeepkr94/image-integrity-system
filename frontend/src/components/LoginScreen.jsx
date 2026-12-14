import { useState } from "react";
import Icon from "./icons";

const FEATURES = [
  { icon: "layers", title: "Parallel forensic checks", text: "See findings and coverage for metadata, ELA, OCR, AI detection and more." },
  { icon: "chart", title: "Review points", text: "See which findings contributed points and how many each added." },
  { icon: "history", title: "Full audit trail", text: "Each case access and admin action is recorded." },
  { icon: "lock", title: "Auto-destructing reports", text: "Cases are deleted 2 hours after creation unless retained." },
];

function Logo({ size = "h-12 w-12", icon = "h-6 w-6" }) {
  return (
    <div
      className={`flex ${size} shrink-0 items-center justify-center rounded-2xl bg-gradient-to-br from-cyan-400 to-indigo-500 text-slate-950 shadow-lg shadow-cyan-500/25`}
    >
      <Icon name="shield" className={icon} strokeWidth={2.2} />
    </div>
  );
}

export default function LoginScreen({ onLogin, error }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [capsLock, setCapsLock] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!username || !password) return;
    setSubmitting(true);
    try {
      await onLogin(username, password);
    } finally {
      setSubmitting(false);
    }
  };

  const inputClass =
    "w-full rounded-xl border border-slate-700 bg-slate-950/70 py-2.5 pl-10 pr-3 text-sm text-slate-100 outline-none transition-all placeholder:text-slate-600 focus:border-cyan-400 focus:ring-4 focus:ring-cyan-500/15";

  return (
    <div className="grid min-h-screen lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)]">
      <aside className="relative hidden overflow-hidden border-r border-slate-800/80 bg-slate-950/60 lg:flex lg:flex-col lg:justify-between lg:p-12">
        <div
          className="pointer-events-none absolute inset-0 opacity-[0.07]"
          style={{
            backgroundImage:
              "linear-gradient(#94a3b8 1px, transparent 1px), linear-gradient(90deg, #94a3b8 1px, transparent 1px)",
            backgroundSize: "40px 40px",
          }}
        />
        <div className="pointer-events-none absolute -left-24 top-10 h-80 w-80 rounded-full bg-cyan-500/15 blur-3xl" />
        <div className="pointer-events-none absolute -bottom-24 right-0 h-80 w-80 rounded-full bg-indigo-500/15 blur-3xl" />

        <div className="relative flex items-center gap-3">
          <Logo size="h-11 w-11" icon="h-5 w-5" />
          <div>
            <p className="text-sm font-semibold text-white">IIADS</p>
            <p className="text-xs text-slate-400">Image forensics platform</p>
          </div>
        </div>

        <div className="relative max-w-lg">
          <h1 className="bg-gradient-to-r from-white via-cyan-100 to-indigo-200 bg-clip-text text-4xl font-bold leading-tight tracking-tight text-transparent">
            Image Integrity &amp; Authenticity Detection System
          </h1>
          <p className="mt-4 text-base leading-relaxed text-slate-400">
            Upload an image and get every forensic signal combined into one clear, risk-based
            assessment — built for investigators, not just specialists.
          </p>

          <ul className="mt-10 space-y-5">
            {FEATURES.map((f) => (
              <li key={f.title} className="flex gap-4">
                <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-cyan-500/10 text-cyan-300 ring-1 ring-cyan-400/25">
                  <Icon name={f.icon} className="h-5 w-5" />
                </span>
                <div>
                  <p className="text-sm font-semibold text-slate-100">{f.title}</p>
                  <p className="mt-0.5 text-sm text-slate-500">{f.text}</p>
                </div>
              </li>
            ))}
          </ul>
        </div>

        <p className="relative text-xs text-slate-600">
          Results are indicators for review — never proof of authenticity or manipulation.
        </p>
      </aside>

      <main className="relative flex items-center justify-center px-6 py-12">
        <div className="pointer-events-none absolute left-1/2 top-1/3 h-72 w-72 -translate-x-1/2 rounded-full bg-cyan-500/10 blur-3xl lg:hidden" />

        <div className="relative w-full max-w-sm">
          <div className="mb-8 text-center lg:hidden">
            <div className="mx-auto mb-4 w-fit">
              <Logo />
            </div>
            <h1 className="text-xl font-bold tracking-tight text-white">
              Image Integrity &amp; Authenticity
              <br />
              Detection System
            </h1>
          </div>

          <div className="rounded-3xl border border-slate-800/80 bg-slate-900/70 p-7 shadow-2xl shadow-black/50 ring-1 ring-white/[0.03] backdrop-blur-md">
            <div className="mb-6">
              <h2 className="text-2xl font-bold tracking-tight text-white">Welcome back</h2>
              <p className="mt-1 text-sm text-slate-400">Sign in to open a case.</p>
            </div>

            <form onSubmit={handleSubmit} className="space-y-4">
              <div>
                <label htmlFor="username" className="mb-1.5 block text-xs font-medium text-slate-300">
                  Username
                </label>
                <div className="relative">
                  <Icon name="user" className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
                  <input
                    id="username"
                    type="text"
                    autoComplete="username"
                    autoFocus
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    className={inputClass}
                    placeholder="investigator"
                  />
                </div>
              </div>

              <div>
                <label htmlFor="password" className="mb-1.5 block text-xs font-medium text-slate-300">
                  Password
                </label>
                <div className="relative">
                  <Icon name="lock" className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
                  <input
                    id="password"
                    type={showPassword ? "text" : "password"}
                    autoComplete="current-password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    onKeyUp={(e) => setCapsLock(e.getModifierState?.("CapsLock") ?? false)}
                    className={`${inputClass} pr-10`}
                    placeholder="••••••••"
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((v) => !v)}
                    aria-label={showPassword ? "Hide password" : "Show password"}
                    className="absolute right-2 top-1/2 -translate-y-1/2 rounded-lg p-1.5 text-slate-500 transition-colors hover:bg-slate-800 hover:text-slate-200"
                  >
                    <Icon name={showPassword ? "eyeOff" : "eye"} className="h-4 w-4" />
                  </button>
                </div>
                {capsLock && (
                  <p className="mt-1.5 flex items-center gap-1 text-[11px] text-amber-400">
                    <Icon name="alert" className="h-3.5 w-3.5" /> Caps Lock is on
                  </p>
                )}
              </div>

              {error && (
                <p className="flex items-start gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-sm text-rose-300">
                  <Icon name="alert" className="mt-0.5 h-4 w-4 shrink-0" />
                  {error}
                </p>
              )}

              <button
                type="submit"
                disabled={submitting || !username || !password}
                className="group inline-flex w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-cyan-400 to-indigo-500 px-4 py-2.5 text-sm font-semibold text-slate-950 shadow-lg shadow-cyan-500/20 transition-all hover:shadow-cyan-500/40 hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-40 disabled:shadow-none"
              >
                {submitting ? (
                  <>
                    <svg className="h-4 w-4 animate-spin" viewBox="0 0 24 24" fill="none">
                      <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                      <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v4a4 4 0 00-4 4H4z" />
                    </svg>
                    Signing in…
                  </>
                ) : (
                  <>
                    Sign in
                    <Icon name="arrowRight" className="h-4 w-4 transition-transform group-hover:translate-x-0.5" strokeWidth={2.2} />
                  </>
                )}
              </button>
            </form>

            <div className="mt-6 flex items-start gap-2 rounded-xl border border-slate-800 bg-slate-950/40 p-3 text-[11px] leading-relaxed text-slate-500">
              <Icon name="shield" className="mt-0.5 h-3.5 w-3.5 shrink-0 text-cyan-400/70" />
              Accounts are provisioned by an administrator. Every sign-in is recorded in the audit log.
            </div>
          </div>
        </div>
      </main>
    </div>
  );
}
