-- Persist provider webhook events and enforce replay idempotency.
CREATE TABLE IF NOT EXISTS public.payment_webhook_events (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  provider varchar(32) NOT NULL CHECK (provider IN ('CASHFREE', 'ZOHO_PAY')),
  provider_event_id varchar(255) NOT NULL,
  provider_order_id varchar(128) NOT NULL DEFAULT '',
  event_type varchar(128) NOT NULL,
  raw_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
  signature_valid boolean NOT NULL DEFAULT false,
  processed_at timestamptz NULL,
  CONSTRAINT payment_webhook_events_pkey PRIMARY KEY (id),
  CONSTRAINT payment_webhook_events_provider_event_key
    UNIQUE (provider, provider_event_id)
);

CREATE INDEX IF NOT EXISTS idx_payment_webhook_events_provider_order
  ON public.payment_webhook_events (provider_order_id)
  WHERE provider_order_id <> '';

ALTER TABLE public.payment_webhook_events ENABLE ROW LEVEL SECURITY;
