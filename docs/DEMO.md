# Demo and verification guide

Windows / PowerShell. Replace paths with yours.

## 0. One-time setup

```powershell
cd C:\cit\voice-interviewer
docker compose up -d db                      # Postgres on 5432 (change the port in docker-compose.yml if taken)
Copy-Item .env.example .env                  # then edit .env: GNANI_API_KEY, GROQ_API_KEY, SESSION_TOKEN_SECRET, RECRUITER_TOKEN
cd apps\api
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
cd ..\web
Copy-Item .env.local.example .env.local      # NEXT_PUBLIC_API_URL=http://localhost:8000 (change if your API port differs)
npm install
```

Generate a secret: `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Never paste keys into chat or commit `.env`.

## 1. Prove the code before you trust it (no keys, no internet)

```powershell
cd C:\cit\voice-interviewer\apps\api
$env:TEST_DATABASE_URL = "postgresql://interviewer:interviewer@localhost:5432/interviewer_test"   # create that database first, or skip this line
python -m pytest -q                                   # ~350 tests; the DB-marked ones skip without TEST_DATABASE_URL
python -m scripts.e2e_local                           # whole product against a fake provider: interview -> report. Needs Postgres (E2E_DATABASE_URL)
python -m scripts.e2e_local --drill reconnect         # connection drops mid-answer
python -m scripts.e2e_local --drill takeover          # second tab takes over
python -m scripts.e2e_local --drill redeploy          # server restarts mid-interview
python -m scripts.e2e_local --sessions 25             # 25 interviews at once
cd ..\web ; npm test ; npm run typecheck
```

`e2e_local` creates its own database `interviewer_e2e` (set `E2E_DATABASE_URL` if your credentials differ) and exits non-zero on any failure.

## 2. Run the real thing

Three terminals.

```powershell
# API (+ evaluation worker). Keys come from .env
cd C:\cit\voice-interviewer\apps\api ; .\.venv\Scripts\Activate.ps1
python -m uvicorn app.main:app --port 8000

# Web
cd C:\cit\voice-interviewer\apps\web
npm run dev
```

Open `http://localhost:8000/readyz`: it must say `"ready": true`. If not, the JSON names what is missing.

## 3. The three-minute walkthrough

1. **Recruiter.** Open `http://localhost:3000`, sign in with your `RECRUITER_TOKEN`.
2. *New interview*: title "Backend Engineer", 25 minutes, criteria "API design" and "Debugging". *Draft interview*, adjust a question,
   *Publish*. Copy the link.
3. **Candidate** (use a private window, headphones on). Open the link. Enter a name and email. Read the AI disclosure; note
   *I agree* is disabled until you tick the box, and *I do not consent* ends the session with nothing recorded. Mic check, *Begin*.
4. Answer the first question out loud for ~1 minute with specifics. Talk **over** the interviewer once to test interruption.
   Refresh the page mid-answer: reopen the link, *Continue interview*; you are welcomed back and the question is repeated.
5. Finish the interview. Rate it on the thank-you page. Reload: you land on the thank-you page, not a new interview.
6. **Recruiter** again: the interview page shows the candidate. When the status becomes *Ready to review*, open it:
   the suggestion, a score per criterion, and **quotes that link to the transcript line**. Press Advance/Hold/Reject with a note.
7. Dashboard: response-time p50/p95, completion, disconnects.

A competency says *Not enough evidence* unless the candidate spoke for at least 45 seconds on it and at least two quotes verify. That
is intentional: a one-line answer must not produce a score.

## 4. Real-provider check (do this before any candidate)

The fake provider proves plumbing. These are the things only real keys can show; write the result down:

- [ ] `GET /readyz` true; `GNANI_API_KEY` and `GROQ_API_KEY` present, no key appears in the API log.
- [ ] Time from "I stopped talking" to "the interviewer starts" feels natural (the dashboard p50 after 5 interviews; target < 1.2 s).
- [ ] The first words of every interviewer line are audible on **wired headphones and on laptop speakers** (open item from S5).
- [ ] No echo loop on laptop speakers; talk over the interviewer, it stops within ~half a second.
- [ ] A 25-minute interview completes; a quote in the report is really in the transcript at that time.
- [ ] Kill the API (Ctrl+C) mid-answer and start it again within 30 s: the candidate resumes.
- [ ] Gemini evaluation works with your key (or confirm the Groq fallback produced the report: the report lists the model used).
