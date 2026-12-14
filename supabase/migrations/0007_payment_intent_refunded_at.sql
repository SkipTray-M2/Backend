-- ============================================================================
-- SkipTray v2.0.5 Delta Migration:
-- Add nullable refunded_at completion timestamp to public.payment_intents
-- for Task 39 refund-date settlement summary filtering.
-- ============================================================================

ALTER TABLE public.payment_intents
  ADD COLUMN IF NOT EXISTS refunded_at timestamptz NULL;

CREATE INDEX IF NOT EXISTS idx_payment_intents_canteen_refunded_at
  ON public.payment_intents (tenant_id, canteen_id, refunded_at)
  WHERE refunded_at IS NOT NULL;
