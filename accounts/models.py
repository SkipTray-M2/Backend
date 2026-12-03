import uuid
from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from django.db import models
from django.utils import timezone


class UserRole(models.TextChoices):
    SUPER_ADMIN = "SUPER_ADMIN", "Super Admin"
    UNI_ADMIN = "UNI_ADMIN", "University Admin"
    CANTEEN_ADMIN = "CANTEEN_ADMIN", "Canteen Admin"
    STAFF = "STAFF", "Canteen Staff"
    STUDENT = "STUDENT", "Student"
    TEACHER = "TEACHER", "Teacher"


class UserManager(BaseUserManager):
    def create_user(self, email: str, password: str | None = None, **extra_fields):
        if not email:
            raise ValueError("Users must have an email address.")
        normalized_email = self.normalize_email(email).lower().strip()
        extra_fields.setdefault("role", UserRole.STUDENT)
        extra_fields.setdefault("is_active", True)

        user = self.model(email=normalized_email, **extra_fields)
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, email: str, password: str | None = None, **extra_fields):
        extra_fields.setdefault("role", UserRole.SUPER_ADMIN)
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)

        if extra_fields.get("role") != UserRole.SUPER_ADMIN:
            raise ValueError("Superuser must have role=SUPER_ADMIN.")
        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")

        return self.create_user(email=email, password=password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=150)
    role = models.CharField(
        max_length=20,
        choices=UserRole.choices,
        default=UserRole.STUDENT,
    )
    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="users",
    )
    canteen_id = models.UUIDField(null=True, blank=True)
    strike_count = models.PositiveIntegerField(default=0)
    suspended_until = models.DateTimeField(null=True, blank=True)
    must_change_password = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(auto_now_add=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["full_name"]

    class Meta:
        db_table = "accounts_user"
        indexes = [
            models.Index(fields=["tenant", "role"]),
            models.Index(fields=["canteen_id"]),
        ]

    @property
    def is_suspended(self) -> bool:
        return bool(self.suspended_until and self.suspended_until > timezone.now())

    def __str__(self) -> str:
        return f"{self.email} ({self.role})"


class AdminProvisioningAuditLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="provisioning_actions",
    )
    target_user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="provisioned_events",
    )
    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="provisioning_logs",
    )
    assigned_role = models.CharField(max_length=20, choices=UserRole.choices)
    action = models.CharField(max_length=64, default="PROVISIONED")
    canteen_id = models.UUIDField(null=True, blank=True)
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "accounts_admin_provisioning_audit_log"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.actor.email} -> {self.target_user.email} [{self.action}]"


class StrikeAudit(models.Model):
    """Immutable audit log for student/teacher strike resets and updates."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="strike_audits",
    )
    student = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="strike_audit_events",
    )
    actor = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="strike_actions_performed",
    )
    previous_strike_count = models.PositiveIntegerField(default=0)
    new_strike_count = models.PositiveIntegerField(default=0)
    reason = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "strike_audit"
        ordering = ["-created_at"]