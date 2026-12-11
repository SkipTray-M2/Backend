-- Preserve immutable provisioning audit history when a CANTEEN_ADMIN actor is cascade-deleted
-- alongside a deleted canteen.
ALTER TABLE public.admin_provisioning_audit_log
  ALTER COLUMN actor_id DROP NOT NULL;

ALTER TABLE public.admin_provisioning_audit_log
  DROP CONSTRAINT IF EXISTS admin_provisioning_audit_log_actor_id_fkey;

ALTER TABLE public.admin_provisioning_audit_log
  ADD CONSTRAINT admin_provisioning_audit_log_actor_id_fkey
  FOREIGN KEY (actor_id)
  REFERENCES public.profiles(id)
  ON DELETE SET NULL;
