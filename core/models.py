"""
Database models for Caryvn SMM Reseller Platform.
"""
import uuid
import secrets
from decimal import Decimal
from django.db import models
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.utils import timezone


class UserManager(BaseUserManager):
    """Custom user manager for email and username-based authentication."""
    
    def create_user(self, email, username, password=None, **extra_fields):
        if not email:
            raise ValueError('Users must have an email address')
        if not username:
            raise ValueError('Users must have a username')
        email = self.normalize_email(email)
        user = self.model(email=email, username=username, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user
    
    def create_superuser(self, email, username, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('is_active', True)
        return self.create_user(email, username, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    """Custom User model with email and username authentication."""
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True, max_length=255)
    username = models.CharField(max_length=150, unique=True)
    first_name = models.CharField(max_length=150, blank=True)
    last_name = models.CharField(max_length=150, blank=True)
    
    # API Key for programmatic access
    api_key = models.CharField(max_length=64, unique=True, blank=True, null=True)
    
    # Status fields
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    is_verified = models.BooleanField(default=False)
    
    # Timestamps
    date_joined = models.DateTimeField(default=timezone.now)
    last_login = models.DateTimeField(null=True, blank=True)
    
    objects = UserManager()
    
    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = []
    
    class Meta:
        verbose_name = 'User'
        verbose_name_plural = 'Users'
        ordering = ['-date_joined']
    
    def __str__(self):
        return self.email
    
    def get_full_name(self):
        return f"{self.first_name} {self.last_name}".strip() or self.email
    
    def generate_api_key(self):
        """Generate a new API key for the user."""
        self.api_key = secrets.token_hex(32)
        self.save(update_fields=['api_key'])
        return self.api_key


class Wallet(models.Model):
    """User wallet for balance tracking."""
    
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='wallet')
    balance = models.DecimalField(max_digits=12, decimal_places=4, default=Decimal('0.0000'))
    currency = models.CharField(max_length=3, default='NGN')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        verbose_name = 'Wallet'
        verbose_name_plural = 'Wallets'
    
    def __str__(self):
        return f"{self.user.email} - {self.currency} {self.balance}"
    
    def create_pending_deposit(self, amount, payment_reference, payment_gateway='squad', description='Wallet top-up'):
        """Create a pending deposit transaction (Phase 1 of payment flow)."""
        amount = Decimal(str(amount))
        return Transaction.objects.create(
            wallet=self,
            type=Transaction.Type.DEPOSIT,
            amount=amount,
            description=description,
            balance_after=self.balance,  # Not yet credited
            status=Transaction.Status.PENDING,
            payment_reference=payment_reference,
            payment_gateway=payment_gateway,
        )
    
    def confirm_deposit(self, transaction):
        """Confirm a pending deposit and credit wallet (Phase 2 of payment flow). Idempotent."""
        from django.db import transaction as db_transaction

        with db_transaction.atomic():
            # Lock the wallet row to prevent concurrent double-crediting
            wallet = Wallet.objects.select_for_update().get(pk=self.pk)

            # Re-fetch transaction inside the lock to check status
            tx = Transaction.objects.select_for_update().get(pk=transaction.pk)
            if tx.status != Transaction.Status.PENDING:
                return wallet.balance  # Already processed, skip

            wallet.balance += tx.amount
            wallet.save(update_fields=['balance', 'updated_at'])

            tx.status = Transaction.Status.SUCCESS
            tx.balance_after = wallet.balance
            tx.save(update_fields=['status', 'balance_after'])

            # Update self to reflect new balance
            self.balance = wallet.balance
            return wallet.balance
    
    def fail_deposit(self, transaction):
        """Mark a pending deposit as failed."""
        if transaction.status != Transaction.Status.PENDING:
            return
        transaction.status = Transaction.Status.FAILED
        transaction.save(update_fields=['status'])
    
    def deposit(self, amount, description='Deposit'):
        """Add funds to wallet and create transaction (direct deposit, no payment gateway)."""
        amount = Decimal(str(amount))
        self.balance += amount
        self.save(update_fields=['balance', 'updated_at'])
        Transaction.objects.create(
            wallet=self,
            type=Transaction.Type.DEPOSIT,
            amount=amount,
            description=description,
            balance_after=self.balance,
            status=Transaction.Status.SUCCESS,
        )
        return self.balance
    
    def charge(self, amount, description='Order charge'):
        """Deduct funds from wallet atomically with row-level lock."""
        from django.db import transaction as db_transaction
        from django.db.models import F

        amount = Decimal(str(amount))
        with db_transaction.atomic():
            # Lock the wallet row to prevent concurrent reads of stale balance
            wallet = Wallet.objects.select_for_update().get(pk=self.pk)
            if wallet.balance < amount:
                raise ValueError('Insufficient balance')
            
            # Atomic database-level subtraction
            Wallet.objects.filter(pk=self.pk).update(
                balance=F('balance') - amount
            )
            # Refresh to get actual new balance
            wallet.refresh_from_db()
            self.balance = wallet.balance

            Transaction.objects.create(
                wallet=self,
                type=Transaction.Type.CHARGE,
                amount=-amount,
                description=description,
                balance_after=wallet.balance,
                status=Transaction.Status.SUCCESS,
            )
        return self.balance
    
    def refund(self, amount, description='Refund'):
        """Refund funds to wallet atomically with row-level lock."""
        from django.db import transaction as db_transaction
        from django.db.models import F

        amount = Decimal(str(amount))
        with db_transaction.atomic():
            # Lock the wallet row
            Wallet.objects.select_for_update().get(pk=self.pk)

            # Atomic database-level addition
            Wallet.objects.filter(pk=self.pk).update(
                balance=F('balance') + amount
            )
            # Refresh to get actual new balance
            self.refresh_from_db()

            Transaction.objects.create(
                wallet=self,
                type=Transaction.Type.REFUND,
                amount=amount,
                description=description,
                balance_after=self.balance,
                status=Transaction.Status.SUCCESS,
            )
        return self.balance


class Transaction(models.Model):
    """Wallet transaction history."""
    
    class Type(models.TextChoices):
        DEPOSIT = 'deposit', 'Deposit'
        CHARGE = 'charge', 'Order Charge'
        REFUND = 'refund', 'Refund'
        BONUS = 'bonus', 'Bonus'
    
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        SUCCESS = 'success', 'Success'
        FAILED = 'failed', 'Failed'
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    wallet = models.ForeignKey(Wallet, on_delete=models.CASCADE, related_name='transactions')
    type = models.CharField(max_length=20, choices=Type.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=4)
    description = models.CharField(max_length=255)
    balance_after = models.DecimalField(max_digits=12, decimal_places=4)
    reference = models.CharField(max_length=100, blank=True)  # Legacy field
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUCCESS)
    payment_reference = models.CharField(max_length=100, blank=True, null=True, unique=True)
    payment_gateway = models.CharField(max_length=20, blank=True)  # 'squad', 'manual', etc.
    payment_proof = models.TextField(blank=True, default='', help_text='Payment proof image as base64 data URI')
    hidden_by_user = models.BooleanField(default=False)  # Soft-delete: hidden from user's view
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Transaction'
        verbose_name_plural = 'Transactions'
    
    def __str__(self):
        return f"{self.type} - {self.amount} ({self.wallet.user.email})"


class Provider(models.Model):
    """SMM Provider (upstream panel) for multi-provider support."""
    
    name = models.CharField(max_length=100)  # e.g. "EngainsMedia", "SMMRocket"
    slug = models.SlugField(unique=True)  # e.g. "engainsmedia", "smmrocket"
    api_url = models.URLField()
    api_key = models.CharField(max_length=200)
    currency = models.CharField(max_length=3, default='NGN')  # NGN, USD, etc.
    exchange_rate = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal('1.00'),
        help_text='Conversion rate to NGN. Set 1.00 for NGN providers.'
    )
    is_active = models.BooleanField(default=True, help_text='Master on/off switch')
    show_inactive_services = models.BooleanField(
        default=False,
        help_text='When enabled, inactive services from this provider are visible to users'
    )
    sort_order = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        verbose_name = 'Provider'
        verbose_name_plural = 'Providers'
        ordering = ['sort_order', 'name']
    
    def __str__(self):
        return self.name


class ServiceCategory(models.Model):
    """Service category for organizing services."""
    
    name = models.CharField(max_length=100, unique=True)
    platform = models.CharField(max_length=50)  # Instagram, TikTok, YouTube, etc.
    slug = models.SlugField(unique=True)
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)
    
    class Meta:
        verbose_name = 'Service Category'
        verbose_name_plural = 'Service Categories'
        ordering = ['sort_order', 'name']
    
    def __str__(self):
        return f"{self.platform} - {self.name}"


class Service(models.Model):
    """SMM service (cached from provider)."""
    
    provider = models.ForeignKey(Provider, on_delete=models.CASCADE, null=True, blank=True, related_name='services')
    external_id = models.IntegerField()  # Service ID from the upstream SMM provider (unique per provider)
    name = models.CharField(max_length=255)
    category = models.ForeignKey(ServiceCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='services')
    category_name = models.CharField(max_length=100, blank=True)  # Raw category from provider
    
    # Pricing
    provider_rate = models.DecimalField(max_digits=10, decimal_places=4)  # Cost per 1000 (in provider's currency)
    provider_rate_ngn = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)  # Cost per 1000 converted to NGN
    user_rate = models.DecimalField(max_digits=10, decimal_places=4)  # Price per 1000 (with markup, in NGN)
    
    # Limits
    min_quantity = models.IntegerField(default=10)
    max_quantity = models.IntegerField(default=10000)
    
    # Type & Features
    service_type = models.CharField(max_length=50, default='Default')
    has_refill = models.BooleanField(default=False)
    has_cancel = models.BooleanField(default=False)
    average_time = models.CharField(max_length=100, blank=True)  # e.g., "1-2 hours"
    description = models.TextField(blank=True)
    
    # Status
    is_active = models.BooleanField(default=True)
    provider_is_active = models.BooleanField(default=True, help_text="True if the upstream provider currently offers this service")
    is_featured = models.BooleanField(default=False)
    
    # Timestamps
    last_synced = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['category_name', 'name']
        verbose_name = 'Service'
        verbose_name_plural = 'Services'
        unique_together = [('provider', 'external_id')]
    
    def __str__(self):
        return f"[{self.external_id}] {self.name}"
    
    def calculate_price(self, quantity):
        """Calculate price for given quantity."""
        return (self.user_rate / 1000) * Decimal(str(quantity))


class MarkupRule(models.Model):
    """Pricing markup rules."""
    
    class Level(models.TextChoices):
        GLOBAL = 'global', 'Global (all services)'
        PLATFORM = 'platform', 'Platform-wide'
        CATEGORY = 'category', 'Category-specific'
        SERVICE = 'service', 'Service-specific'
    
    name = models.CharField(max_length=100)
    level = models.CharField(max_length=20, choices=Level.choices)
    
    # Target (based on level)
    platform = models.CharField(max_length=50, blank=True)  # For platform level
    category = models.ForeignKey(ServiceCategory, on_delete=models.CASCADE, null=True, blank=True)
    category_name = models.CharField(max_length=255, blank=True)  # For category level (Multi-provider)
    service = models.ForeignKey(Service, on_delete=models.CASCADE, null=True, blank=True)
    
    # Markup type
    percentage = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0'))  # e.g., 20.00 = 20%
    fixed_addition = models.DecimalField(max_digits=10, decimal_places=4, default=Decimal('0'))  # Add to rate
    
    # Priority (higher = more priority)
    priority = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['-priority', 'level']
        verbose_name = 'Markup Rule'
        verbose_name_plural = 'Markup Rules'
    
    def __str__(self):
        return f"{self.name} ({self.level})"


class Order(models.Model):
    """Customer order."""
    
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        PROCESSING = 'processing', 'Processing'
        IN_PROGRESS = 'in_progress', 'In Progress'
        COMPLETED = 'completed', 'Completed'
        PARTIAL = 'partial', 'Partial'
        CANCELED = 'canceled', 'Canceled'
        REFUNDED = 'refunded', 'Refunded'
        FAILED = 'failed', 'Failed'

    class Source(models.TextChoices):
        WEB = 'web', 'Web'
        API = 'api', 'API'
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reseller_order_id = models.BigIntegerField(unique=True, null=True, blank=True, db_index=True, help_text='Auto-assigned sequential integer ID for SMM Panel API v2 reseller compatibility')
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='orders')
    service = models.ForeignKey(Service, on_delete=models.SET_NULL, null=True, related_name='orders')
    provider = models.ForeignKey(Provider, on_delete=models.SET_NULL, null=True, blank=True, related_name='orders')
    
    # Provider order info
    provider_order_id = models.CharField(max_length=100, blank=True)  # ID from SMM provider
    
    # Order details
    link = models.URLField(max_length=500)
    quantity = models.IntegerField()
    start_count = models.IntegerField(null=True, blank=True)
    remains = models.IntegerField(null=True, blank=True)
    
    # Pricing
    provider_rate = models.DecimalField(max_digits=10, decimal_places=4)
    provider_rate_ngn = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True) # Cost in NGN
    user_rate = models.DecimalField(max_digits=10, decimal_places=4)
    charge = models.DecimalField(max_digits=10, decimal_places=4)  # Total charged
    profit = models.DecimalField(max_digits=10, decimal_places=4, default=Decimal('0'))
    currency = models.CharField(max_length=3, default='NGN')
    
    # Status
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    status_updated_at = models.DateTimeField(auto_now=True)

    # Source — how the order was placed
    source = models.CharField(
        max_length=10,
        choices=Source.choices,
        default=Source.WEB,
        db_index=True,
        help_text='web = placed via dashboard, api = placed via reseller API key',
    )
    
    # Timestamps
    hidden_by_user = models.BooleanField(default=False)  # Soft-delete: hidden from user's view
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Order'
        verbose_name_plural = 'Orders'
        indexes = [
            models.Index(fields=['user', 'status'], name='order_user_status_idx'),
            models.Index(fields=['user', '-created_at'], name='order_user_date_idx'),
        ]
    
    def __str__(self):
        return f"Order {str(self.id)[:8]} - {self.status}"
    
    def calculate_profit(self):
        """Calculate profit for this order."""
        # Use NGN rate if available, fallback to raw rate
        rate_to_use = self.provider_rate_ngn if self.provider_rate_ngn is not None else self.provider_rate
        provider_cost = (rate_to_use / 1000) * self.quantity
        self.profit = self.charge - provider_cost
        return self.profit

    def save(self, *args, **kwargs):
        if self.reseller_order_id is None:
            from django.db.models import Max
            max_id = Order.objects.using('default').aggregate(m=Max('reseller_order_id'))['m'] or 0
            seq = max_id + 1
            while Order.objects.filter(reseller_order_id=seq).exclude(pk=self.pk).exists():
                seq += 1
            self.reseller_order_id = seq
        super().save(*args, **kwargs)


class Ticket(models.Model):
    """Support ticket."""
    
    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        PENDING = 'pending', 'Pending'
        ANSWERED = 'answered', 'Answered'
        CLOSED = 'closed', 'Closed'
    
    class Priority(models.TextChoices):
        LOW = 'low', 'Low'
        MEDIUM = 'medium', 'Medium'
        HIGH = 'high', 'High'
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='tickets')
    order = models.ForeignKey(Order, on_delete=models.SET_NULL, null=True, blank=True, related_name='tickets')
    
    subject = models.CharField(max_length=255)
    message = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    priority = models.CharField(max_length=20, choices=Priority.choices, default=Priority.MEDIUM)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Ticket'
        verbose_name_plural = 'Tickets'
    
    def __str__(self):
        return f"Ticket: {self.subject} ({self.status})"


class TicketReply(models.Model):
    """Reply to a support ticket."""
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name='replies')
    user = models.ForeignKey(User, on_delete=models.CASCADE)  # Can be user or admin
    message = models.TextField()
    is_admin = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['created_at']
        verbose_name = 'Ticket Reply'
        verbose_name_plural = 'Ticket Replies'


class APILog(models.Model):
    """Log for SMM provider API requests."""
    
    class Action(models.TextChoices):
        SERVICES = 'services', 'Get Services'
        BALANCE = 'balance', 'Get Balance'
        ADD = 'add', 'Add Order'
        STATUS = 'status', 'Get Status'
    
    action = models.CharField(max_length=20, choices=Action.choices)
    request_data = models.JSONField(default=dict)
    response_data = models.JSONField(default=dict)
    response_code = models.IntegerField(null=True)
    error = models.TextField(blank=True)
    duration_ms = models.IntegerField(null=True)  # Request duration in milliseconds
    
    provider = models.ForeignKey(Provider, on_delete=models.SET_NULL, null=True, blank=True)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    order = models.ForeignKey(Order, on_delete=models.SET_NULL, null=True, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['-created_at']
        verbose_name = 'API Log'
        verbose_name_plural = 'API Logs'
    
    def __str__(self):
        return f"{self.action} - {self.created_at}"


class UserActivity(models.Model):
    """Track user page visits and actions for admin monitoring."""
    
    class Action(models.TextChoices):
        PAGE_VISIT = 'page_visit', 'Page Visit'
        CLICK = 'click', 'Click'
        ORDER = 'order', 'Order Placed'
        LOGIN = 'login', 'Login'
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='activities')
    action = models.CharField(max_length=20, choices=Action.choices, default=Action.PAGE_VISIT)
    page = models.CharField(max_length=500)  # URL path e.g. /dashboard
    metadata = models.JSONField(default=dict, blank=True)  # Extra context
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['-created_at']
        verbose_name = 'User Activity'
        verbose_name_plural = 'User Activities'
        indexes = [
            models.Index(fields=['user', '-created_at']),
        ]
    
    def __str__(self):
        return f"{self.user.email} - {self.action} - {self.page}"


class UserSession(models.Model):
    """
    Tracks active user device sessions for multi-device management,
    security audit, and remote revocation.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='sessions')
    session_key = models.CharField(max_length=255, unique=True, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=500, blank=True)
    device_type = models.CharField(max_length=50, default='Desktop')  # Desktop, Mobile, Tablet
    browser = models.CharField(max_length=100, default='Unknown Browser')
    os = models.CharField(max_length=100, default='Unknown OS')
    location = models.CharField(max_length=255, default='Unknown Location')
    is_active = models.BooleanField(default=True)
    last_active_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-last_active_at']
        verbose_name = 'User Session'
        verbose_name_plural = 'User Sessions'
        indexes = [
            models.Index(fields=['user', '-last_active_at']),
            models.Index(fields=['session_key']),
        ]

    def __str__(self):
        return f"{self.user.email} - {self.device_type} ({self.browser} on {self.os})"


class AdminAuditLog(models.Model):
    """
    Immutable forensic audit log recording sensitive staff and system actions:
    manual balance adjustments, service markup edits, provider secret changes,
    manual order status overrides, and role changes.
    """
    class Action(models.TextChoices):
        BALANCE_ADJUSTMENT = 'balance_adjustment', 'Manual Balance Adjustment'
        SERVICE_PRICE_UPDATE = 'service_price_update', 'Service Price / Margin Override'
        PROVIDER_UPDATE = 'provider_update', 'Provider Configuration Update'
        ORDER_STATUS_OVERRIDE = 'order_status_override', 'Order Status Override / Refund'
        USER_ROLE_CHANGE = 'user_role_change', 'User Role / Permission Change'
        SYSTEM_SETTING = 'system_setting', 'System Setting Update'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='admin_actions')
    action = models.CharField(max_length=50, choices=Action.choices)
    target_model = models.CharField(max_length=100)  # e.g. 'CustomUser', 'Order', 'Service', 'Provider'
    target_id = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    changes = models.JSONField(default=dict, blank=True)  # e.g. {"before": ..., "after": ...}
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Admin Audit Log'
        verbose_name_plural = 'Admin Audit Logs'
        indexes = [
            models.Index(fields=['action', '-created_at']),
            models.Index(fields=['actor', '-created_at']),
            models.Index(fields=['target_model', 'target_id']),
        ]

    def __str__(self):
        actor_email = self.actor.email if self.actor else 'System'
        return f"[{self.get_action_display()}] by {actor_email} at {self.created_at.strftime('%Y-%m-%d %H:%M')}"


class SiteSettings(models.Model):
    """Singleton model for site-wide settings."""
    # NOTE: show_inactive_services moved to per-provider Provider.show_inactive_services
    show_inactive_services = models.BooleanField(
        default=False,
        help_text='Legacy field — inactive service visibility is now per-provider'
    )
    
    # Manual Bank Deposit Settings
    manual_bank_name = models.CharField(max_length=100, blank=True, help_text='e.g. Opay, Kuda, GTBank')
    manual_account_name = models.CharField(max_length=100, blank=True, help_text='Name on the receiving account')
    manual_account_number = models.CharField(max_length=50, blank=True, help_text='Receiving account number')

    # Crypto Deposit Settings
    binance_pay_id = models.CharField(max_length=100, blank=True, help_text='Admin Binance Pay ID shown to users')
    binance_pay_qr = models.TextField(blank=True, default='', help_text='QR code image as base64 data URI (e.g. data:image/png;base64,...)')
    crypto_usdt_trc20 = models.CharField(max_length=200, blank=True, help_text='USDT-TRC20 wallet address')
    crypto_usdt_bep20 = models.CharField(max_length=200, blank=True, help_text='USDT-BEP20 wallet address')
    crypto_sol = models.CharField(max_length=200, blank=True, help_text='SOL wallet address')
    
    # Payment Method Toggles
    squad_enabled = models.BooleanField(
        default=True,
        help_text='Allow users to deposit using the Squad (card/online) payment gateway'
    )
    nexapay_enabled = models.BooleanField(
        default=True,
        help_text='Allow users to deposit using the NexaPay (virtual bank account) payment gateway'
    )
    manual_bank_enabled = models.BooleanField(
        default=True,
        help_text='Allow users to deposit via manual bank transfer'
    )
    crypto_enabled = models.BooleanField(
        default=True,
        help_text='Allow users to deposit via Crypto (Binance Pay / On-Chain)'
    )

    # Financial Settings
    min_topup_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('500.00'), help_text='Minimum allowed top-up amount')
    provider_balance_alert_threshold = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('15.00'),
        help_text='Alert admin when any active provider balance drops below this amount (USD)'
    )

    class Meta:
        verbose_name = 'Site Settings'
        verbose_name_plural = 'Site Settings'
    
    def __str__(self):
        return 'Site Settings'
    
    @classmethod
    def load(cls):
        """Get or create the singleton settings instance."""
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj
    
    def save(self, *args, **kwargs):
        self.pk = 1  # Enforce singleton
        super().save(*args, **kwargs)


class AdminNotification(models.Model):
    """System, provider balance, and critical order alerts for administrators."""

    class NotificationType(models.TextChoices):
        LOW_PROVIDER_BALANCE = 'low_provider_balance', 'Low Provider Balance'
        ORDER_FAILED = 'order_failed', 'Order Failed'
        SYSTEM = 'system', 'System Alert'

    class Severity(models.TextChoices):
        INFO = 'info', 'Info'
        WARNING = 'warning', 'Warning'
        CRITICAL = 'critical', 'Critical'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name='admin_notifications')
    notification_type = models.CharField(max_length=50, choices=NotificationType.choices, default=NotificationType.SYSTEM)
    severity = models.CharField(max_length=20, choices=Severity.choices, default=Severity.INFO)
    title = models.CharField(max_length=255)
    message = models.TextField()
    data = models.JSONField(default=dict, blank=True)
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Admin Notification'
        verbose_name_plural = 'Admin Notifications'

    def __str__(self):
        return f"[{self.severity.upper()}] {self.title}"


# Signal to create wallet when user is created
from django.db.models.signals import post_save, post_delete, pre_save
from django.dispatch import receiver

@receiver(post_save, sender=User)
def create_user_wallet(sender, instance, created, **kwargs):
    if created:
        Wallet.objects.create(user=instance)


@receiver(post_save, sender=Order)
def assign_reseller_order_id(sender, instance, created, **kwargs):
    """Auto-assign a sequential integer reseller_order_id if not already set."""
    if instance.reseller_order_id is None:
        from django.db.models import Max
        max_id = Order.objects.using('default').aggregate(m=Max('reseller_order_id'))['m'] or 0
        seq = max_id + 1
        while Order.objects.filter(reseller_order_id=seq).exclude(pk=instance.pk).exists():
            seq += 1
        Order.objects.filter(pk=instance.pk).update(reseller_order_id=seq)
        instance.reseller_order_id = seq


@receiver(post_save, sender=Order)
def auto_resolve_order_admin_notifications(sender, instance, **kwargs):
    """When an order reaches a terminal state (completed, canceled, refunded), auto-mark its admin alerts as read."""
    if instance.status in (Order.Status.COMPLETED, Order.Status.CANCELED, Order.Status.REFUNDED):
        from django.db.models import Q
        short_id = str(instance.id)[:8]
        AdminNotification.objects.filter(
            Q(data__order_id=str(instance.id)) | Q(title__icontains=short_id),
            is_read=False,
        ).update(is_read=True)


@receiver(post_delete, sender=Order)
def auto_delete_order_admin_notifications(sender, instance, **kwargs):
    """When an order is deleted, clean up its admin alerts."""
    from django.db.models import Q
    short_id = str(instance.id)[:8]
    AdminNotification.objects.filter(
        Q(data__order_id=str(instance.id)) | Q(title__icontains=short_id)
    ).delete()

class PopupCard(models.Model):
    """Announcement or Ad cards displayed on the user dashboard."""
    
    class Placement(models.TextChoices):
        POPUP = 'POPUP', 'Popup Modal'
        BANNER = 'BANNER', 'Dashboard In-Feed Banner'

    class DisplayMode(models.TextChoices):
        STANDARD = 'STANDARD', 'Standard (copy on the creative)'
        CREATIVE = 'CREATIVE', 'Creative only (art with a quiet CTA)'

    class CtaStyle(models.TextChoices):
        BUTTON = 'BUTTON', 'Solid button'
        LINK = 'LINK', 'Text link'
        NONE = 'NONE', 'No call to action'

    class Overlay(models.TextChoices):
        NONE = 'NONE', 'None (full brightness)'
        SOFT = 'SOFT', 'Soft scrim'
        STRONG = 'STRONG', 'Strong scrim'

    title = models.CharField(max_length=200, blank=True, null=True)
    description = models.TextField(blank=True, help_text="Optional text content for the card")
    image = models.CharField(max_length=500, blank=True, null=True, help_text="Image URL or Cloudinary CDN link")
    action_url = models.URLField(blank=True, max_length=500, help_text="Optional link when card is clicked")
    action_text = models.CharField(max_length=50, blank=True, default="Learn More", help_text="Text to display on the action button (e.g., 'Learn More', 'Buy Now')")
    placement_type = models.CharField(max_length=20, choices=Placement.choices, default=Placement.POPUP, help_text="Where this ad is displayed")
    display_mode = models.CharField(max_length=20, choices=DisplayMode.choices, default=DisplayMode.STANDARD, help_text="In-feed banner: standard copy block, or the creative alone")
    show_badge = models.BooleanField(default=True, help_text="In-feed banner: show the 'Special Announcement' badge")
    show_description = models.BooleanField(default=True, help_text="In-feed banner: show the description body")
    cta_style = models.CharField(max_length=20, choices=CtaStyle.choices, default=CtaStyle.BUTTON, help_text="In-feed banner: how the call to action is drawn")
    overlay = models.CharField(max_length=20, choices=Overlay.choices, default=Overlay.NONE, help_text="In-feed banner: shade behind the copy so it stays readable on busy artwork")
    impressions_count = models.PositiveIntegerField(default=0, help_text="Total views/impressions")
    clicks_count = models.PositiveIntegerField(default=0, help_text="Total clicks on action button")
    
    is_active = models.BooleanField(default=True)
    order = models.IntegerField(default=0, help_text="Lower numbers appear first")
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['order', '-created_at']
        verbose_name = 'Popup Card'
        verbose_name_plural = 'Popup Cards'
    
    def __str__(self):
        return f"{self.title or 'Untitled Ad'} ({self.placement_type}) - {'Active' if self.is_active else 'Inactive'}"

# Signal to auto-delete legacy image files when a PopupCard is deleted or changed
import os

@receiver(post_delete, sender=PopupCard)
def auto_delete_popup_image_on_delete(sender, instance, **kwargs):
    """Deletes local file from filesystem when corresponding PopupCard object is deleted if applicable."""
    if instance.image:
        try:
            if hasattr(instance.image, 'path') and os.path.isfile(instance.image.path):
                os.remove(instance.image.path)
        except Exception:
            pass

@receiver(pre_save, sender=PopupCard)
def auto_delete_popup_image_on_change(sender, instance, **kwargs):
    """Deletes old local file from filesystem when corresponding PopupCard object is updated if applicable."""
    if not instance.pk:
        return False

    try:
        old_file = PopupCard.objects.get(pk=instance.pk).image
    except PopupCard.DoesNotExist:
        return False

    new_file = instance.image
    if old_file and old_file != new_file:
        try:
            if hasattr(old_file, 'path') and os.path.isfile(old_file.path):
                os.remove(old_file.path)
        except Exception:
            pass


# =============================================================================
# Headless CMS Blog Models
# =============================================================================

class BlogAuthor(models.Model):
    """Author profile for Caryvn blog articles (essential for Google E-E-A-T)."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150)
    role = models.CharField(max_length=150, default='Editor In Chief')
    avatar_url = models.URLField(max_length=500, blank=True, null=True)
    bio = models.TextField(blank=True)
    social_x = models.URLField(max_length=300, blank=True, null=True)
    social_linkedin = models.URLField(max_length=300, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'Blog Author'
        verbose_name_plural = 'Blog Authors'

    def __str__(self):
        return f"{self.name} ({self.role})"


class BlogCategory(models.Model):
    """Category taxonomy for Caryvn blog articles."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=120, unique=True)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'Blog Category'
        verbose_name_plural = 'Blog Categories'

    def __str__(self):
        return self.name


class BlogPost(models.Model):
    """Full-featured dynamic blog post model with custom SEO & CTA controls."""

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Draft'
        PUBLISHED = 'PUBLISHED', 'Published'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=300)
    slug = models.SlugField(max_length=350, unique=True, db_index=True)
    excerpt = models.TextField(blank=True, help_text="Short summary for search snippets and cards")
    content = models.TextField(help_text="Full HTML/Markdown formatted content")
    featured_image = models.URLField(max_length=500, blank=True, null=True, help_text="Cloudinary CDN or asset URL")
    
    author = models.ForeignKey(BlogAuthor, on_delete=models.SET_NULL, null=True, blank=True, related_name='posts')
    category = models.ForeignKey(BlogCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name='posts')
    
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PUBLISHED, db_index=True)
    featured = models.BooleanField(default=False, help_text="Feature on blog hero / homepage")
    read_time = models.CharField(max_length=50, default='5 min read')
    views_count = models.PositiveIntegerField(default=0)
    
    published_at = models.DateTimeField(default=timezone.now, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # SEO & Schema.org Rich Snippet Metadata
    seo_title = models.CharField(max_length=300, blank=True, help_text="Custom <title> tag override")
    seo_description = models.TextField(blank=True, help_text="Custom <meta description> tag override")
    canonical_url = models.URLField(max_length=500, blank=True, null=True, help_text="Custom canonical link")
    focus_keyword = models.CharField(max_length=150, blank=True)
    faqs = models.JSONField(default=list, blank=True, help_text="List of {q: '...', a: '...'} for Schema.org FAQPage")

    # Custom Target Conversion CTA
    cta_title = models.CharField(max_length=255, default="Boost Your Social Media Accounts Now!", blank=True)
    cta_description = models.TextField(default="It's fun and easy. Just choose the amount of followers, likes, or views that suits your needs, and blast off to insane account growth.", blank=True)
    cta_button_text = models.CharField(max_length=100, default="Get Boosting Now!", blank=True)
    cta_url = models.CharField(max_length=300, default="/register", blank=True)

    class Meta:
        ordering = ['-published_at', '-created_at']
        verbose_name = 'Blog Post'
        verbose_name_plural = 'Blog Posts'

    def __str__(self):
        return f"{self.title} ({self.status})"


class Announcement(models.Model):
    """Scrolling announcement ticker updates on the user dashboard."""
    
    class BadgeColor(models.TextChoices):
        EMERALD = 'emerald', 'Green (Status / Live)'
        PRIMARY = 'primary', 'Blue (New Feature / Info)'
        AMBER = 'amber', 'Yellow (Promo / Notice)'
        PURPLE = 'purple', 'Purple (Special)'
        ROSE = 'rose', 'Red (Urgent / Alert)'

    text = models.CharField(max_length=300, help_text="The announcement text")
    link_url = models.URLField(max_length=500, blank=True, null=True, help_text="Optional external or internal link")
    link_text = models.CharField(max_length=100, blank=True, null=True, help_text="Optional anchor text (e.g., 'zapotp.com')")
    color = models.CharField(max_length=20, choices=BadgeColor.choices, default=BadgeColor.PRIMARY)
    is_ping = models.BooleanField(default=False, help_text="Pulsing ping animation on the indicator dot")
    is_active = models.BooleanField(default=True, help_text="Toggle visibility")
    sort_order = models.IntegerField(default=0, help_text="Lower numbers appear first")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['sort_order', '-created_at']
        verbose_name = 'Announcement'
        verbose_name_plural = 'Announcements'

    def __str__(self):
        return f"{self.text[:50]} ({self.color}) - {'Active' if self.is_active else 'Inactive'}"


class OTPProviderSetting(models.Model):
    """
    Configuration settings for ZapOTP upstream virtual number provider.
    Singleton pattern - only one active configuration should exist.
    """
    api_key = models.CharField(max_length=255, blank=True, help_text="ZapOTP Bearer API Key")
    base_url = models.URLField(default="https://zapotp.com/account/api/v1", help_text="ZapOTP Base API Endpoint")
    is_active = models.BooleanField(default=True, help_text="Master toggle to enable/disable OTP verification service")
    
    # Hybrid Pricing Config
    markup_percentage = models.DecimalField(
        max_digits=6, 
        decimal_places=2, 
        default=Decimal('30.00'), 
        help_text="Markup percentage applied on top of ZapOTP base price (e.g. 30.00 for 30%)"
    )
    min_margin = models.DecimalField(
        max_digits=10, 
        decimal_places=2, 
        default=Decimal('150.00'), 
        help_text="Minimum profit floor in NGN per number (e.g. 150.00 NGN)"
    )
    
    # Float & Health Monitoring
    low_balance_threshold = models.DecimalField(
        max_digits=12, 
        decimal_places=2, 
        default=Decimal('15000.00'), 
        help_text="ZapOTP wallet balance threshold below which admins are alerted"
    )
    cached_balance = models.DecimalField(
        max_digits=12, 
        decimal_places=2, 
        default=Decimal('0.00'), 
        help_text="Last known upstream ZapOTP balance"
    )
    last_balance_check = models.DateTimeField(null=True, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'OTP Provider Setting'
        verbose_name_plural = 'OTP Provider Settings'

    def __str__(self):
        return f"ZapOTP Config ({'Enabled' if self.is_active else 'Disabled'}) - Markup: {self.markup_percentage}% (Min: ₦{self.min_margin})"

    @classmethod
    def get_settings(cls):
        """Get or create the singleton settings instance."""
        obj, _ = cls.objects.get_or_create(id=1)
        return obj

    def calculate_price(self, base_cost):
        """
        Calculate user charge using Hybrid markup model:
        user_price = max(base_cost * (1 + markup_pct/100), base_cost + min_margin)
        """
        base = Decimal(str(base_cost))
        pct_multiplier = Decimal('1.0') + (self.markup_percentage / Decimal('100.0'))
        pct_price = (base * pct_multiplier).quantize(Decimal('1.00'))
        flat_price = (base + self.min_margin).quantize(Decimal('1.00'))
        return max(pct_price, flat_price)


class OTPOrder(models.Model):
    """
    Virtual number rental order for SMS OTP verification.
    """
    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending (Listening for SMS)'
        RECEIVED = 'RECEIVED', 'Received (Code Delivered)'
        CANCELED = 'CANCELED', 'Canceled (Refunded)'
        EXPIRED = 'EXPIRED', 'Expired (Auto-Refunded)'
        REFUNDED = 'REFUNDED', 'Refunded'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='otp_orders')
    
    # ZapOTP Upstream Details
    provider_order_id = models.CharField(max_length=100, db_index=True, help_text="ZapOTP order ID")
    phone_number = models.CharField(max_length=50, help_text="Rented phone number")
    country = models.CharField(max_length=10, default='US', help_text="ISO country code")
    service_id = models.CharField(max_length=100, help_text="ZapOTP service identifier (e.g. whatsapp)")
    service_name = models.CharField(max_length=150, help_text="Display service name (e.g. WhatsApp)")
    provider = models.CharField(max_length=50, default='global', help_text="ZapOTP provider pool")

    # Financial & Ledger Details (NGN)
    provider_cost = models.DecimalField(max_digits=12, decimal_places=2, help_text="Cost charged by ZapOTP in NGN")
    user_charge = models.DecimalField(max_digits=12, decimal_places=2, help_text="Amount deducted from user wallet in NGN")
    profit = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), help_text="user_charge - provider_cost")

    # SMS Verification Status & Data
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    sms_code = models.CharField(max_length=50, blank=True, null=True, help_text="Extracted verification code")
    full_sms = models.TextField(blank=True, default='', help_text="Full received SMS text body")
    sms_messages = models.JSONField(default=list, blank=True, help_text="List of received SMS messages")
    
    # Time Tracking & Auto-Expiry
    expires_at = models.DateTimeField(db_index=True, help_text="When order expires and becomes eligible for auto-refund")
    received_at = models.DateTimeField(null=True, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'OTP Order'
        verbose_name_plural = 'OTP Orders'
        indexes = [
            models.Index(fields=['user', '-created_at']),
            models.Index(fields=['status', 'expires_at']),
        ]

    def __str__(self):
        return f"{self.service_name} ({self.phone_number}) - {self.status} (₦{self.user_charge})"


