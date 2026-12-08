-- Payment intents, Zoho webhook idempotency log, and promotion fields (PRD 6B)

CREATE TABLE IF NOT EXISTS public.payment_intents (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  idempotency_key uuid NOT NULL,
  request_hash varchar(128) NOT NULL,
  cart_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
  pickup_slot timestamp with time zone NOT NULL,
  amount_paise integer NOT NULL CHECK (amount_paise > 0),
  currency varchar(8) NOT NULL DEFAULT 'INR',
  provider varchar(32) NOT NULL DEFAULT 'ZOHO_PAY',
  provider_order_id varchar(128) NOT NULL UNIQUE,
  payment_session_id varchar(255) NOT NULL DEFAULT '',
  upi_uri text NOT NULL DEFAULT '',
  payment_url text NOT NULL DEFAULT '',
  status varchar(32) NOT NULL DEFAULT 'INITIATED',
  order_id uuid REFERENCES public.orders(id) ON DELETE SET NULL,
  paid_at timestamp with time zone,
  transaction_reference_number varchar(128),
  expires_at timestamp with time zone NOT NULL,
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT payment_intents_pkey PRIMARY KEY (id),
  CONSTRAINT uq_payment_intents_user_idempotency UNIQUE (user_id, idempotency_key)
);

ALTER TABLE public.payment_intents
  ADD COLUMN IF NOT EXISTS paid_at timestamp with time zone;

ALTER TABLE public.payment_intents
  ADD COLUMN IF NOT EXISTS transaction_reference_number varchar(128);

CREATE INDEX IF NOT EXISTS idx_payment_intents_active_holds
  ON public.payment_intents (canteen_id, status, expires_at);

CREATE INDEX IF NOT EXISTS idx_payment_intents_session_id
  ON public.payment_intents (payment_session_id)
  WHERE payment_session_id <> '';

CREATE TABLE IF NOT EXISTS public.payment_webhook_events (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  provider varchar(32) NOT NULL,
  provider_event_id varchar(255) NOT NULL,
  provider_order_id varchar(128) NOT NULL DEFAULT '',
  event_type varchar(128) NOT NULL,
  raw_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
  signature_valid boolean NOT NULL DEFAULT false,
  processed_at timestamp with time zone,
  CONSTRAINT payment_webhook_events_pkey PRIMARY KEY (id),
  CONSTRAINT uq_payment_webhook_events_provider_event UNIQUE (provider, provider_event_id)
);
