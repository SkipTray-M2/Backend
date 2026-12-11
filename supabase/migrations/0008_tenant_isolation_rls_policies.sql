-- ============================================================================
-- SkipTray v2.0 Delta Migration: Profile-Derived Tenant RLS & Realtime Policies (Unit 59)
-- ============================================================================
-- Derives tenant_id and canteen_id strictly from public.profiles via auth.uid().
-- Never trusts client-supplied headers, query parameters, or JWT user_metadata.

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_policies
    WHERE schemaname = 'public' AND tablename = 'canteens' AND policyname = 'canteens_select_same_tenant'
  ) THEN
    CREATE POLICY canteens_select_same_tenant ON public.canteens
      FOR SELECT TO authenticated
      USING (
        EXISTS (
          SELECT 1
          FROM public.profiles p
          WHERE p.id = auth.uid()
            AND p.tenant_id = canteens.tenant_id
        )
      );
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_policies
    WHERE schemaname = 'public' AND tablename = 'menu_items' AND policyname = 'menu_items_select_same_tenant'
  ) THEN
    CREATE POLICY menu_items_select_same_tenant ON public.menu_items
      FOR SELECT TO authenticated
      USING (
        EXISTS (
          SELECT 1
          FROM public.profiles p
          WHERE p.id = auth.uid()
            AND p.tenant_id = menu_items.tenant_id
        )
      );
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_policies
    WHERE schemaname = 'public' AND tablename = 'orders' AND policyname = 'orders_select_staff_admin_scoped'
  ) THEN
    CREATE POLICY orders_select_staff_admin_scoped ON public.orders
      FOR SELECT TO authenticated
      USING (
        EXISTS (
          SELECT 1
          FROM public.profiles p
          WHERE p.id = auth.uid()
            AND p.tenant_id = orders.tenant_id
            AND (
              p.role = 'UNI_ADMIN'
              OR (
                p.role IN ('STAFF', 'CANTEEN_ADMIN')
                AND p.canteen_id = orders.canteen_id
              )
            )
        )
      );
  END IF;
END
$$;
