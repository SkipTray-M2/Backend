-- 0010: Add GUEST user_role, guest_expires_at on public.profiles, and campus user audit actions

ALTER TYPE public.user_role ADD VALUE IF NOT EXISTS 'GUEST';

ALTER TABLE public.profiles
  ADD COLUMN IF NOT EXISTS guest_expires_at timestamp with time zone NULL;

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
      'TEACHER_PROVISIONED',
      'GUEST_PROVISIONED',
      'STUDENTS_BULK_PROVISIONED',
      'STRIKES_RESET',
      'PASSWORD_ROTATED',
      'CANTEEN_CREATED',
      'CANTEEN_DELETED'
    )
  );
