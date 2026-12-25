-- Complete schema: all migrations in order. The source of truth is backend/migrations/sql.

--
-- Conventions
--   * Every tenant-owned table has tenant_id and row-level security.
--   * Parents expose UNIQUE (tenant_id, id); children use composite foreign keys,
--     so a row cannot reference another tenant's row even if application code is wrong.
--   * Money is integer minor units plus an ISO 4217 currency.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS citext;

-- ---------------------------------------------------------------- platform
CREATE TABLE tenants (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  slug        citext NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,48}[a-z0-9]$'),
  name        text   NOT NULL,
  status      text   NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended')),
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE platform_admins (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email          citext NOT NULL UNIQUE,
  password_hash  text   NOT NULL,
  is_active      boolean NOT NULL DEFAULT true,
  created_at     timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- tenancy and identity
CREATE TABLE tenant_settings (
  tenant_id                 uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
  disabled_tools            text[] NOT NULL DEFAULT '{}'
                            CHECK (NOT ('escalate_to_human' = ANY (disabled_tools))),
  agent_refund_limit_minor  bigint NOT NULL DEFAULT 5000 CHECK (agent_refund_limit_minor >= 0),
  daily_token_budget        bigint NOT NULL DEFAULT 2000000 CHECK (daily_token_budget >= 0),
  retention_days            int    NOT NULL DEFAULT 365 CHECK (retention_days BETWEEN 30 AND 3650),
  updated_at                timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE workspaces (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name        text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, name)
);

CREATE TABLE customers (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  external_ref  text,                       -- ID in the CRM
  display_name  text NOT NULL,
  email         citext NOT NULL,
  tier          text NOT NULL DEFAULT 'standard' CHECK (tier IN ('standard','priority')),
  erased_at     timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, email),
  UNIQUE (tenant_id, external_ref)
);

CREATE TABLE users (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id      uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  email          citext NOT NULL,
  display_name   text NOT NULL,
  password_hash  text NOT NULL,
  role           text NOT NULL CHECK (role IN ('customer','agent','manager','admin')),
  customer_id    uuid,
  is_active      boolean NOT NULL DEFAULT true,
  last_login_at  timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, email),
  UNIQUE (tenant_id, customer_id),
  FOREIGN KEY (tenant_id, customer_id) REFERENCES customers (tenant_id, id),
  CHECK ((role = 'customer') = (customer_id IS NOT NULL))
);

CREATE TABLE workspace_members (
  tenant_id     uuid NOT NULL,
  workspace_id  uuid NOT NULL,
  user_id       uuid NOT NULL,
  PRIMARY KEY (tenant_id, workspace_id, user_id),
  FOREIGN KEY (tenant_id, workspace_id) REFERENCES workspaces (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, user_id)      REFERENCES users (tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE invitations (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  email        citext NOT NULL,
  role         text NOT NULL CHECK (role IN ('agent','manager','admin')),
  workspace_id uuid NOT NULL,
  token_hash   bytea NOT NULL UNIQUE,
  invited_by   uuid NOT NULL,
  expires_at   timestamptz NOT NULL,
  accepted_at  timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, invited_by)   REFERENCES users (tenant_id, id),
  FOREIGN KEY (tenant_id, workspace_id) REFERENCES workspaces (tenant_id, id) ON DELETE CASCADE
);

-- One row per refresh token. Rotation adds a row to the same family;
-- presenting a used token revokes the family.
CREATE TABLE sessions (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    uuid NOT NULL,
  user_id      uuid NOT NULL,
  family_id    uuid NOT NULL,
  token_hash   bytea NOT NULL UNIQUE,
  user_agent   text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  expires_at   timestamptz NOT NULL,
  used_at      timestamptz,
  revoked_at   timestamptz,
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX sessions_family_idx ON sessions (tenant_id, family_id);

CREATE TABLE email_verifications (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL,
  user_id     uuid NOT NULL,
  token_hash  bytea NOT NULL UNIQUE,
  expires_at  timestamptz NOT NULL,
  used_at     timestamptz,
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE
);

-- Replays the first response when a client repeats a request with the same key.
CREATE TABLE idempotency_keys (
  tenant_id        uuid NOT NULL,
  user_id          uuid NOT NULL,
  key              text NOT NULL CHECK (length(key) BETWEEN 8 AND 128),
  request_hash     bytea NOT NULL,          -- same key with a different body is rejected
  response_status  int,
  response_body    jsonb,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, user_id, key),
  FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE
);

-- ---------------------------------------------------------------- knowledge
CREATE TABLE documents (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id           uuid NOT NULL,
  workspace_id        uuid NOT NULL,
  title               text NOT NULL,
  category            text NOT NULL DEFAULT 'general'
                      CHECK (category IN ('general','shipping','returns','refunds','subscription','product')),
  visibility          text NOT NULL DEFAULT 'internal' CHECK (visibility IN ('public','internal')),
  current_version_id  uuid,                 -- the version used by retrieval
  created_by          uuid NOT NULL,
  created_at          timestamptz NOT NULL DEFAULT now(),
  deleted_at          timestamptz,
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, workspace_id) REFERENCES workspaces (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, created_by)   REFERENCES users (tenant_id, id)
);
CREATE INDEX documents_live_idx ON documents (tenant_id, workspace_id, visibility) WHERE deleted_at IS NULL;

CREATE TABLE document_versions (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id       uuid NOT NULL,
  document_id     uuid NOT NULL,
  version_no      int  NOT NULL CHECK (version_no > 0),
  file_name       text NOT NULL,
  media_type      text NOT NULL,
  size_bytes      bigint NOT NULL CHECK (size_bytes BETWEEN 1 AND 20971520),
  sha256          bytea NOT NULL,
  storage_key     text NOT NULL,
  status          text NOT NULL DEFAULT 'queued'
                  CHECK (status IN ('queued','extracting','chunking','embedding','ready','failed')),
  failure_code    text,
  failure_detail  text,
  chunk_count     int,
  metadata        jsonb NOT NULL DEFAULT '{}',
  created_at      timestamptz NOT NULL DEFAULT now(),
  ready_at        timestamptz,
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, document_id, id),
  UNIQUE (tenant_id, document_id, version_no),
  FOREIGN KEY (tenant_id, document_id) REFERENCES documents (tenant_id, id) ON DELETE CASCADE,
  CHECK ((status = 'failed') = (failure_code IS NOT NULL))
);
-- The live version must belong to the same document.
ALTER TABLE documents ADD CONSTRAINT documents_current_version_fk
  FOREIGN KEY (tenant_id, id, current_version_id)
  REFERENCES document_versions (tenant_id, document_id, id) DEFERRABLE INITIALLY DEFERRED;

CREATE TABLE chunks (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     uuid NOT NULL,
  version_id    uuid NOT NULL,
  ordinal       int  NOT NULL,
  heading_path  text,
  page          int,
  content       text NOT NULL,
  token_count   int  NOT NULL CHECK (token_count > 0),
  search        tsvector GENERATED ALWAYS AS (
                  setweight(to_tsvector('english', coalesce(heading_path, '')), 'A') ||
                  setweight(to_tsvector('english', content), 'B')) STORED,
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, version_id, ordinal),
  FOREIGN KEY (tenant_id, version_id) REFERENCES document_versions (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX chunks_search_idx ON chunks USING gin (search);

-- Separate from chunks so a new embedding model can be built alongside the old one.
CREATE TABLE chunk_embeddings (
  tenant_id  uuid NOT NULL,
  chunk_id   uuid NOT NULL,
  model      text NOT NULL,
  embedding  vector(384) NOT NULL,
  PRIMARY KEY (tenant_id, chunk_id, model),
  FOREIGN KEY (tenant_id, chunk_id) REFERENCES chunks (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX chunk_embeddings_hnsw_idx ON chunk_embeddings USING hnsw (embedding vector_cosine_ops);

-- ---------------------------------------------------------------- conversations
CREATE TABLE conversations (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id         uuid NOT NULL,
  workspace_id      uuid NOT NULL,
  customer_id       uuid NOT NULL,
  subject           text,
  status            text NOT NULL DEFAULT 'ai_active'
                    CHECK (status IN ('ai_active','waiting_for_human','human_active','resolved','closed')),
  assigned_to       uuid,
  origin            text NOT NULL DEFAULT 'live' CHECK (origin IN ('live','seed','eval','loadtest')),
  last_seq          bigint NOT NULL DEFAULT 0,
  summary           text,
  summary_upto_seq  bigint NOT NULL DEFAULT 0,
  created_at        timestamptz NOT NULL DEFAULT now(),
  resolved_at       timestamptz,
  reopened_count    int NOT NULL DEFAULT 0,
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, workspace_id) REFERENCES workspaces (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, customer_id)  REFERENCES customers (tenant_id, id),
  FOREIGN KEY (tenant_id, assigned_to)  REFERENCES users (tenant_id, id),
  CHECK (status <> 'human_active' OR assigned_to IS NOT NULL)
);
CREATE INDEX conversations_queue_idx    ON conversations (tenant_id, workspace_id, status, created_at);
CREATE INDEX conversations_customer_idx ON conversations (tenant_id, customer_id, created_at DESC);

CREATE TABLE messages (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL,
  conversation_id  uuid NOT NULL,
  seq              bigint NOT NULL,          -- order, and cursor for reconnects
  author           text NOT NULL CHECK (author IN ('customer','ai','agent','system')),
  author_user_id   uuid,
  content          text NOT NULL CHECK (length(content) BETWEEN 1 AND 8000),
  client_key       uuid,                     -- makes a resend harmless
  created_at       timestamptz NOT NULL DEFAULT now(),
  search           tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, conversation_id, seq),
  UNIQUE (tenant_id, conversation_id, client_key),
  FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, author_user_id)  REFERENCES users (tenant_id, id),
  CHECK (author <> 'agent' OR author_user_id IS NOT NULL)
);
CREATE INDEX messages_search_idx ON messages USING gin (search);

CREATE TABLE feedback (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL,
  conversation_id  uuid NOT NULL,
  message_id       uuid,                     -- null means the whole conversation
  rating           int CHECK (rating BETWEEN 1 AND 5),
  is_helpful       boolean,
  comment          text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE NULLS NOT DISTINCT (tenant_id, conversation_id, message_id),
  FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, message_id)      REFERENCES messages (tenant_id, id) ON DELETE CASCADE,
  CHECK (rating IS NOT NULL OR is_helpful IS NOT NULL)
);

-- ---------------------------------------------------------------- AI turns
CREATE TABLE agent_turns (
  id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id            uuid NOT NULL,
  conversation_id      uuid NOT NULL,
  trigger_message_id   uuid NOT NULL,
  reply_message_id     uuid,
  correlation_id       uuid NOT NULL,
  status               text NOT NULL DEFAULT 'queued'
                       CHECK (status IN ('queued','running','answered','no_answer','escalated','discarded','failed')),
  confidence           text CHECK (confidence IN ('high','medium','low')),
  confidence_signals   jsonb NOT NULL DEFAULT '{}',
  verification         jsonb NOT NULL DEFAULT '{}',
  prompt_version       text,
  started_at           timestamptz,
  finished_at          timestamptz,
  created_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, trigger_message_id),    -- one turn per customer message
  FOREIGN KEY (tenant_id, conversation_id)    REFERENCES conversations (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, trigger_message_id) REFERENCES messages (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, reply_message_id)   REFERENCES messages (tenant_id, id) ON DELETE CASCADE
);
-- At most one running turn per conversation.
CREATE UNIQUE INDEX agent_turns_one_running_idx ON agent_turns (tenant_id, conversation_id) WHERE status = 'running';

-- Metadata only: prompts and completions are not stored here.
CREATE TABLE llm_calls (
  id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id            uuid NOT NULL,
  turn_id              uuid NOT NULL,
  purpose              text NOT NULL CHECK (purpose IN ('rewrite','agent','verify','summarize')),
  provider             text NOT NULL,
  model                text NOT NULL,
  input_tokens         int NOT NULL DEFAULT 0,
  cached_input_tokens  int NOT NULL DEFAULT 0,
  output_tokens        int NOT NULL DEFAULT 0,
  estimated_cost_usd   numeric(12,6),
  price_table_version  text,
  latency_ms           int NOT NULL,
  stop_reason          text,
  error_code           text,
  created_at           timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, turn_id) REFERENCES agent_turns (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX llm_calls_usage_idx ON llm_calls (tenant_id, created_at);

-- The snapshot keeps an old answer explainable after its document is deleted.
CREATE TABLE message_sources (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL,
  message_id       uuid NOT NULL,
  label            text NOT NULL,
  chunk_id         uuid,
  document_title   text NOT NULL,
  version_no       int  NOT NULL,
  excerpt          text NOT NULL,
  rerank_score     real,
  UNIQUE (tenant_id, message_id, label),
  FOREIGN KEY (tenant_id, message_id) REFERENCES messages (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, chunk_id)   REFERENCES chunks (tenant_id, id) ON DELETE SET NULL (chunk_id)
);

CREATE TABLE tool_calls (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id          uuid NOT NULL,
  turn_id            uuid NOT NULL,
  tool_name          text NOT NULL,
  risk               text NOT NULL CHECK (risk IN ('read','write','sensitive')),
  arguments          jsonb NOT NULL,          -- redacted
  permission_result  text NOT NULL CHECK (permission_result IN ('allowed','denied','approval_required')),
  denial_reason      text,
  status             text NOT NULL CHECK (status IN ('running','succeeded','failed','denied','unknown')),
  result             jsonb,                   -- redacted and size-limited
  error_code         text,
  attempts           int NOT NULL DEFAULT 0,
  idempotency_key    text,
  duration_ms        int,
  created_at         timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, idempotency_key),
  FOREIGN KEY (tenant_id, turn_id) REFERENCES agent_turns (tenant_id, id) ON DELETE CASCADE,
  CHECK (risk = 'read' OR status = 'denied' OR idempotency_key IS NOT NULL)
);
CREATE INDEX tool_calls_turn_idx ON tool_calls (tenant_id, turn_id);

-- ---------------------------------------------------------------- tickets and escalation
CREATE TABLE tickets (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL,
  workspace_id     uuid NOT NULL,
  number           bigint GENERATED ALWAYS AS IDENTITY,
  conversation_id  uuid,
  customer_id      uuid NOT NULL,
  subject          text NOT NULL,
  description      text NOT NULL,
  category         text NOT NULL,
  priority         text NOT NULL DEFAULT 'normal' CHECK (priority IN ('low','normal','high','urgent')),
  status           text NOT NULL DEFAULT 'open'
                   CHECK (status IN ('open','in_progress','pending_customer','resolved','closed')),
  assigned_to      uuid,
  created_by       text NOT NULL CHECK (created_by IN ('ai','agent','customer','system')),
  external_ref     text,
  sync_status      text NOT NULL DEFAULT 'pending' CHECK (sync_status IN ('pending','synced','failed')),
  version          int NOT NULL DEFAULT 1,    -- optimistic locking
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  resolved_at      timestamptz,
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, number),
  FOREIGN KEY (tenant_id, workspace_id)    REFERENCES workspaces (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations (tenant_id, id),
  FOREIGN KEY (tenant_id, customer_id)     REFERENCES customers (tenant_id, id),
  FOREIGN KEY (tenant_id, assigned_to)     REFERENCES users (tenant_id, id)
);
CREATE INDEX tickets_list_idx ON tickets (tenant_id, workspace_id, status, priority, created_at);
CREATE UNIQUE INDEX tickets_one_open_per_conversation_idx ON tickets (tenant_id, conversation_id)
  WHERE status NOT IN ('resolved','closed');

CREATE TABLE ticket_events (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id      uuid NOT NULL,
  ticket_id      uuid NOT NULL,
  actor_type     text NOT NULL CHECK (actor_type IN ('user','ai','system')),
  actor_user_id  uuid,
  kind           text NOT NULL CHECK (kind IN ('created','status','priority','assignment','comment','sync')),
  data           jsonb NOT NULL DEFAULT '{}',
  created_at     timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, ticket_id)     REFERENCES tickets (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, actor_user_id) REFERENCES users (tenant_id, id)
);
CREATE INDEX ticket_events_idx ON ticket_events (tenant_id, ticket_id, created_at);

-- Separate table, so a customer-facing message query can never return a note.
CREATE TABLE internal_notes (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL,
  conversation_id  uuid NOT NULL,
  author_user_id   uuid NOT NULL,
  content          text NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, author_user_id)  REFERENCES users (tenant_id, id)
);

CREATE TABLE escalations (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL,
  conversation_id  uuid NOT NULL,
  turn_id          uuid,
  reason_code      text NOT NULL CHECK (reason_code IN (
                     'customer_requested','safety_or_legal','high_priority_complaint','insufficient_evidence',
                     'verification_failed','conflicting_policy','approval_required','restricted_request',
                     'repeated_failure','budget_exhausted')),
  priority         text NOT NULL CHECK (priority IN ('normal','high','urgent')),
  summary          text NOT NULL,
  status           text NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting','claimed','resolved')),
  claimed_by       uuid,
  claimed_at       timestamptz,
  resolved_at      timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, turn_id)         REFERENCES agent_turns (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, claimed_by)      REFERENCES users (tenant_id, id),
  CHECK (status <> 'claimed' OR claimed_by IS NOT NULL)
);
CREATE INDEX escalations_queue_idx ON escalations (tenant_id, priority, created_at) WHERE status = 'waiting';

CREATE TABLE approvals (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id          uuid NOT NULL,
  conversation_id    uuid NOT NULL,
  tool_call_id       uuid,                    -- set when the AI asked
  requested_by       uuid,                    -- set when a person asked
  action             text NOT NULL CHECK (action IN ('refund')),
  order_number       text NOT NULL,
  payload            jsonb NOT NULL,          -- exactly what will run; never edited
  amount_minor       bigint NOT NULL CHECK (amount_minor > 0),
  currency           char(3) NOT NULL,
  status             text NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending','approved','rejected','expired','executing','executed','failed')),
  decided_by         uuid,
  decided_at         timestamptz,
  decision_reason    text,
  expires_at         timestamptz NOT NULL,
  external_ref       text,
  failure_code       text,
  created_at         timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations (tenant_id, id),
  FOREIGN KEY (tenant_id, tool_call_id)    REFERENCES tool_calls (tenant_id, id),
  FOREIGN KEY (tenant_id, requested_by)    REFERENCES users (tenant_id, id),
  FOREIGN KEY (tenant_id, decided_by)      REFERENCES users (tenant_id, id),
  CHECK ((tool_call_id IS NULL) <> (requested_by IS NULL)),
  -- The database refuses a refund that nobody approved, or that was self-approved.
  CONSTRAINT approvals_human_decision CHECK (
    status IN ('pending','expired') OR (decided_by IS NOT NULL AND decided_at IS NOT NULL)),
  CONSTRAINT approvals_no_self_approval CHECK (decided_by IS DISTINCT FROM requested_by OR decided_by IS NULL)
);
CREATE INDEX approvals_pending_idx ON approvals (tenant_id, created_at) WHERE status = 'pending';
-- One refund in flight per order.
CREATE UNIQUE INDEX approvals_one_active_per_order_idx ON approvals (tenant_id, order_number)
  WHERE status IN ('pending','approved','executing');

-- ---------------------------------------------------------------- operations
CREATE TABLE audit_log (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id        uuid NOT NULL REFERENCES tenants(id),
  occurred_at      timestamptz NOT NULL DEFAULT now(),
  correlation_id   uuid NOT NULL,
  actor_type       text NOT NULL CHECK (actor_type IN ('user','ai','system','platform_admin')),
  actor_id         uuid,
  action           text NOT NULL,
  resource_type    text NOT NULL,
  resource_id      text,
  outcome          text NOT NULL CHECK (outcome IN ('success','denied','failure')),
  detail           jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX audit_time_idx        ON audit_log (tenant_id, occurred_at DESC);
CREATE INDEX audit_correlation_idx ON audit_log (tenant_id, correlation_id);

CREATE TABLE jobs (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  kind            text NOT NULL CHECK (kind IN (
                    'agent_turn','ingest_document','purge_document','execute_refund','sync_ticket',
                    'summarize','close_conversations','expire_approvals','apply_retention')),
  payload         jsonb NOT NULL,             -- IDs only, no customer content
  dedupe_key      text,
  status          text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','done','dead')),
  priority        int NOT NULL DEFAULT 100,   -- lower runs first; chat before ingestion
  attempts        int NOT NULL DEFAULT 0,
  max_attempts    int NOT NULL DEFAULT 5,
  run_after       timestamptz NOT NULL DEFAULT now(),
  lease_until     timestamptz,
  correlation_id  uuid NOT NULL,
  last_error      text,
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, kind, dedupe_key)
);
CREATE INDEX jobs_ready_idx ON jobs (priority, run_after) WHERE status IN ('queued','running');

-- ---------------------------------------------------------------- roles and row-level security
-- Owner:         runs migrations only.
-- app_user:      the API. Not the owner and no BYPASSRLS.
-- job_claimer:   may see the jobs table across tenants, and nothing else.
-- worker_user:   the worker; app_user plus job_claimer.
-- platform_user: platform administration; no access to tenant content.
-- Roles are created without login. Deployment enables login and sets passwords.
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['app_user','job_claimer','worker_user','platform_user'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I NOLOGIN', r);
    END IF;
  END LOOP;
END $$;
GRANT app_user, job_claimer TO worker_user;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_user;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO app_user;
REVOKE UPDATE, DELETE ON audit_log FROM app_user;                -- append-only
REVOKE ALL ON platform_admins FROM app_user;                     -- separate login path
REVOKE INSERT, UPDATE, DELETE ON tenants FROM app_user;          -- slug lookup only
GRANT SELECT, UPDATE ON jobs TO job_claimer;
GRANT SELECT ON platform_admins, tenants, jobs TO platform_user;
GRANT UPDATE (status) ON tenants TO platform_user;
GRANT INSERT ON audit_log TO platform_user;                      -- write only, cannot read
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO platform_user;

-- Returns NULL when no tenant is set, so queries match nothing: fail closed.
CREATE FUNCTION current_tenant() RETURNS uuid LANGUAGE sql STABLE
  RETURN nullif(current_setting('app.tenant_id', true), '')::uuid;

-- Registration is the only way the application can create a tenant.
CREATE FUNCTION register_tenant(p_slug citext, p_name text) RETURNS uuid
  LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ INSERT INTO tenants (slug, name) VALUES (p_slug, p_name) RETURNING id $$;
REVOKE ALL ON FUNCTION register_tenant(citext, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION register_tenant(citext, text) TO app_user;

DO $$
DECLARE t text;
BEGIN
  FOR t IN
    SELECT c.table_name FROM information_schema.columns c
    WHERE c.table_schema = 'public' AND c.column_name = 'tenant_id'
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY tenant_isolation ON %I TO app_user
                    USING (tenant_id = current_tenant())
                    WITH CHECK (tenant_id = current_tenant())', t);
  END LOOP;
END $$;

CREATE POLICY claim_jobs ON jobs TO job_claimer USING (true) WITH CHECK (true);
CREATE POLICY platform_jobs  ON jobs      FOR SELECT TO platform_user USING (true);
CREATE POLICY platform_audit ON audit_log FOR INSERT TO platform_user WITH CHECK (actor_type = 'platform_admin');

-- A conversation is handed over at most once at a time.
CREATE UNIQUE INDEX escalations_one_open_idx ON escalations (tenant_id, conversation_id)
  WHERE status <> 'resolved';
CREATE INDEX messages_time_idx ON messages (tenant_id, created_at);
CREATE INDEX agent_turns_conversation_idx ON agent_turns (tenant_id, conversation_id, created_at);
