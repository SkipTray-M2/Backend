-- 0009: Add department and phone_number to public.profiles and allow STUDENT_PROVISIONED audit action

ALTER TABLE public.profiles
  ADD COLUMN IF NOT EXISTS department text NULL,
  ADD COLUMN IF NOT EXISTS phone_number text NULL;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'profiles_department_length_check'
  ) THEN
    ALTER TABLE public.profiles
      ADD CONSTRAINT profiles_department_length_check
      CHECK (department IS NULL OR char_length(department) <= 120);
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'profiles_phone_number_length_check'
  ) THEN
    ALTER TABLE public.profiles
      ADD CONSTRAINT profiles_phone_number_length_check
      CHECK (phone_number IS NULL OR char_length(phone_number) <= 32);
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
      'STRIKES_RESET',
      'PASSWORD_ROTATED',
      'CANTEEN_CREATED',
      'CANTEEN_DELETED'
    )
  );
