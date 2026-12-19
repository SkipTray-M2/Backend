-- Incremental migration: Guest user role, expiry enforcement, and audit action (PRD 1A / 5A)

ALTER TYPE public.user_role ADD VALUE IF NOT EXISTS 'GUEST';

ALTER TABLE public.profiles
  ADD COLUMN IF NOT EXISTS guest_expires_at timestamp with time zone NULL;

CREATE INDEX IF NOT EXISTS idx_profiles_tenant_guest_expiry
  ON public.profiles (tenant_id, guest_expires_at)
<<<<<<< HEAD
  WHERE role = 'GUEST'::public.user_role;
=======
  WHERE role::text = 'GUEST';
>>>>>>> 6ff69b605a059e3840c9e84729de2166dbf4b3c0

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'profiles_guest_requires_expiry_check'
      AND conrelid = 'public.profiles'::regclass
  ) THEN
    ALTER TABLE public.profiles
      ADD CONSTRAINT profiles_guest_requires_expiry_check
      CHECK (role::text <> 'GUEST' OR guest_expires_at IS NOT NULL);
  END IF;
END
$$;

ALTER TABLE public.admin_provisioning_audit_log
  DROP CONSTRAINT IF EXISTS admin_provisioning_audit_log_action_check;

ALTER TABLE public.admin_provisioning_audit_log
  ADD CONSTRAINT admin_provisioning_audit_log_action_check CHECK (
    action IN (
      'TENANT_CREATED',
      'TENANT_STATUS_TOGGLED',
      'TENANT_SETTINGS_UPDATED',
      'UNI_ADMIN_PROVISIONED',
      'CANTEEN_ADMIN_PROVISIONED',
      'STAFF_PROVISIONED',
      'STUDENT_PROVISIONED',
      'STUDENTS_BULK_PROVISIONED',
      'GUEST_PROVISIONED',
      'STRIKES_RESET',
      'PASSWORD_ROTATED',
      'CANTEEN_CREATED',
      'CANTEEN_DELETED'
    )
  );
