"""
DRF Serializers for Caryvn API.
"""
from rest_framework import serializers
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from .models import (
    Wallet, Transaction, ServiceCategory, Service,
    Order, Ticket, TicketReply, MarkupRule, APILog, PopupCard,
    BlogAuthor, BlogCategory, BlogPost, Announcement,
    OTPProviderSetting, OTPOrder
)

User = get_user_model()


# === Auth Serializers ===

class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=True, validators=[validate_password])
    password2 = serializers.CharField(write_only=True, required=True)

    class Meta:
        model = User
        fields = ('email', 'username', 'password', 'password2', 'first_name', 'last_name')

    def validate(self, attrs):
        if attrs['password'] != attrs['password2']:
            raise serializers.ValidationError({"password": "Passwords don't match."})
        return attrs

    def create(self, validated_data):
        validated_data.pop('password2')
        user = User.objects.create_user(**validated_data)
        return user


class LoginSerializer(serializers.Serializer):
    login = serializers.CharField(required=True)
    password = serializers.CharField(required=True, write_only=True)


class UserSerializer(serializers.ModelSerializer):
    balance = serializers.DecimalField(source='wallet.balance', max_digits=12, decimal_places=4, read_only=True)
    
    class Meta:
        model = User
        fields = ('id', 'email', 'first_name', 'last_name', 'username', 'balance',
                  'is_verified', 'is_staff', 'date_joined', 'api_key')
        read_only_fields = ('id', 'email', 'is_verified', 'is_staff', 'date_joined', 'api_key')


class UserProfileUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'username')


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(required=True, write_only=True)
    new_password = serializers.CharField(required=True, write_only=True, validators=[validate_password])


# === Wallet Serializers ===

class WalletSerializer(serializers.ModelSerializer):
    class Meta:
        model = Wallet
        fields = ('balance', 'currency', 'updated_at')
        read_only_fields = fields


class TransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Transaction
        fields = ('id', 'type', 'amount', 'description', 'balance_after', 'status', 'reference', 'payment_reference', 'payment_gateway', 'payment_proof', 'created_at')
        read_only_fields = fields


# === Service Serializers ===

class ServiceCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = ServiceCategory
        fields = ('id', 'name', 'platform', 'slug')


class ServiceSerializer(serializers.ModelSerializer):
    category = ServiceCategorySerializer(read_only=True)
    provider_name = serializers.CharField(source='provider.name', read_only=True, default='')
    
    class Meta:
        model = Service
        fields = ('id', 'external_id', 'name', 'category', 'category_name',
                  'user_rate', 'min_quantity', 'max_quantity', 'service_type',
                  'has_refill', 'has_cancel', 'average_time', 'description',
                  'is_featured', 'provider_name')


class ServiceListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for service lists."""
    avg_completion_time = serializers.SerializerMethodField()
    provider_name = serializers.CharField(source='provider.name', read_only=True, default='')

    class Meta:
        model = Service
        fields = ('id', 'external_id', 'name', 'category_name', 'user_rate',
                  'min_quantity', 'max_quantity', 'has_refill', 'has_cancel',
                  'is_featured', 'is_active', 'provider_is_active', 'avg_completion_time', 'provider_name')

    def get_avg_completion_time(self, obj):
        """Calculate average completion time from the last 20 completed orders."""
        from .models import Order
        recent = (
            Order.objects
            .filter(service=obj, status='completed', completed_at__isnull=False)
            .order_by('-completed_at')
            .values_list('created_at', 'completed_at')[:20]
        )
        if not recent:
            return None

        total_seconds = sum(
            (completed - created).total_seconds()
            for created, completed in recent
        )
        avg_seconds = total_seconds / len(recent)

        # Human-readable format
        if avg_seconds < 60:
            return "~less than a minute"
        elif avg_seconds < 3600:
            mins = round(avg_seconds / 60)
            return f"~{mins} minute{'s' if mins != 1 else ''}"
        elif avg_seconds < 86400:
            hours = round(avg_seconds / 3600)
            return f"~{hours} hour{'s' if hours != 1 else ''}"
        else:
            days = round(avg_seconds / 86400)
            return f"~{days} day{'s' if days != 1 else ''}"


# === Order Serializers ===

class OrderCreateSerializer(serializers.Serializer):
    service_id = serializers.IntegerField(required=True)
    link = serializers.URLField(required=True, max_length=500)
    quantity = serializers.IntegerField(required=True, min_value=1)
    
    def validate(self, attrs):
        try:
            service = Service.objects.get(id=attrs['service_id'], is_active=True)
        except Service.DoesNotExist:
            raise serializers.ValidationError({"service_id": "Service not found or inactive."})
        
        quantity = attrs['quantity']
        if quantity < service.min_quantity:
            raise serializers.ValidationError({
                "quantity": f"Minimum quantity is {service.min_quantity}"
            })
        if quantity > service.max_quantity:
            raise serializers.ValidationError({
                "quantity": f"Maximum quantity is {service.max_quantity}"
            })
        
        attrs['service'] = service
        return attrs


class OrderSerializer(serializers.ModelSerializer):
    service_name = serializers.SerializerMethodField()
    service_id = serializers.SerializerMethodField()
    service_has_refill = serializers.SerializerMethodField()
    provider_name = serializers.CharField(source='provider.name', read_only=True, default='')
    avg_completion_time = serializers.SerializerMethodField()
    
    class Meta:
        model = Order
        fields = ('id', 'reseller_order_id', 'service_id', 'service_name', 'link', 'quantity',
                  'charge', 'status', 'start_count', 'remains', 'source', 'created_at', 'completed_at',
                  'service_has_refill', 'provider_name', 'avg_completion_time')
        read_only_fields = fields

    def get_service_name(self, obj):
        return obj.service.name if obj.service else 'Custom Service'

    def get_service_id(self, obj):
        return obj.service.id if obj.service else None

    def get_service_has_refill(self, obj):
        return bool(obj.service.has_refill) if obj.service else False

    def get_avg_completion_time(self, obj):
        if not obj.service:
            return None
        from .models import Order
        recent = (
            Order.objects
            .filter(service=obj.service, status='completed', completed_at__isnull=False)
            .order_by('-completed_at')
            .values_list('created_at', 'completed_at')[:20]
        )
        if not recent:
            return None

        total_seconds = sum((completed - created).total_seconds() for created, completed in recent)
        avg_seconds = total_seconds / len(recent)

        if avg_seconds < 60: return "~less than a minute"
        elif avg_seconds < 3600: return f"~{round(avg_seconds / 60)} minute{'s' if round(avg_seconds / 60) != 1 else ''}"
        elif avg_seconds < 86400: return f"~{round(avg_seconds / 3600)} hour{'s' if round(avg_seconds / 3600) != 1 else ''}"
        else: return f"~{round(avg_seconds / 86400)} day{'s' if round(avg_seconds / 86400) != 1 else ''}"


class OrderDetailSerializer(serializers.ModelSerializer):
    service = ServiceSerializer(read_only=True)
    
    class Meta:
        model = Order
        fields = ('id', 'service', 'link', 'quantity', 'charge', 'status',
                  'start_count', 'remains', 'provider_order_id', 'created_at', 'completed_at')
        read_only_fields = fields


# === Ticket Serializers ===

class TicketReplySerializer(serializers.ModelSerializer):
    user_email = serializers.CharField(source='user.email', read_only=True)
    
    class Meta:
        model = TicketReply
        fields = ('id', 'message', 'user_email', 'is_admin', 'created_at')
        read_only_fields = ('id', 'user_email', 'is_admin', 'created_at')


class TicketSerializer(serializers.ModelSerializer):
    replies = TicketReplySerializer(many=True, read_only=True)
    order_id = serializers.UUIDField(write_only=True, required=False, allow_null=True)
    user_email = serializers.CharField(source='user.email', read_only=True)
    
    class Meta:
        model = Ticket
        fields = ('id', 'subject', 'message', 'status', 'priority', 
                  'order', 'order_id', 'replies', 'user_email', 'created_at', 'updated_at')
        read_only_fields = ('id', 'status', 'replies', 'user_email', 'created_at', 'updated_at', 'order')
    
    def create(self, validated_data):
        order_id = validated_data.pop('order_id', None)
        if order_id:
            validated_data['order_id'] = order_id
        return super().create(validated_data)


class TicketListSerializer(serializers.ModelSerializer):
    user_email = serializers.CharField(source='user.email', read_only=True)
    class Meta:
        model = Ticket
        fields = ('id', 'subject', 'status', 'priority', 'user_email', 'created_at', 'updated_at')


class TicketReplyCreateSerializer(serializers.Serializer):
    message = serializers.CharField(required=True)


# === Admin Serializers ===

class MarkupRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = MarkupRule
        fields = '__all__'


class APILogSerializer(serializers.ModelSerializer):
    user_email = serializers.CharField(source='user.email', read_only=True)
    
    class Meta:
        model = APILog
        fields = ('id', 'action', 'request_data', 'response_data', 'response_code',
                  'error', 'duration_ms', 'user_email', 'order', 'created_at')


class AdminOrderSerializer(serializers.ModelSerializer):
    """Order serializer for admin with profit info."""
    user_email = serializers.CharField(source='user.email', read_only=True)
    service_id = serializers.IntegerField(source='service.id', read_only=True, allow_null=True)
    service_external_id = serializers.IntegerField(source='service.external_id', read_only=True, allow_null=True)
    service_name = serializers.SerializerMethodField()
    service_has_refill = serializers.BooleanField(source='service.has_refill', read_only=True)
    provider_name = serializers.CharField(source='provider.name', read_only=True, default='')
    
    class Meta:
        model = Order
        fields = ('id', 'user_email', 'service_id', 'service_external_id', 'service_name', 'link', 'quantity',
                  'provider_rate', 'user_rate', 'charge', 'profit', 'status',
                  'provider_order_id', 'start_count', 'remains', 'source', 'created_at',
                  'service_has_refill', 'provider_name')

    def get_service_name(self, obj):
        return obj.service.name if obj.service else 'Custom Service'


class AdminUserSerializer(serializers.ModelSerializer):
    balance = serializers.DecimalField(source='wallet.balance', max_digits=12, decimal_places=4, read_only=True)
    total_orders = serializers.SerializerMethodField()
    total_spent = serializers.SerializerMethodField()
    
    class Meta:
        model = User
        fields = ('id', 'username', 'email', 'first_name', 'last_name', 'balance',
                  'is_active', 'is_staff', 'total_orders', 'total_spent', 'date_joined')
    
    def get_total_orders(self, obj):
        return obj.orders.count()
    
    def get_total_spent(self, obj):
        from django.db.models import Sum
        result = obj.orders.filter(status__in=['completed', 'partial']).aggregate(Sum('charge'))
        return result['charge__sum'] or 0

class PopupCardSerializer(serializers.ModelSerializer):
    class Meta:
        model = PopupCard
        fields = (
            'id', 'title', 'description', 'image', 'action_url', 
            'action_text', 'placement_type', 'display_mode', 'show_badge',
            'show_description', 'cta_style', 'overlay', 'impressions_count', 
            'clicks_count', 'order', 'is_active', 'created_at'
        )
        read_only_fields = ('id', 'impressions_count', 'clicks_count', 'created_at')


# === Blog Serializers ===

class BlogAuthorSerializer(serializers.ModelSerializer):
    posts_count = serializers.SerializerMethodField()

    class Meta:
        model = BlogAuthor
        fields = ('id', 'name', 'role', 'avatar_url', 'bio', 'social_x', 'social_linkedin', 'posts_count', 'created_at')

    def get_posts_count(self, obj):
        return obj.posts.filter(status='PUBLISHED').count()


class BlogCategorySerializer(serializers.ModelSerializer):
    posts_count = serializers.SerializerMethodField()

    class Meta:
        model = BlogCategory
        fields = ('id', 'name', 'slug', 'description', 'posts_count', 'created_at')

    def get_posts_count(self, obj):
        return obj.posts.filter(status='PUBLISHED').count()


class BlogPostListSerializer(serializers.ModelSerializer):
    author_name = serializers.CharField(source='author.name', read_only=True, default='Admin')
    author_avatar = serializers.CharField(source='author.avatar_url', read_only=True, default='')
    category_name = serializers.CharField(source='category.name', read_only=True, default='General')
    category_slug = serializers.CharField(source='category.slug', read_only=True, default='general')

    class Meta:
        model = BlogPost
        fields = (
            'id', 'title', 'slug', 'excerpt', 'featured_image',
            'author_name', 'author_avatar', 'category_name', 'category_slug',
            'status', 'featured', 'read_time', 'views_count',
            'published_at', 'created_at'
        )


class BlogPostDetailSerializer(serializers.ModelSerializer):
    author = BlogAuthorSerializer(read_only=True)
    category = BlogCategorySerializer(read_only=True)
    author_name = serializers.CharField(source='author.name', read_only=True, default='Admin')
    author_avatar = serializers.CharField(source='author.avatar_url', read_only=True, default='')
    category_name = serializers.CharField(source='category.name', read_only=True, default='General')
    category_slug = serializers.CharField(source='category.slug', read_only=True, default='general')
    author_id = serializers.UUIDField(write_only=True, required=False, allow_null=True)
    category_id = serializers.UUIDField(write_only=True, required=False, allow_null=True)

    class Meta:
        model = BlogPost
        fields = (
            'id', 'title', 'slug', 'excerpt', 'content', 'featured_image',
            'author', 'category', 'author_name', 'author_avatar', 'category_name', 'category_slug',
            'author_id', 'category_id',
            'status', 'featured', 'read_time', 'views_count',
            'published_at', 'created_at', 'updated_at',
            'seo_title', 'seo_description', 'canonical_url', 'focus_keyword',
            'faqs', 'cta_title', 'cta_description', 'cta_button_text', 'cta_url'
        )


class AnnouncementSerializer(serializers.ModelSerializer):
    class Meta:
        model = Announcement
        fields = (
            'id', 'text', 'link_url', 'link_text',
            'color', 'is_ping', 'is_active', 'sort_order',
            'created_at', 'updated_at'
        )


# === OTP Serializers ===

class OTPOrderSerializer(serializers.ModelSerializer):
    formatted_status = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = OTPOrder
        fields = (
            'id', 'phone_number', 'country', 'service_id', 'service_name',
            'provider', 'user_charge',
            'status', 'formatted_status', 'sms_code', 'full_sms', 'sms_messages',
            'expires_at', 'received_at', 'refunded_at', 'created_at'
        )
        read_only_fields = fields


class OTPOrderAdminSerializer(serializers.ModelSerializer):
    user_email = serializers.EmailField(source='user.email', read_only=True)
    user_username = serializers.CharField(source='user.username', read_only=True)
    formatted_status = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = OTPOrder
        fields = (
            'id', 'user_email', 'user_username', 'provider_order_id',
            'phone_number', 'country', 'service_id', 'service_name',
            'provider',
            'provider_cost', 'user_charge', 'profit',
            'status', 'formatted_status', 'sms_code', 'full_sms', 'sms_messages',
            'expires_at', 'received_at', 'refunded_at', 'created_at'
        )
        read_only_fields = fields


class OTPProviderSettingSerializer(serializers.ModelSerializer):
    class Meta:
        model = OTPProviderSetting
        fields = (
            'id', 'api_key', 'base_url', 'is_active',
            'markup_percentage', 'min_margin', 'low_balance_threshold',
            'cached_balance', 'last_balance_check', 'created_at', 'updated_at'
        )
        read_only_fields = ('id', 'cached_balance', 'last_balance_check', 'created_at', 'updated_at')

