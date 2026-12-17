"""
Celery application for Caryvn.
"""
import os
from celery import Celery

# Set the default Django settings module
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

app = Celery('config')

# Load config from Django settings, using the CELERY_ namespace
app.config_from_object('django.conf:settings', namespace='CELERY')

# Auto-discover tasks in all installed apps
app.autodiscover_tasks()

# Beat schedule — periodic tasks
app.conf.beat_schedule = {
    # Safety net: re-submit any PENDING orders not yet sent to provider (every 2 min)
    'retry-stuck-pending-orders-every-2-min': {
        'task': 'core.tasks.retry_stuck_orders_task',
        'schedule': 2 * 60,  # Every 2 minutes
    },
    # Sync active order statuses from provider — every 5 minutes
    'sync-active-orders-every-5-min': {
        'task': 'core.tasks.sync_orders_task',
        'schedule': 5 * 60,  # Every 5 minutes
    },
    # Watchdog: cancel and refund dead orders stuck in pending >15m — every 5 minutes
    'cancel-dead-pending-orders-every-5-min': {
        'task': 'core.tasks.cancel_dead_pending_orders_task',
        'schedule': 5 * 60,  # Every 5 minutes
    },
    # Sync the service catalogue from providers — every 6 hours
    'sync-services-every-6-hours': {
        'task': 'core.tasks.sync_services_task',
        'schedule': 6 * 60 * 60,  # Every 6 hours
    },
    # Check active SMM provider balances against alert threshold — every 15 minutes
    'check-provider-balances-every-15-min': {
        'task': 'core.tasks.check_provider_balances_task',
        'schedule': 15 * 60,  # Every 15 minutes
    },
    # Watchdog: safe timeout cancellation for stuck upstream orders — every 30 minutes
    'stuck-upstream-orders-every-30-min': {
        'task': 'core.tasks.stuck_upstream_order_watchdog_task',
        'schedule': 30 * 60,  # Every 30 minutes
    },
    # Auto-expire stale OTP orders and refund the wallet — every 60 seconds
    'cleanup-expired-otp-orders-every-60-sec': {
        'task': 'core.tasks.cleanup_expired_otp_orders_task',
        'schedule': 60,  # Every 60 seconds
    },
    # Check ZapOTP upstream balance against alert threshold — every 15 minutes
    'check-zapotp-balance-every-15-min': {
        'task': 'core.tasks.check_zapotp_balance_task',
        'schedule': 15 * 60,  # Every 15 minutes
    },
}
app.conf.timezone = 'UTC'
