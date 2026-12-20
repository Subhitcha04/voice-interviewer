"use client";
/** Gate + nav for every recruiter page. The token lives in sessionStorage (cleared when the tab closes) and is verified against
 *  /api/me before anything renders. This is a single shared secret, not user accounts: see docs/OPERATIONS.md. */
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { DashboardLayout } from "./dashboard/DashboardLayout";
import { ApiError, recruiterApi, recruiterToken, type RecruiterApi } from "../lib/product/api";

const Ctx = createContext<{ api: RecruiterApi; signOut: () => void } | null>(null);
export function useRecruiter() {
  const v = useContext(Ctx);
  if (!v) throw new Error("useRecruiter outside RecruiterShell");
  return v;
}

export function RecruiterShell({ children }: { children: React.ReactNode }) {
  const [token, setToken] = useState<string | null>(null);        // null = not checked yet
  const [authed, setAuthed] = useState(false);
  const [input, setInput] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const verify = useCallback(async (t: string): Promise<boolean> => {
    try { await recruiterApi(t).me(); return true; }
    catch (e) { setErr(e instanceof ApiError && e.status === 401 ? "That access token is not valid." : e instanceof ApiError ? e.message : "Could not check the token."); return false; }
  }, []);

  useEffect(() => {
    const t = recruiterToken.get();
    if (!t) { setToken(""); return; }
    setToken(t);
    void verify(t).then((ok) => { if (ok) setAuthed(true); else recruiterToken.clear(); });
  }, [verify]);

  const signOut = useCallback(() => { recruiterToken.clear(); setAuthed(false); setToken(""); setInput(""); }, []);
  const api = useMemo(() => recruiterApi(token ?? ""), [token]);

  if (token === null) return null;
  if (!authed) {
    return (
      <main className="signin">
        <div className="panel stack">
          <span className="logo" aria-hidden="true" />
          <h1>Hiring team sign-in</h1>
          <p className="muted">Enter the access token your administrator set in <code>RECRUITER_TOKEN</code>.</p>
          <form onSubmit={async (e) => { e.preventDefault(); setBusy(true); setErr(""); const ok = await verify(input.trim()); if (ok) { recruiterToken.set(input.trim()); setToken(input.trim()); setAuthed(true); } setBusy(false); }}>
            <label className="field">Access token
              <input type="password" autoComplete="off" value={input} onChange={(e) => setInput(e.target.value)} required />
            </label>
            {err && <p className="alert bad" role="alert">{err}</p>}
            <button className="btn primary" disabled={busy || !input.trim()}>{busy ? "Checking…" : "Sign in"}</button>
          </form>
        </div>
      </main>
    );
  }
  return (
    <Ctx.Provider value={{ api, signOut }}>
      <DashboardLayout onSignOut={signOut}>{children}</DashboardLayout>
    </Ctx.Provider>
  );
}
