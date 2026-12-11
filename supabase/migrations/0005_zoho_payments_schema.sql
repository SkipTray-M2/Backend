-- ============================================================================
-- SkipTray v2.0 Delta Migration: Zoho Payments & Payment Intents Schema (6B-02)
-- ============================================================================

-- 1. PAYMENT INTENTS
CREATE TABLE IF NOT EXISTS public.payment_intents (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  idempotency_key text NOT NULL,
  request_hash text NOT NULL,
  cart_snapshot jsonb NOT NULL DEFAULT '[]'::jsonb,
  pickup_slot timestamp with time zone NOT NULL,
  amount_paise integer NOT NULL CHECK (amount_paise > 0),
  currency text NOT NULL DEFAULT 'INR'::text,
  provider text NOT NULL CHECK (provider IN ('CASHFREE', 'ZOHO_PAY')),
  provider_order_id text NOT NULL,
  payment_session_id text NOT NULL DEFAULT ''::text,
  upi_uri text NOT NULL DEFAULT ''::text,
  payment_url text NOT NULL DEFAULT ''::text,
  status text NOT NULL DEFAULT 'INITIATED'::text CHECK (
    status IN ('INITIATED', 'CONFIRMED', 'FAILED', 'EXPIRED', 'REFUND_REQUIRED')
  ),
  order_id uuid REFERENCES public.orders(id) ON DELETE SET NULL,
  transaction_reference_number text,
  paid_at timestamp with time zone,
  expires_at timestamp with time zone NOT NULL,
  created_at timestamp with time zone NOT NULL DEFAULT now(),
  CONSTRAINT payment_intents_pkey PRIMARY KEY (id),
  CONSTRAINT payment_intents_provider_order_id_key UNIQUE (provider_order_id),
  CONSTRAINT payment_intents_user_id_idempotency_key_key UNIQUE (user_id, idempotency_key)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_intents_order_id
  ON public.payment_intents (order_id)
  WHERE order_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_payment_intents_tenant_status_expires
  ON public.payment_intents (tenant_id, status, expires_at);

CREATE INDEX IF NOT EXISTS idx_payment_intents_canteen_pickup_status
  ON public.payment_intents (canteen_id, pickup_slot, status);

-- 2. PAYMENT WEBHOOK EVENTS
CREATE TABLE IF NOT EXISTS public.payment_webhook_events (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  provider text NOT NULL CHECK (provider IN ('CASHFREE', 'ZOHO_PAY')),
  provider_event_id text NOT NULL,
  provider_order_id text NOT NULL DEFAULT ''::text,
  event_type text NOT NULL,
  raw_payload jsonb NOT NULL DEFAULT '{}'::jsonb,
  signature_valid boolean NOT NULL DEFAULT false,
  processed_at timestamp with time zone,
  CONSTRAINT payment_webhook_events_pkey PRIMARY KEY (id),
  CONSTRAINT payment_webhook_events_provider_event_key UNIQUE (provider, provider_event_id)
);

CREATE INDEX IF NOT EXISTS idx_payment_webhook_events_provider_order
  ON public.payment_webhook_events (provider_order_id)
  WHERE provider_order_id <> ''::text;

-- 3. ORDERS PAYMENT LINKAGE
ALTER TABLE public.orders
  ADD COLUMN IF NOT EXISTS payment_intent_id uuid REFERENCES public.payment_intents(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS payment_status text NOT NULL DEFAULT 'PENDING'::text;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'orders_payment_status_check'
      AND conrelid = 'public.orders'::regclass
  ) THEN
    ALTER TABLE public.orders
      ADD CONSTRAINT orders_payment_status_check CHECK (
        payment_status IN ('PENDING', 'PAID', 'FAILED', 'REFUNDED')
      );
  END IF;
END;
$$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_payment_intent_id
  ON public.orders (payment_intent_id)
  WHERE payment_intent_id IS NOT NULL;

-- 4. ROW LEVEL SECURITY (Default-deny for anon; backend/service_role bypasses RLS)
ALTER TABLE public.payment_intents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.payment_webhook_events ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_policies
    WHERE schemaname = 'public'
      AND tablename = 'payment_intents'
      AND policyname = 'payment_intents_select_own'
  ) THEN
    CREATE POLICY payment_intents_select_own ON public.payment_intents
      FOR SELECT TO authenticated
      USING (user_id = auth.uid());
  END IF;
END;
$$;
