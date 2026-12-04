-- ============================================================================
-- SkipTray v2.0.1 Delta Migration: Persist default_slot_capacity & kitchen_parallelism
-- ============================================================================

ALTER TABLE public.lunch_slot_configs
  ADD COLUMN IF NOT EXISTS default_slot_capacity integer NOT NULL DEFAULT 20
    CHECK (default_slot_capacity > 0),
  ADD COLUMN IF NOT EXISTS kitchen_parallelism integer NOT NULL DEFAULT 3
    CHECK (kitchen_parallelism > 0);
