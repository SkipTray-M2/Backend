-- ============================================================================
-- SkipTray v2.0 Full Bootstrap Schema (Empty Supabase -> Ready for Django v2)
-- Combines v1 base tables, v2 delta contract, Public* ORM alignment, and RLS.
-- Safe to run on an empty Supabase PostgreSQL database.
-- ============================================================================

-- 1. ENUM TYPES (Idempotent)
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'user_role') THEN
    CREATE TYPE public.user_role AS ENUM (
      'SUPER_ADMIN', 'UNI_ADMIN', 'CANTEEN_ADMIN', 'STAFF', 'STUDENT', 'TEACHER'
    );
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'order_status') THEN
    CREATE TYPE public.order_status AS ENUM (
      'PLACED', 'ACCEPTED', 'PREPARING', 'READY', 'COLLECTED', 'REJECTED', 'CANCELLED', 'NO_SHOW'
    );
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'veg_non_veg') THEN
    CREATE TYPE public.veg_non_veg AS ENUM ('VEG', 'NON_VEG', 'EGG');
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'payment_status') THEN
    CREATE TYPE public.payment_status AS ENUM ('PENDING', 'PAID', 'FAILED', 'REFUNDED');
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'inv_product_type') THEN
    CREATE TYPE public.inv_product_type AS ENUM ('PACKAGED', 'PREPARED', 'RAW_MATERIAL', 'BEVERAGE');
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'inv_transaction_type') THEN
    CREATE TYPE public.inv_transaction_type AS ENUM ('IN', 'OUT', 'ADJUSTMENT', 'WASTE', 'SALE');
  END IF;
END$$;

-- 2. CORE TENANCY & CANTEEN TABLES
CREATE TABLE IF NOT EXISTS public.tenants (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  slug text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9\-]{1,38}[a-z0-9]$'::text),
  name text NOT NULL,
  is_active boolean NOT NULL DEFAULT true,
  created_at timestamp with time zone NOT NULL DEFAULT now(),
  updated_at timestamp with time zone NOT NULL DEFAULT now(),
  CONSTRAINT tenants_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.tenant_settings (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL UNIQUE REFERENCES public.tenants(id) ON DELETE CASCADE,
  display_name text NOT NULL DEFAULT ''::text,
  logo_url text NOT NULL DEFAULT ''::text,
  primary_color text NOT NULL DEFAULT '#1B365D'::text,
  timezone text NOT NULL DEFAULT 'Asia/Kolkata'::text,
  updated_at timestamp with time zone NOT NULL DEFAULT now(),
  CONSTRAINT tenant_settings_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.canteens (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  name text NOT NULL,
  code text,
  is_active boolean NOT NULL DEFAULT true,
  created_at timestamp with time zone NOT NULL DEFAULT now(),
  CONSTRAINT canteens_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.profiles (
  id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  name text NOT NULL CHECK (length(name) <= 150),
  id_number text CHECK (id_number IS NULL OR length(id_number) <= 64),
  role public.user_role NOT NULL DEFAULT 'STUDENT'::public.user_role,
  strike_count integer NOT NULL DEFAULT 0 CHECK (strike_count >= 0),
  suspended_until timestamp with time zone,
  tenant_id uuid REFERENCES public.tenants(id) ON DELETE SET NULL,
  canteen_id uuid REFERENCES public.canteens(id) ON DELETE SET NULL,
  avatar_url text,
  must_change_password boolean NOT NULL DEFAULT false,
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT profiles_pkey PRIMARY KEY (id)
);

-- 3. INVENTORY & MENU TABLES
CREATE TABLE IF NOT EXISTS public.inv_products (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid REFERENCES public.canteens(id) ON DELETE CASCADE,
  product_name text NOT NULL,
  category text,
  product_type public.inv_product_type NOT NULL,
  sku text,
  purchase_price numeric,
  selling_price numeric NOT NULL,
  current_stock numeric DEFAULT 0,
  min_stock numeric DEFAULT 0,
  expiry_date date,
  created_at timestamp with time zone NOT NULL DEFAULT now(),
  updated_at timestamp with time zone NOT NULL DEFAULT now(),
  CONSTRAINT inv_products_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.inv_daily_food (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid REFERENCES public.canteens(id) ON DELETE CASCADE,
  product_id uuid NOT NULL REFERENCES public.inv_products(id) ON DELETE CASCADE,
  record_date date NOT NULL DEFAULT CURRENT_DATE,
  opening_quantity numeric NOT NULL DEFAULT 0,
  sold_quantity numeric NOT NULL DEFAULT 0,
  wasted_quantity numeric NOT NULL DEFAULT 0,
  created_by uuid REFERENCES auth.users(id) ON DELETE SET NULL,
  created_at timestamp with time zone NOT NULL DEFAULT now(),
  updated_at timestamp with time zone NOT NULL DEFAULT now(),
  CONSTRAINT inv_daily_food_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.inv_sales (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid REFERENCES public.canteens(id) ON DELETE CASCADE,
  total_amount numeric NOT NULL,
  payment_method text,
  created_by uuid REFERENCES auth.users(id) ON DELETE SET NULL,
  created_at timestamp with time zone NOT NULL DEFAULT now(),
  CONSTRAINT inv_sales_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.inv_sale_items (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  sale_id uuid NOT NULL REFERENCES public.inv_sales(id) ON DELETE CASCADE,
  product_id uuid NOT NULL REFERENCES public.inv_products(id) ON DELETE CASCADE,
  quantity numeric NOT NULL,
  price_at_sale numeric NOT NULL,
  CONSTRAINT inv_sale_items_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.inv_transactions (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid REFERENCES public.canteens(id) ON DELETE CASCADE,
  product_id uuid NOT NULL REFERENCES public.inv_products(id) ON DELETE CASCADE,
  transaction_type public.inv_transaction_type NOT NULL,
  quantity numeric NOT NULL,
  reference_id uuid,
  notes text CHECK (notes IS NULL OR length(notes) <= 500),
  created_by uuid REFERENCES auth.users(id) ON DELETE SET NULL,
  created_at timestamp with time zone NOT NULL DEFAULT now(),
  CONSTRAINT inv_transactions_pkey PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS idx_inv_products_canteen ON public.inv_products (canteen_id);
CREATE INDEX IF NOT EXISTS idx_inv_transactions_product_date ON public.inv_transactions (product_id, created_at DESC);

CREATE TABLE IF NOT EXISTS public.menu_items (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  name text NOT NULL CHECK (length(name) <= 100),
  veg_non_veg public.veg_non_veg NOT NULL,
  is_sold_out boolean NOT NULL DEFAULT false,
  price numeric NOT NULL DEFAULT 0 CHECK (price >= 0::numeric),
  prep_time_minutes integer DEFAULT 10,
  category text DEFAULT 'Meals'::text,
  gst_rate_percent numeric DEFAULT NULL::numeric,
  hsn_code text DEFAULT '996331'::text,
  is_special boolean NOT NULL DEFAULT false,
  special_tag text CHECK (special_tag IS NULL OR length(special_tag) <= 32),
  special_expires_at timestamp with time zone,
  inv_product_id uuid REFERENCES public.inv_products(id) ON DELETE SET NULL,
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  updated_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT menu_items_pkey PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS idx_menu_items_canteen_special
  ON public.menu_items (canteen_id, is_special) WHERE is_special = true;

-- 4. PAYMENTS, ORDERS & PICKUP TABLES
CREATE TABLE IF NOT EXISTS public.payments (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid REFERENCES public.tenants(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  provider_order_id text NOT NULL,
  provider_payment_id text UNIQUE,
  amount numeric NOT NULL,
  status public.payment_status NOT NULL DEFAULT 'PENDING'::public.payment_status,
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  updated_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT payments_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.orders (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  payment_id uuid REFERENCES public.payments(id) ON DELETE SET NULL,
  status public.order_status NOT NULL DEFAULT 'PLACED'::public.order_status,
  order_number integer NOT NULL,
  pickup_time text NOT NULL,
  requested_pickup_time timestamp with time zone,
  estimated_prep_duration_minutes integer DEFAULT 12,
  planned_prep_start_time timestamp with time zone,
  target_ready_by_time timestamp with time zone,
  preparation_started_at timestamp with time zone,
  accepted_at timestamp with time zone,
  ready_at timestamp with time zone,
  collected_at timestamp with time zone,
  otp_used_at timestamp with time zone,
  idempotency_key uuid UNIQUE,
  is_takeaway boolean DEFAULT false,
  is_test boolean DEFAULT false,
  total_tax_amount numeric DEFAULT NULL::numeric,
  cancellation_reason text,
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT orders_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.order_items (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  order_id uuid NOT NULL REFERENCES public.orders(id) ON DELETE CASCADE,
  menu_item_id uuid NOT NULL REFERENCES public.menu_items(id) ON DELETE RESTRICT,
  quantity integer NOT NULL CHECK (quantity > 0),
  unit_price numeric CHECK (unit_price IS NULL OR unit_price >= 0),
  CONSTRAINT order_items_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.order_ledger (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  order_id uuid NOT NULL REFERENCES public.orders(id) ON DELETE CASCADE,
  student_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  payment_status text NOT NULL DEFAULT 'PENDING'::text,
  food_subtotal numeric NOT NULL,
  commission_fee numeric NOT NULL,
  target_net numeric NOT NULL,
  gross_payable numeric NOT NULL,
  gateway_fee numeric NOT NULL,
  gw_deduction numeric NOT NULL,
  net_settled numeric NOT NULL,
  canteen_payable numeric NOT NULL,
  platform_net numeric NOT NULL,
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  updated_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT order_ledger_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.order_otp_challenges (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  order_id uuid NOT NULL REFERENCES public.orders(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  otp_hash text,
  created_at timestamp with time zone NOT NULL DEFAULT now(),
  expires_at timestamp with time zone NOT NULL DEFAULT (now() + '00:05:00'::interval),
  attempts integer NOT NULL DEFAULT 0,
  max_attempts integer NOT NULL DEFAULT 5,
  resend_available_at timestamp with time zone NOT NULL DEFAULT (now() + '00:01:00'::interval),
  status text NOT NULL DEFAULT 'ACTIVE'::text,
  verified_at timestamp with time zone,
  verified_by uuid,
  CONSTRAINT order_otp_challenges_pkey PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS idx_otp_challenges_order_active
  ON public.order_otp_challenges (order_id, status) WHERE status = 'ACTIVE';

CREATE TABLE IF NOT EXISTS public.order_collection_overrides (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  order_id uuid NOT NULL REFERENCES public.orders(id) ON DELETE CASCADE,
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  overridden_by uuid NOT NULL REFERENCES public.profiles(id),
  reason text NOT NULL CHECK (length(TRIM(BOTH FROM reason)) >= 5),
  created_at timestamp with time zone NOT NULL DEFAULT now(),
  CONSTRAINT order_collection_overrides_pkey PRIMARY KEY (id)
);

-- 5. CONFIG, ENGAGEMENT & NOTIFICATIONS TABLES
CREATE TABLE IF NOT EXISTS public.canteen_daily_sequences (
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  seq_date date NOT NULL,
  last_value integer NOT NULL DEFAULT 0,
  CONSTRAINT canteen_daily_sequences_pkey PRIMARY KEY (canteen_id, seq_date)
);

CREATE TABLE IF NOT EXISTS public.canteen_tax_configs (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL UNIQUE REFERENCES public.canteens(id) ON DELETE CASCADE,
  gst_rate_percent numeric(5,2) NOT NULL DEFAULT 5.00 CHECK (gst_rate_percent >= 0 AND gst_rate_percent <= 28),
  is_tax_inclusive boolean NOT NULL DEFAULT true,
  gstin text CHECK (gstin IS NULL OR length(gstin) <= 20),
  updated_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT canteen_tax_configs_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.lunch_slot_configs (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  canteen_id uuid UNIQUE REFERENCES public.canteens(id) ON DELETE CASCADE,
  tenant_id uuid REFERENCES public.tenants(id) ON DELETE CASCADE,
  service_start_time text NOT NULL DEFAULT '12:00'::text,
  service_end_time text NOT NULL DEFAULT '14:00'::text,
  slot_duration_minutes integer NOT NULL DEFAULT 15,
  min_notice_minutes integer NOT NULL DEFAULT 30,
  is_lunch_enabled boolean NOT NULL DEFAULT true,
  is_sunday_closed boolean NOT NULL DEFAULT true,
  disabled_slots jsonb NOT NULL DEFAULT '[]'::jsonb,
  slot_capacities jsonb NOT NULL DEFAULT '{}'::jsonb,
  custom_slots jsonb NOT NULL DEFAULT '[]'::jsonb,
  default_prep_time_minutes integer DEFAULT 10,
  max_concurrent_orders integer DEFAULT 15,
  order_cutoff_minutes integer DEFAULT 15,
  slot_mode text NOT NULL DEFAULT 'FIXED'::text,
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  updated_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT lunch_slot_configs_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.item_reviews (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  order_id uuid NOT NULL REFERENCES public.orders(id) ON DELETE CASCADE,
  menu_item_id uuid NOT NULL REFERENCES public.menu_items(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  rating integer NOT NULL CHECK (rating >= 1 AND rating <= 5),
  feedback_text text CHECK (length(feedback_text) <= 1000),
  admin_reply text CHECK (length(admin_reply) <= 500),
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT item_reviews_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.user_favorites (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  favorite_type text NOT NULL CHECK (favorite_type IN ('ITEM', 'PRESET')),
  menu_item_id uuid REFERENCES public.menu_items(id) ON DELETE CASCADE,
  preset_name text CHECK (preset_name IS NULL OR length(preset_name) <= 80),
  preset_items jsonb,
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT user_favorites_pkey PRIMARY KEY (id),
  CONSTRAINT user_favorites_item_check CHECK (
    (favorite_type = 'ITEM' AND menu_item_id IS NOT NULL AND preset_items IS NULL) OR
    (favorite_type = 'PRESET' AND preset_name IS NOT NULL AND preset_items IS NOT NULL)
  )
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_user_favorites_single_item
  ON public.user_favorites (user_id, menu_item_id)
  WHERE favorite_type = 'ITEM';

CREATE TABLE IF NOT EXISTS public.user_devices (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
  push_token text NOT NULL UNIQUE,
  platform text NOT NULL CHECK (platform IN ('IOS', 'ANDROID')),
  is_active boolean NOT NULL DEFAULT true,
  updated_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT user_devices_pkey PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS idx_user_devices_user_active
  ON public.user_devices (user_id) WHERE is_active = true;

CREATE TABLE IF NOT EXISTS public.user_notifications (
  id text NOT NULL,
  user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  order_id uuid REFERENCES public.orders(id) ON DELETE CASCADE,
  order_number integer,
  status text NOT NULL,
  title text NOT NULL,
  message text NOT NULL,
  read boolean NOT NULL DEFAULT false,
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT user_notifications_pkey PRIMARY KEY (id)
);

-- 6. AUDIT & BROADCAST LOG TABLES
CREATE TABLE IF NOT EXISTS public.strike_audit (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  actor_id uuid NOT NULL,
  student_id uuid NOT NULL,
  order_id uuid,
  action text NOT NULL CHECK (action IN ('NO_SHOW_STRIKE', 'STRIKES_RESET')),
  strikes_before integer,
  strikes_after integer,
  suspended_until_after timestamp with time zone,
  created_at timestamp with time zone NOT NULL DEFAULT now(),
  CONSTRAINT strike_audit_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.order_delay_logs (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  slot_label text NOT NULL,
  delay_minutes integer NOT NULL CHECK (delay_minutes > 0 AND delay_minutes <= 120),
  reason text NOT NULL CHECK (length(TRIM(BOTH FROM reason)) >= 3),
  affected_orders_count integer NOT NULL DEFAULT 0,
  broadcast_by uuid NOT NULL REFERENCES public.profiles(id),
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT order_delay_logs_pkey PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS public.admin_provisioning_audit_log (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  actor_id uuid NOT NULL REFERENCES public.profiles(id),
  target_user_id uuid REFERENCES public.profiles(id) ON DELETE SET NULL,
  canteen_id uuid REFERENCES public.canteens(id) ON DELETE SET NULL,
  action text NOT NULL CHECK (action IN (
    'TENANT_CREATED', 'TENANT_STATUS_TOGGLED', 'TENANT_SETTINGS_UPDATED',
    'UNI_ADMIN_PROVISIONED', 'CANTEEN_ADMIN_PROVISIONED', 'STAFF_PROVISIONED',
    'STRIKES_RESET', 'PASSWORD_ROTATED'
  )),
  target_role text,
  ip_address inet,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT admin_provisioning_audit_log_pkey PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS idx_admin_prov_audit_tenant_date
  ON public.admin_provisioning_audit_log (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS public.order_security_audit_log (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
  canteen_id uuid NOT NULL REFERENCES public.canteens(id) ON DELETE CASCADE,
  order_id uuid NOT NULL REFERENCES public.orders(id) ON DELETE CASCADE,
  actor_id uuid NOT NULL REFERENCES public.profiles(id),
  action_type text NOT NULL CHECK (action_type IN (
    'OTP_GENERATED', 'VERIFICATION_SUCCESS', 'VERIFICATION_FAILED',
    'OTP_LOCKED', 'MANUAL_LOCKOUT_RESET', 'COLLECTION_OVERRIDE'
  )),
  attempt_count integer NOT NULL DEFAULT 0,
  ip_address inet,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamp with time zone NOT NULL DEFAULT timezone('utc'::text, now()),
  CONSTRAINT order_security_audit_log_pkey PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS idx_order_sec_audit_tenant_order
  ON public.order_security_audit_log (tenant_id, order_id, created_at DESC);

-- 7. ROW LEVEL SECURITY (Enabled on every table; default-deny for anon)
ALTER TABLE public.tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tenant_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.canteens ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.inv_products ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.inv_daily_food ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.inv_sales ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.inv_sale_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.inv_transactions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.menu_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.order_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.order_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.order_otp_challenges ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.order_collection_overrides ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.canteen_daily_sequences ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.canteen_tax_configs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.lunch_slot_configs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.item_reviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_favorites ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_devices ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_notifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.strike_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.order_delay_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.admin_provisioning_audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.order_security_audit_log ENABLE ROW LEVEL SECURITY;

-- Baseline self-scoped policies for client-side Supabase queries (Realtime / auth)
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = 'profiles' AND policyname = 'profiles_select_own'
  ) THEN
    CREATE POLICY profiles_select_own ON public.profiles
      FOR SELECT TO authenticated
      USING (id = auth.uid());
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = 'orders' AND policyname = 'orders_select_own'
  ) THEN
    CREATE POLICY orders_select_own ON public.orders
      FOR SELECT TO authenticated
      USING (user_id = auth.uid());
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = 'user_notifications' AND policyname = 'notifications_select_own'
  ) THEN
    CREATE POLICY notifications_select_own ON public.user_notifications
      FOR SELECT TO authenticated
      USING (user_id = auth.uid());
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = 'user_notifications' AND policyname = 'notifications_update_own'
  ) THEN
    CREATE POLICY notifications_update_own ON public.user_notifications
      FOR UPDATE TO authenticated
      USING (user_id = auth.uid())
      WITH CHECK (user_id = auth.uid());
  END IF;
END$$;

-- 8. SUPABASE REALTIME PUBLICATIONS
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_publication_tables
    WHERE pubname = 'supabase_realtime' AND tablename = 'orders'
  ) THEN
    ALTER PUBLICATION supabase_realtime ADD TABLE public.orders;
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_publication_tables
    WHERE pubname = 'supabase_realtime' AND tablename = 'menu_items'
  ) THEN
    ALTER PUBLICATION supabase_realtime ADD TABLE public.menu_items;
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_publication_tables
    WHERE pubname = 'supabase_realtime' AND tablename = 'user_notifications'
  ) THEN
    ALTER PUBLICATION supabase_realtime ADD TABLE public.user_notifications;
  END IF;
END$$;
