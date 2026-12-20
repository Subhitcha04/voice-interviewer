-- Voice Interviewer schema, Day 0. Postgres 16.
-- Applied idempotently by app.db.migrate (every statement is IF NOT EXISTS / OR REPLACE).
--
-- Deliberate cuts vs blueprint section 12 (add back when needed, not before):
--   * competencies / rubric_levels / questions tables: the published config lives in
--     interview_configs.config JSONB and is snapshotted into sessions.config_snapshot.
--     Normalised copies would be a second source of truth with no reader in P0.
--   * Row-Level Security and monthly partitioning of conversation_events: P2.
--     org_id is on every tenant table already, so RLS can be switched on without a migration of data.

CREATE EXTENSION IF NOT EXISTS pgcrypto;  -- gen_random_uuid() is core in PG13+, kept for older images

CREATE TABLE IF NOT EXISTS organizations (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name           text NOT NULL,
    retention_days int  NOT NULL DEFAULT 180 CHECK (retention_days > 0),
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS users (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id        uuid NOT NULL REFERENCES organizations(id),
    email         text NOT NULL,
    role          text NOT NULL CHECK (role IN ('admin','recruiter','reviewer')),
    password_hash text,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, email)
);

CREATE TABLE IF NOT EXISTS roles (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id     uuid NOT NULL REFERENCES organizations(id),
    title      text NOT NULL,
    status     text NOT NULL DEFAULT 'active',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS roles_org_status ON roles (org_id, status);

CREATE TABLE IF NOT EXISTS job_descriptions (
    id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id  uuid NOT NULL REFERENCES organizations(id),
    role_id uuid NOT NULL REFERENCES roles(id),
    version int  NOT NULL,
    text    text NOT NULL,
    UNIQUE (role_id, version)
);

CREATE TABLE IF NOT EXISTS interview_configs (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id         uuid NOT NULL REFERENCES organizations(id),
    role_id        uuid NOT NULL REFERENCES roles(id),
    version        int  NOT NULL,
    config         jsonb NOT NULL,
    rubric_version text NOT NULL,
    status         text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published')),
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (role_id, version)
);

-- Published configs are immutable: a running or finished interview must never change under a recruiter's feet.
CREATE OR REPLACE FUNCTION forbid_published_config_edit() RETURNS trigger AS $$
BEGIN
    IF OLD.status = 'published' AND (NEW.config IS DISTINCT FROM OLD.config
                                     OR NEW.rubric_version IS DISTINCT FROM OLD.rubric_version) THEN
        RAISE EXCEPTION 'published interview_configs are immutable (id=%)', OLD.id;
    END IF;
    RETURN NEW;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_config_immutable ON interview_configs;
CREATE TRIGGER trg_config_immutable BEFORE UPDATE ON interview_configs
    FOR EACH ROW EXECUTE FUNCTION forbid_published_config_edit();

CREATE TABLE IF NOT EXISTS candidates (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id     uuid NOT NULL REFERENCES organizations(id),
    name       text,
    email      text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, email)
);

CREATE TABLE IF NOT EXISTS invitations (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id       uuid NOT NULL REFERENCES organizations(id),
    candidate_id uuid NOT NULL REFERENCES candidates(id),
    config_id    uuid NOT NULL REFERENCES interview_configs(id),
    token_hash   text NOT NULL UNIQUE,          -- SHA-256 of a 256-bit random token; the token itself is never stored
    expires_at   timestamptz NOT NULL,
    revoked_at   timestamptz,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS invitations_org_exp ON invitations (org_id, expires_at);

-- `state` is the FSM state (section 10). Terminal states: COMPLETED, ABANDONED, CONSENT_DECLINED.
CREATE TABLE IF NOT EXISTS sessions (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id             uuid NOT NULL REFERENCES organizations(id),
    invitation_id      uuid NOT NULL REFERENCES invitations(id),
    state              text NOT NULL DEFAULT 'CREATED',
    resume_state       text,
    config_snapshot    jsonb NOT NULL DEFAULT '{}'::jsonb,
    current_question_id text,
    probe_depth        int  NOT NULL DEFAULT 0,
    coverage           jsonb NOT NULL DEFAULT '{}'::jsonb,
    time_used_ms       bigint NOT NULL DEFAULT 0,
    pause_total_ms     bigint NOT NULL DEFAULT 0,
    timers             jsonb NOT NULL DEFAULT '{}'::jsonb,   -- absolute deadlines, re-armed after takeover
    generation_epoch   int  NOT NULL DEFAULT 0,
    last_seq           bigint NOT NULL DEFAULT 0,
    version            bigint NOT NULL DEFAULT 0,
    lease_owner        text,
    lease_epoch        bigint NOT NULL DEFAULT 0,
    lease_expires_at   timestamptz,
    resume_token_hash  text,
    modality           text NOT NULL DEFAULT 'voice' CHECK (modality IN ('voice','text')),
    recording_keys     jsonb NOT NULL DEFAULT '{}'::jsonb,
    started_at         timestamptz,
    completed_at       timestamptz,
    created_at         timestamptz NOT NULL DEFAULT now()
);
-- At most ONE live session per invitation => refresh / second tab resumes instead of forking (Scenario E).
CREATE UNIQUE INDEX IF NOT EXISTS sessions_one_active_per_invitation
    ON sessions (invitation_id) WHERE state NOT IN ('COMPLETED','ABANDONED','CONSENT_DECLINED');
CREATE INDEX IF NOT EXISTS sessions_lease_scan ON sessions (state, lease_expires_at);
CREATE INDEX IF NOT EXISTS sessions_org_completed ON sessions (org_id, completed_at);

CREATE TABLE IF NOT EXISTS consents (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id           uuid NOT NULL REFERENCES sessions(id),
    org_id               uuid NOT NULL REFERENCES organizations(id),
    disclosure_version   text NOT NULL,
    disclosure_text_hash text NOT NULL,
    granted              boolean NOT NULL,
    ip_hash              text,
    user_agent           text,
    created_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (session_id, disclosure_version)
);
CREATE OR REPLACE FUNCTION forbid_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% on % is not allowed (append-only)', TG_OP, TG_TABLE_NAME;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_consents_append_only ON consents;
CREATE TRIGGER trg_consents_append_only BEFORE UPDATE OR DELETE ON consents
    FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- The single source of truth for recovery. seq is allocated from sessions.last_seq in the same txn.
CREATE TABLE IF NOT EXISTS conversation_events (
    session_id      uuid   NOT NULL REFERENCES sessions(id),
    seq             bigint NOT NULL,
    event_id        uuid   NOT NULL DEFAULT gen_random_uuid(),
    client_event_id uuid,
    type            text   NOT NULL,
    payload         jsonb  NOT NULL DEFAULT '{}'::jsonb,
    generation_epoch int   NOT NULL DEFAULT 0,
    lease_epoch     bigint NOT NULL DEFAULT 0,
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, seq),
    UNIQUE (event_id)
);
-- Idempotent client retries: a resend after reconnect hits this and returns the original seq.
CREATE UNIQUE INDEX IF NOT EXISTS events_client_event_id
    ON conversation_events (client_event_id) WHERE client_event_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS transcript_segments (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id    uuid NOT NULL REFERENCES sessions(id),
    org_id        uuid NOT NULL REFERENCES organizations(id),
    speaker       text NOT NULL CHECK (speaker IN ('candidate','agent')),
    question_id   text,
    text          text NOT NULL,
    planned_text  text,                  -- agent only: what we meant to say (text = what was heard)
    start_ms      bigint NOT NULL,       -- our own audio clock; Gnani gives only audio_duration_ms
    end_ms        bigint NOT NULL,
    provider      text,
    quality_flags jsonb NOT NULL DEFAULT '[]'::jsonb,
    sealed        boolean NOT NULL DEFAULT false,
    created_at    timestamptz NOT NULL DEFAULT now(),
    CHECK (end_ms >= start_ms)
);
CREATE INDEX IF NOT EXISTS segments_session_start ON transcript_segments (session_id, start_ms);
CREATE OR REPLACE FUNCTION forbid_sealed_segment_change() RETURNS trigger AS $$
BEGIN
    IF OLD.sealed THEN
        RAISE EXCEPTION 'transcript segment % is sealed', OLD.id;
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_segments_sealed ON transcript_segments;
CREATE TRIGGER trg_segments_sealed BEFORE UPDATE OR DELETE ON transcript_segments
    FOR EACH ROW EXECUTE FUNCTION forbid_sealed_segment_change();

CREATE TABLE IF NOT EXISTS answers (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id   uuid NOT NULL REFERENCES sessions(id),
    org_id       uuid NOT NULL REFERENCES organizations(id),
    question_id  text NOT NULL,
    segment_ids  uuid[] NOT NULL DEFAULT '{}',
    committed_at timestamptz NOT NULL DEFAULT now(),
    judgment     jsonb,
    UNIQUE (session_id, question_id)
);

-- One agent response per candidate answer, ever. A retried decision cannot speak twice.
CREATE TABLE IF NOT EXISTS agent_turns (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id            uuid NOT NULL REFERENCES sessions(id),
    org_id                uuid NOT NULL REFERENCES organizations(id),
    responds_to_answer_id uuid NOT NULL REFERENCES answers(id),
    action                text NOT NULL,
    utterance_id          text NOT NULL,
    spoken_text           text,
    played_ms             bigint,
    generation_epoch      int NOT NULL DEFAULT 0,
    created_at            timestamptz NOT NULL DEFAULT now(),
    UNIQUE (session_id, responds_to_answer_id)
);

CREATE TABLE IF NOT EXISTS evaluation_reports (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id     uuid NOT NULL REFERENCES sessions(id),
    org_id         uuid NOT NULL REFERENCES organizations(id),
    rubric_version text NOT NULL,
    prompt_version text NOT NULL,
    report         jsonb NOT NULL,
    status         text NOT NULL DEFAULT 'draft',
    human_decision text,
    decided_by     uuid REFERENCES users(id),
    decided_at     timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (session_id, rubric_version)   -- re-running evaluation upserts, never duplicates
);

CREATE TABLE IF NOT EXISTS evidence_items (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    report_id      uuid NOT NULL REFERENCES evaluation_reports(id) ON DELETE CASCADE,
    org_id         uuid NOT NULL REFERENCES organizations(id),
    competency_key text NOT NULL,
    segment_id     uuid NOT NULL REFERENCES transcript_segments(id),
    quote          text NOT NULL,
    char_start     int  NOT NULL,
    char_end       int  NOT NULL,
    polarity       text NOT NULL CHECK (polarity IN ('positive','negative')),
    verified       boolean NOT NULL,
    -- Unverified items may be stored for the fabrication counter, but must never be reportable.
    CHECK (char_end > char_start)
);

CREATE TABLE IF NOT EXISTS jobs (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind            text NOT NULL,
    payload         jsonb NOT NULL DEFAULT '{}'::jsonb,
    status          text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','done','dead')),
    attempts        int  NOT NULL DEFAULT 0,
    max_attempts    int  NOT NULL DEFAULT 3,
    locked_by       text,
    locked_until    timestamptz,
    idempotency_key text NOT NULL UNIQUE,   -- kind:session_id:rubric_version
    last_error      text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz
);
CREATE INDEX IF NOT EXISTS jobs_claim ON jobs (status, locked_until, created_at);

CREATE TABLE IF NOT EXISTS turn_metrics (
    session_id    uuid NOT NULL REFERENCES sessions(id),
    turn_no       int  NOT NULL,
    vad_ms        int, stt_ms int, hold_ms int, llm_ms int, tts_first_chunk_ms int, playout_ms int,
    perceived_ms  int,
    hold_rule     text,
    provider      text,
    gen_epoch     int,
    created_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, turn_no)
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id     uuid NOT NULL REFERENCES organizations(id),
    actor      text NOT NULL,
    action     text NOT NULL,
    target     text,
    diff       jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_org_time ON audit_logs (org_id, created_at);
DROP TRIGGER IF EXISTS trg_audit_append_only ON audit_logs;
CREATE TRIGGER trg_audit_append_only BEFORE UPDATE OR DELETE ON audit_logs
    FOR EACH ROW EXECUTE FUNCTION forbid_mutation();

-- ---- S7 product additions (all additive + idempotent) -------------------------------------------------------------
ALTER TABLE interview_configs ADD COLUMN IF NOT EXISTS accepting boolean NOT NULL DEFAULT true;   -- recruiter can close the link
ALTER TABLE evaluation_reports ADD COLUMN IF NOT EXISTS decision_note text;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS candidate_id uuid REFERENCES candidates(id);
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS config_id uuid REFERENCES interview_configs(id);
CREATE INDEX IF NOT EXISTS sessions_config ON sessions (config_id, created_at);
CREATE INDEX IF NOT EXISTS sessions_candidate_config ON sessions (candidate_id, config_id);

-- A candidate who finished can rate the experience once; the recruiter side never sees who said what beyond the session.
CREATE TABLE IF NOT EXISTS session_feedback (
    session_id uuid PRIMARY KEY REFERENCES sessions(id),
    org_id     uuid NOT NULL REFERENCES organizations(id),
    rating     int  NOT NULL CHECK (rating BETWEEN 1 AND 5),
    comment    text NOT NULL DEFAULT '' CHECK (length(comment) <= 2000),
    created_at timestamptz NOT NULL DEFAULT now()
);
