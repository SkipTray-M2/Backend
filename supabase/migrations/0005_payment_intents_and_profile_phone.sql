ALTER TABLE public.profiles
  ADD COLUMN IF NOT EXISTS phone varchar(32);

CREATE TABLE IF NOT EXISTS public.payment_intents (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  idempotency_key varchar(128) NOT NULL,
  request_hash varchar(128) NOT NULL,
  cart_snapshot jsonb NOT NULL DEFAULT '[]'::jsonb,
  pickup_slot timestamptz NOT NULL,
  subtotal_paise integer NOT NULL CHECK (subtotal_paise >= 0),
  gst_rate_percent numeric(5,2) NOT NULL DEFAULT 0,
  gst_amount_paise integer NOT NULL DEFAULT 0 CHECK (gst_amount_paise >= 0),
  is_tax_inclusive boolean NOT NULL DEFAULT true,
  amount_paise integer NOT NULL CHECK (amount_paise > 0),
  currency varchar(8) NOT NULL DEFAULT 'INR',
  provider varchar(32) NOT NULL CHECK (provider IN ('CASHFREE', 'ZOHO_PAY')),
  provider_order_id varchar(128) NOT NULL UNIQUE,
  payment_session_id varchar(255) NOT NULL DEFAULT '',
  upi_uri text NOT NULL DEFAULT '',
  payment_url text NOT NULL DEFAULT '',
  status varchar(32) NOT NULL DEFAULT 'INITIATED' CHECK (
    status IN ('INITIATED', 'CONFIRMED', 'FAILED', 'EXPIRED', 'REFUND_REQUIRED')
  ),
  order_id uuid REFERENCES public.orders(id) ON DELETE SET NULL,
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT payment_intents_pkey PRIMARY KEY (id),
  CONSTRAINT payment_intents_user_id_idempotency_key_key
    UNIQUE (user_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_payment_intents_tenant_status_expires
  ON public.payment_intents (tenant_id, status, expires_at);

CREATE INDEX IF NOT EXISTS idx_payment_intents_canteen_pickup_status
  ON public.payment_intents (canteen_id, pickup_slot, status);

ALTER TABLE public.payment_intents ENABLE ROW LEVEL SECURITY;
