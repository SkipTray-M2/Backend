-- 0008: Add optional menu_items.short_description and configurable lunch_slot_configs.max_items_per_order

ALTER TABLE public.menu_items
    ADD COLUMN IF NOT EXISTS short_description character varying(200) NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'menu_items_short_description_length_check'
    ) THEN
        ALTER TABLE public.menu_items
            ADD CONSTRAINT menu_items_short_description_length_check
            CHECK (short_description IS NULL OR char_length(short_description) <= 200);
    END IF;
END
$$;

ALTER TABLE public.lunch_slot_configs
    ADD COLUMN IF NOT EXISTS max_items_per_order integer NOT NULL DEFAULT 5;

UPDATE public.lunch_slot_configs
SET max_items_per_order = 5
WHERE max_items_per_order IS NULL OR max_items_per_order <= 0;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'lunch_slot_configs_max_items_per_order_check'
    ) THEN
        ALTER TABLE public.lunch_slot_configs
            ADD CONSTRAINT lunch_slot_configs_max_items_per_order_check
            CHECK (max_items_per_order > 0);
    END IF;
END
$$;
