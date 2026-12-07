-- Add canteen lifecycle actions to admin_provisioning_audit_log_action_check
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
      'STRIKES_RESET',
      'PASSWORD_ROTATED',
      'CANTEEN_CREATED',
      'CANTEEN_DELETED'
    )
  );
