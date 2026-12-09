-- ============================================================================
-- SkipTray v2.0.4 Delta Migration:
-- Persist integer-paise GST breakdown on payment_intents, align lifecycle statuses,
-- and ensure payment_webhook_events schema exists for webhook idempotency.
-- ============================================================================

CREATE TABLE IF NOT EXISTS public.payment_intents (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  idempotency_key varchar(128) NOT NULL,
  request_hash varchar(128) NOT NULL,
  cart_snapshot jsonb NOT NULL DEFAULT '[]'::jsonb,
  pickup_slot timestamptz NOT NULL,
  subtotal_paise integer NOT NULL DEFAULT 0,
  gst_rate_percent numeric(5,2) NOT NULL DEFAULT 0.00,
  gst_amount_paise integer NOT NULL DEFAULT 0,
  amount_paise integer NOT NULL,
  is_tax_inclusive boolean NOT NULL DEFAULT true,
  currency varchar(8) NOT NULL DEFAULT 'INR',
  provider varchar(32) NOT NULL,
  provider_order_id varchar(128) NOT NULL UNIQUE,
  payment_session_id varchar(255) NOT NULL DEFAULT '',
  upi_uri text NOT NULL DEFAULT '',
  payment_url text NOT NULL DEFAULT '',
  status varchar(32) NOT NULL DEFAULT 'CREATED',
  order_id uuid NULL,
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT payment_intents_pkey PRIMARY KEY (id),
  CONSTRAINT payment_intents_user_idempotency_uniq UNIQUE (user_id, idempotency_key)
);

ALTER TABLE public.payment_intents
  ADD COLUMN IF NOT EXISTS subtotal_paise integer NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS gst_rate_percent numeric(5,2) NOT NULL DEFAULT 0.00,
  ADD COLUMN IF NOT EXISTS gst_amount_paise integer NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS is_tax_inclusive boolean NOT NULL DEFAULT true;

ALTER TABLE public.payment_intents
  ALTER COLUMN status SET DEFAULT 'CREATED';

-- Backfill legacy pre-alignment statuses if present on existing rows.
UPDATE public.payment_intents
SET status = CASE
  WHEN coalesce(payment_session_id, '') <> '' THEN 'PENDING'
  ELSE 'CREATED'
END
WHERE status = 'INITIATED';

UPDATE public.payment_intents
SET status = 'PAID'
WHERE status = 'CONFIRMED';

ALTER TABLE public.payment_intents
  DROP CONSTRAINT IF EXISTS payment_intents_status_check;

ALTER TABLE public.payment_intents
  ADD CONSTRAINT payment_intents_status_check CHECK (
    status IN (
      'CREATED',
      'PENDING',
      'PAID',
      'FAILED',
      'EXPIRED',
      'REFUND_REQUIRED',
      'REFUNDED'
    )
  );

ALTER TABLE public.payment_intents
  DROP CONSTRAINT IF EXISTS payment_intents_gst_rate_check;

ALTER TABLE public.payment_intents
  ADD CONSTRAINT payment_intents_gst_rate_check CHECK (
    gst_rate_percent >= 0 AND gst_rate_percent <= 28
  );

ALTER TABLE public.payment_intents
  DROP CONSTRAINT IF EXISTS payment_intents_amounts_check;

ALTER TABLE public.payment_intents
  ADD CONSTRAINT payment_intents_amounts_check CHECK (
    subtotal_paise >= 0 AND gst_amount_paise >= 0 AND amount_paise > 0
  );

CREATE INDEX IF NOT EXISTS idx_payment_intents_tenant_created
  ON public.payment_intents (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS public.payment_webhook_events (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  provider varchar(32) NOT NULL,
  provider_event_id varchar(255) NOT NULL,
  provider_order_id varchar(128) NOT NULL DEFAULT '',
  event_type varchar(128) NOT NULL,
  raw_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
  signature_valid boolean NOT NULL DEFAULT false,
  processed_at timestamptz NULL,
  CONSTRAINT payment_webhook_events_pkey PRIMARY KEY (id),
  CONSTRAINT payment_webhook_events_provider_event_uniq UNIQUE (provider, provider_event_id)
);
