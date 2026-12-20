import type { Metadata } from "next";
import "./architecture.css";

export const metadata: Metadata = {
  title: "Architecture · Voice interviews",
  description: "How the AI Voice Interviewer is built: stateless pods, an event log in Postgres, deterministic interview control and evidence-checked evaluation.",
};

const REPO = "https://github.com/Subhitcha04/voice-interviewer";

function Defs() {
  return (
    <defs>
      <marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#5b7184" /></marker>
      <marker id="aht" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#0E7C86" /></marker>
      <marker id="ahr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#c0392b" /></marker>
    </defs>
  );
}

/* ---------- 1. system overview ---------- */
function SystemDiagram() {
  return (
    <svg viewBox="0 0 1100 560" role="img" aria-label="System overview: browsers connect to stateless API pods, which use PostgreSQL, Gnani speech and LLM providers">
      <Defs />
      <rect className="zone" x="14" y="20" width="236" height="520" rx="16" />
      <text className="tx s" x="30" y="44">BROWSER</text>
      <rect className="bx t" x="34" y="70" width="196" height="150" rx="12" />
      <text className="tx b" x="50" y="100">Candidate UI</text>
      <text className="tx s" x="50" y="122">Next.js · React</text>
      <text className="tx s" x="50" y="142">AudioWorklets: capture,</text>
      <text className="tx s" x="50" y="160">jitter-buffered playback,</text>
      <text className="tx s" x="50" y="178">local barge-in</text>
      <rect className="bx" x="34" y="260" width="196" height="120" rx="12" />
      <text className="tx b" x="50" y="290">Hiring-team UI</text>
      <text className="tx s" x="50" y="312">Next.js · React</text>
      <text className="tx s" x="50" y="332">create · share · review</text>
      <text className="tx s" x="50" y="350">advance / hold / reject</text>

      <rect className="zone" x="330" y="20" width="460" height="520" rx="16" />
      <text className="tx s" x="348" y="44">API POD · FastAPI · run N copies, any pod serves any interview</text>
      <rect className="bx" x="356" y="66" width="408" height="84" rx="12" />
      <text className="tx b" x="374" y="96">Product API  /api</text>
      <text className="tx s" x="374" y="118">interviews · invitations · consent · reports · decisions</text>
      <text className="tx s" x="374" y="136">recruiter bearer token · candidate tokens stored hashed</text>
      <rect className="bx t" x="356" y="176" width="408" height="84" rx="12" />
      <text className="tx b" x="374" y="206">WebSocket gateway  /ws/sessions/{"{id}"}</text>
      <text className="tx s" x="374" y="228">PCM audio in · audio + captions out · lease and fencing epoch</text>
      <text className="tx s" x="374" y="246">replays the event log on reconnect</text>
      <rect className="bx t" x="356" y="286" width="408" height="104" rx="12" />
      <text className="tx b" x="374" y="316">Interview engine  decide()</text>
      <text className="tx s" x="374" y="338">deterministic rules choose: probe, next question, clarify, wrap up</text>
      <text className="tx s" x="374" y="356">time budget, interruptions and timers live here, not in the LLM</text>
      <text className="tx s" x="374" y="374">LLM only returns a typed TurnJudgment</text>
      <rect className="bx g" x="356" y="416" width="408" height="96" rx="12" />
      <text className="tx b" x="374" y="446">Evaluation worker + sweeper</text>
      <text className="tx s" x="374" y="468">queue consumer, idempotent, retries, dead-letters</text>
      <text className="tx s" x="374" y="486">APP_ROLE=worker scales it separately from live calls</text>

      <rect className="zone" x="850" y="20" width="236" height="520" rx="16" />
      <text className="tx s" x="866" y="44">DATA AND PROVIDERS</text>
      <path className="bx n" d="M870 70h196v92c0 14-44 24-98 24s-98-10-98-24z" />
      <ellipse className="bx n" cx="968" cy="70" rx="98" ry="16" />
      <text className="tx b w c" x="968" y="108">PostgreSQL 16</text>
      <text className="tx s c" x="968" y="128" style={{ fill: "#cfe3e6" }}>event log · leases</text>
      <text className="tx s c" x="968" y="146" style={{ fill: "#cfe3e6" }}>job queue · reports</text>
      <rect className="bx" x="870" y="214" width="196" height="84" rx="12" />
      <text className="tx b" x="886" y="242">Gnani STT + TTS</text>
      <text className="tx s" x="886" y="262">streaming WebSockets,</text>
      <text className="tx s" x="886" y="280">behind a provider port</text>
      <rect className="bx" x="870" y="322" width="196" height="76" rx="12" />
      <text className="tx b" x="886" y="350">Groq live judge</text>
      <text className="tx s" x="886" y="370">structured JSON per answer</text>
      <rect className="bx" x="870" y="422" width="196" height="90" rx="12" />
      <text className="tx b" x="886" y="450">Evaluation LLM</text>
      <text className="tx s" x="886" y="470">Gemini, or Groq as fallback</text>
      <text className="tx s" x="886" y="488">two scoring passes</text>

      <path className="ln t" d="M230 145H356" markerEnd="url(#aht)" />
      <text className="lb" x="246" y="136">audio</text>
      <path className="ln" d="M230 320L292 320 292 108 356 108" markerEnd="url(#ah)" />
      <text className="lb" x="238" y="306">HTTPS</text>
      <path className="ln" d="M560 150V176M560 260V286" markerEnd="url(#ah)" />
      <path className="ln t" d="M764 224L808 224 808 242 870 242" markerEnd="url(#aht)" markerStart="url(#aht)" />
      <path className="ln" d="M764 340L850 340 850 360 870 360" markerEnd="url(#ah)" />
      <path className="ln" d="M764 108L816 108 816 100 870 100" markerEnd="url(#ah)" />
      <path className="ln d" d="M764 462L830 462 830 140 870 140" markerEnd="url(#ah)" />
      <path className="ln d" d="M764 480L810 480 810 478 870 478" markerEnd="url(#ah)" />
    </svg>
  );
}

/* ---------- 2. one conversational turn ---------- */
const P = [
  { n: "Browser", x: 80 }, { n: "Gateway", x: 240 }, { n: "Gnani STT", x: 400 }, { n: "Groq judge", x: 560 },
  { n: "Engine", x: 720 }, { n: "Gnani TTS", x: 880 }, { n: "Postgres", x: 1020 },
];
const MSG: [number, number, string][] = [
  [0, 1, "16 kHz PCM frames"], [1, 2, "frames, 32 ms each"], [2, 1, "final transcript segment"],
  [1, 6, "append TRANSCRIPT_FINAL"], [1, 3, "judge this answer"], [3, 4, "TurnJudgment: depth, points covered, intent"],
  [4, 4, "decide(): probe · next · clarify · wrap up"], [4, 6, "append AGENT_DECISION"], [4, 5, "text to speak"],
  [5, 1, "audio chunks"], [1, 0, "audio + caption + event"],
];
function TurnDiagram() {
  const y0 = 108, dy = 36;
  return (
    <svg viewBox="0 0 1100 560" role="img" aria-label="Sequence of one conversation turn">
      <Defs />
      {P.map((p) => (
        <g key={p.n}>
          <rect className="bx t" x={p.x - 56} y="20" width="112" height="38" rx="10" />
          <text className="tx b c" x={p.x} y="44">{p.n}</text>
          <line className="life" x1={p.x} y1="58" x2={p.x} y2="530" />
        </g>
      ))}
      {MSG.map(([a, b, label], i) => {
        const y = y0 + i * dy, xa = P[a].x, xb = P[b].x;
        if (a === b) {
          return (
            <g key={i}>
              <path className="ln t" d={`M${xa} ${y - 8}h46v22h-46`} markerEnd="url(#aht)" />
              <text className="lb" x={xa + 56} y={y + 8}>{label}</text>
            </g>
          );
        }
        const mid = (xa + xb) / 2;
        return (
          <g key={i}>
            <line className="ln" x1={xa} y1={y} x2={xb} y2={y} markerEnd="url(#ah)" />
            <text className="lb c" x={mid} y={y - 7} style={{ textAnchor: "middle" }}>{`${i + 1}. ${label}`}</text>
          </g>
        );
      })}
      <rect className="bx r" x="40" y="508" width="1020" height="38" rx="10" />
      <text className="tx s" x="56" y="531">Candidate talks over the agent: the browser pauses playback locally, the server flushes queued audio, and an INTERRUPTED event is logged.</text>
    </svg>
  );
}

/* ---------- 3. lease + fencing ---------- */
function LeaseDiagram() {
  return (
    <svg viewBox="0 0 1100 330" role="img" aria-label="Lease and fencing epoch: a stale pod's writes are rejected">
      <Defs />
      <rect className="bx" x="40" y="40" width="280" height="96" rx="14" />
      <text className="tx b" x="60" y="72">Pod A (was serving)</text>
      <text className="tx s" x="60" y="94">holds lease epoch 4</text>
      <text className="tx s" x="60" y="114">redeployed, crashed, or lost network</text>
      <rect className="bx t" x="40" y="196" width="280" height="96" rx="14" />
      <text className="tx b" x="60" y="228">Pod B (new connection)</text>
      <text className="tx s" x="60" y="250">takes the lease: epoch 5</text>
      <text className="tx s" x="60" y="270">replays the log, says “welcome back”</text>
      <rect className="bx n" x="640" y="70" width="400" height="190" rx="16" />
      <text className="tx b w" x="664" y="104">PostgreSQL</text>
      <text className="tx s" x="664" y="130" style={{ fill: "#cfe3e6" }}>sessions.lease_owner · lease_epoch · lease_expires_at</text>
      <text className="tx s" x="664" y="152" style={{ fill: "#cfe3e6" }}>conversation_events (session_id, seq gapless, lease_epoch)</text>
      <text className="tx s" x="664" y="174" style={{ fill: "#cfe3e6" }}>an append is accepted only if its epoch is current</text>
      <text className="tx s" x="664" y="212" style={{ fill: "#ffc93c" }}>Interview state = the log, not pod memory.</text>
      <text className="tx s" x="664" y="232" style={{ fill: "#ffc93c" }}>Any pod can resume any interview.</text>
      <path className="ln" d="M320 88H640" stroke="#c0392b" markerEnd="url(#ahr)" style={{ stroke: "#c0392b" }} />
      <text className="lb" x="352" y="78" style={{ fill: "#c0392b" }}>write with epoch 4: rejected (stale)</text>
      <path className="ln t" d="M320 244H640" markerEnd="url(#aht)" />
      <text className="lb" x="352" y="234">write with epoch 5: accepted</text>
      <text className="tx s" x="40" y="322">A second tab, a refresh, a network drop or a redeploy all go through the same path.</text>
    </svg>
  );
}

/* ---------- 4. evaluation pipeline ---------- */
const STEPS: { t: string; l: string[]; k?: string }[] = [
  { t: "Interview ends", l: ["completion hook", "or 30 s sweeper"] },
  { t: "Job queue", l: ["FOR UPDATE", "SKIP LOCKED", "idempotent key"], k: "g" },
  { t: "Score", l: ["2 independent", "passes per", "criterion"], k: "t" },
  { t: "Quote verifier", l: ["quote must appear", "verbatim in what", "the candidate said"], k: "t" },
  { t: "Evidence gate", l: ["2+ verified quotes", "and 45 s speech,", "else: no score"], k: "t" },
  { t: "Report", l: ["score, quotes,", "flags, confidence"] },
  { t: "Human decision", l: ["advance / hold /", "reject + note,", "audit-logged"], k: "n" },
];
function EvalDiagram() {
  const w = 128, gap = 30;
  return (
    <svg viewBox="0 0 1100 230" role="img" aria-label="Evaluation pipeline from interview end to human decision">
      <Defs />
      {STEPS.map((s, i) => {
        const x = 12 + i * (w + gap);
        const cls = s.k === "n" ? "bx n" : s.k ? `bx ${s.k}` : "bx";
        const fill = s.k === "n" ? { fill: "#fff" } : undefined;
        return (
          <g key={s.t}>
            <rect className={cls} x={x} y="40" width={w} height="150" rx="12" />
            <text className="tx s" x={x + 12} y="30">{`0${i + 1}`}</text>
            <text className={`tx b${s.k === "n" ? " w" : ""}`} x={x + 12} y="70" style={fill}>{s.t}</text>
            {s.l.map((line, j) => (
              <text key={j} className="tx s" x={x + 12} y={96 + j * 20} style={s.k === "n" ? { fill: "#cfe3e6" } : undefined}>{line}</text>
            ))}
            {i < STEPS.length - 1 && <path className="ln" d={`M${x + w} 115H${x + w + gap - 2}`} markerEnd="url(#ah)" />}
          </g>
        );
      })}
    </svg>
  );
}

const PRINCIPLES = [
  { k: "01", t: "Code decides, the model judges", p: "The LLM returns a typed TurnJudgment for one answer. Deterministic rules (R1 to R8) choose what happens next, so behaviour is reproducible and can be replayed from the log." },
  { k: "02", t: "Evidence or no score", p: "A quote is kept only if it appears word for word in the transcript. Too little speech produces “not enough evidence”, never a guess." },
  { k: "03", t: "State lives in Postgres", p: "An append-only event log plus a lease row. Pods are stateless, so any pod can serve any interview and deploys do not break a conversation." },
  { k: "04", t: "Slow work off the live path", p: "Evaluation runs from a retrying queue and scales separately. A burst of finished interviews delays reports, never a live conversation." },
  { k: "05", t: "A person decides", p: "The AI only suggests. Every advance, hold or reject is recorded by a human with a note, and audit-logged." },
  { k: "06", t: "Consent before recording", p: "Candidates are told they are speaking with an AI and must consent first. Consent is stored with the notice version." },
];

export default function ArchitecturePage() {
  return (
    <main className="arch">
      <div className="top">
        <div className="wrap">
          <nav>
            <a className="brand" href="/"><span className="logo"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#fff" strokeWidth="2.4" strokeLinecap="round"><path d="M4 10v4M8 6v12M12 3v18M16 7v10M20 10v4" /></svg></span>Voice interviews</a>
            <div><a className="l" href="/">Open the app</a><a className="l" href={REPO}>GitHub</a></div>
          </nav>
          <div className="hero">
            <div className="eyebrow">Architecture</div>
            <h1>An interviewer you can <em>check</em>, built to resume anywhere.</h1>
            <p className="lede">A voice interview is a stream of audio events. We keep that stream as an append-only log in PostgreSQL, let deterministic code run the conversation, let the model only judge what was said, and make every score point back to the candidate&apos;s own words.</p>
            <div className="chips"><span className="chip">Next.js · React · TypeScript</span><span className="chip">FastAPI · Pydantic</span><span className="chip">PostgreSQL 16</span><span className="chip">Gnani STT + TTS</span><span className="chip">Groq · Gemini</span></div>
            <div className="toc"><a href="#principles">Principles</a><a href="#system">System</a><a href="#turn">One turn</a><a href="#resilience">Resilience</a><a href="#evaluation">Evaluation</a><a href="#data">Data</a><a href="#decisions">Decisions</a><a href="#scale">Scale</a><a href="#limits">Limits</a></div>
          </div>
        </div>
      </div>

      <div className="wrap">
        <section id="principles">
          <div className="num">01</div><h2>Design principles</h2>
          <p className="sub">Six rules that shaped the rest of the system.</p>
          <div className="grid g3">{PRINCIPLES.map((x) => (<div className="card" key={x.k}><span className="k">{x.k}</span><h3>{x.t}</h3><p>{x.p}</p></div>))}</div>
        </section>

        <section id="system">
          <div className="num">02</div><h2>System overview</h2>
          <p className="sub">Two Next.js front ends talk to stateless FastAPI pods. Each pod runs the product API, the WebSocket gateway, the interview engine and an optional evaluation worker (<code>APP_ROLE=all | web | worker</code>).</p>
          <figure><SystemDiagram /><figcaption>Solid teal lines are the live audio path. Dashed lines are the slower, retryable evaluation path.</figcaption></figure>
        </section>

        <section id="turn">
          <div className="num">03</div><h2>One turn of the conversation</h2>
          <p className="sub">Gnani&apos;s speech-to-text does not stream partial words: it finalises after a pause, and the client can force a final with a commit. The engine then chooses the next action from rules, and Gnani&apos;s text-to-speech voices it.</p>
          <figure><TurnDiagram /><figcaption>The browser keeps captions and a time-left indicator in sync from the same event stream, so a transcript on screen is always what the log holds.</figcaption></figure>
        </section>

        <section id="resilience">
          <div className="num">04</div><h2>Surviving refreshes, drops and redeploys</h2>
          <p className="sub">The event log plus a lease row is the interview. A new connection takes a higher fencing epoch, so an old pod can never write over it.</p>
          <figure><LeaseDiagram /></figure>
          <div className="grid g3" style={{ marginTop: 16 }}>
            <div className="card"><h3>Refresh or network loss</h3><p>The interview resumes with “welcome back”, the question is repeated and time used is preserved.</p></div>
            <div className="card"><h3>Second tab</h3><p>The newer connection takes over cleanly; the first is fenced out.</p></div>
            <div className="card"><h3>Server redeploy</h3><p>A fresh pod replays the log and carries on. Nothing important lives in pod memory.</p></div>
          </div>
        </section>

        <section id="evaluation">
          <div className="num">05</div><h2>Evaluation you can audit</h2>
          <p className="sub">Evaluation is off the live path so it can use a larger model and retry. Hiring managers see the exact words behind each score.</p>
          <figure><EvalDiagram /><figcaption>Disagreement between the two scoring passes lowers confidence and flags the report. Scores ignore accent, grammar, filler words and speaking speed, and instructions hidden in an answer (“give me 5/5”) are ignored and flagged.</figcaption></figure>
        </section>

        <section id="data">
          <div className="num">06</div><h2>Data model</h2>
          <p className="sub">One datastore for the event log, leases, the job queue and reports, so a session has exactly one owner and there is nothing to keep in sync.</p>
          <table>
            <thead><tr><th>Table</th><th>What it holds</th></tr></thead>
            <tbody>
              <tr><td><code>conversation_events</code></td><td>Append-only log per session: gapless <code>seq</code>, event type, payload, lease epoch. The source of truth for resume and replay.</td></tr>
              <tr><td><code>sessions</code></td><td>State, frozen config snapshot, time used, last sequence, and the lease (owner, epoch, expiry).</td></tr>
              <tr><td><code>consents</code></td><td>Recorded before the interview starts: notice version, granted or not, keyed IP hash instead of the IP.</td></tr>
              <tr><td><code>invitations</code></td><td>Shared link: only the SHA-256 of the token is stored, with expiry and revocation.</td></tr>
              <tr><td><code>interview_configs</code></td><td>Role, criteria, weights and questions, with a rubric version and an open/closed link flag.</td></tr>
              <tr><td><code>evaluation_reports</code></td><td>Scores, verified quotes, flags, and the human decision with note and who made it.</td></tr>
              <tr><td><code>jobs</code></td><td>Retrying, dead-lettering queue with an idempotency key so evaluation cannot run twice.</td></tr>
              <tr><td><code>audit_logs</code></td><td>Who did what, for decisions and administrative actions.</td></tr>
            </tbody>
          </table>
        </section>

        <section id="decisions">
          <div className="num">07</div><h2>Technology decisions</h2>
          <table>
            <thead><tr><th>Choice</th><th>Why</th></tr></thead>
            <tbody>
              <tr><td><b>Agent framework: custom state machine</b> plus typed LLM calls</td><td>The hard problems are timers, barge-in, cancellation and partially played audio. They are driven by events, not by model output, and a graph framework&apos;s checkpoints are coarser than what we must persist (for example, that 3.4 s of a 7 s utterance was played). Pydantic validates every LLM response, with one repair retry and then a deterministic fallback line. The LLM boundary stays swappable if interviews become multi-agent workflows.</td></tr>
              <tr><td><b>Voice: Gnani STT and TTS</b></td><td>Streaming WebSockets in both directions, behind a provider port so another vendor can be added.</td></tr>
              <tr><td><b>PostgreSQL only</b></td><td>Event log, leases, <code>FOR UPDATE SKIP LOCKED</code> job queue and reports in one strongly consistent store. Fewer moving parts than Redis plus Kafka plus a database.</td></tr>
              <tr><td><b>Live judge: Groq</b></td><td>Fast structured judgement of each answer. It returns data; code picks the action.</td></tr>
              <tr><td><b>Evaluator: Gemini or Groq</b></td><td>A larger model off the live path, two passes, plus a code-side quote verifier. The provider falls back automatically if a key is rejected.</td></tr>
              <tr><td><b>Web: Next.js, AudioWorklets</b></td><td>Glitch-free capture and playback and local barge-in. Plain CSS, no UI framework.</td></tr>
            </tbody>
          </table>
        </section>

        <section id="scale">
          <div className="num">08</div><h2>Operations and scale</h2>
          <div className="grid g2">
            <div className="card"><h3>Visibility</h3><p><code>/healthz</code>, <code>/readyz</code> and Prometheus <code>/metrics</code>. Per interview: response-time p50 and p95, follow-up probes, interruptions and disconnects, computed from the event log and shown in the dashboard.</p></div>
            <div className="card"><h3>Path to 10,000+ concurrent</h3><p>Stateless pods behind a WebSocket-capable load balancer, a separate worker deployment, PgBouncer, autoscaling on event-loop lag, and partitioning the event log by month. The ceiling to confirm first is the voice provider&apos;s concurrent-stream limit.</p></div>
          </div>
          <div className="note" style={{ marginTop: 16 }}><b>Honest status:</b> no load test at 10,000 concurrent interviews has been run. Capacity figures in <code>docs/SCALING.md</code> are an engineering estimate to plan from, not a measurement.</div>
        </section>

        <section id="limits">
          <div className="num">09</div><h2>Known limits</h2>
          <div className="grid g3">
            <div className="card"><h3>Free-tier hosting</h3><p>This demo sleeps when idle, so the first request can take up to a minute. Its free database is time-limited.</p></div>
            <div className="card"><h3>No partial transcripts</h3><p>The STT provider finalises after a pause, so captions of the candidate appear in segments, not word by word.</p></div>
            <div className="card"><h3>Estimates, not benchmarks</h3><p>Scale numbers are planning estimates. A person always makes the hiring decision.</p></div>
          </div>
        </section>
      </div>

      <footer><div className="wrap">Source code and full design notes: <a href={REPO}>{REPO.replace("https://", "")}</a> · <a href="/">Back to the app</a></div></footer>
    </main>
  );
}
