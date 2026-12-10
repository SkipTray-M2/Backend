-- ============================================================================
-- SkipTray v2.0 Delta Migration: Supabase Auth Orphan Audit & Retry Log (Unit 22 / PRD 5B)
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.auth_orphan_audit_log (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  auth_user_id uuid NOT NULL,
  tenant_id uuid NOT NULL,
  operation text NOT NULL DEFAULT 'TENANT_DELETE_AUTH_CLEANUP',
  status text NOT NULL DEFAULT 'FAILED' CHECK (
    status IN ('PENDING', 'FAILED', 'RESOLVED')
  ),
  failure_reason text NOT NULL DEFAULT '',
  attempt_count integer NOT NULL DEFAULT 1 CHECK (attempt_count >= 1),
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  last_attempted_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  resolved_at timestamp with time zone NULL,
  CONSTRAINT auth_orphan_audit_log_pkey PRIMARY KEY (id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_auth_orphan_audit_unresolved
  ON public.auth_orphan_audit_log (auth_user_id, operation)
  WHERE status <> 'RESOLVED';

CREATE INDEX IF NOT EXISTS idx_auth_orphan_audit_status_last_attempt
  ON public.auth_orphan_audit_log (status, last_attempted_at DESC);

CREATE INDEX IF NOT EXISTS idx_auth_orphan_audit_tenant
  ON public.auth_orphan_audit_log (tenant_id, last_attempted_at DESC);

ALTER TABLE public.auth_orphan_audit_log ENABLE ROW LEVEL SECURITY;
