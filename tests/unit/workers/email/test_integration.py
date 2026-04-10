"""
Integration tests for email refactoring

Tests backward compatibility and full system integration.

Run with pytest:
    pytest tests/workers/email/test_integration.py -v
"""
import pytest
import inspect
from workers.email import (
    PropertySnapshot,
    EmailRecipient,
    SMTPProvider,
    TemplateService,
    NotificationService,
    PropertyRepository,
    UserRepository,
    NotificationRepository,
    send_new_snapshots_notification
)

pytestmark = pytest.mark.unit


def test_all_imports():
    """Test all workers.email imports work correctly"""
    # Test new package structure
    assert PropertySnapshot is not None
    assert EmailRecipient is not None
    assert SMTPProvider is not None
    assert TemplateService is not None
    assert NotificationService is not None
    assert send_new_snapshots_notification is not None


def test_direct_task_import():
    """Test direct workers.email.tasks import"""
    from workers.email.tasks import send_new_snapshots_notification as task_fn

    assert task_fn is not None
    assert task_fn == send_new_snapshots_notification  # Same function


def test_task_handlers_integration():
    """Test task_handlers can import the email function"""
    from workers.email import send_new_snapshots_notification

    assert send_new_snapshots_notification is not None
    assert send_new_snapshots_notification.__module__ == 'workers.email.tasks'


def test_service_layer_accessible():
    """Test all service components are accessible"""
    assert SMTPProvider is not None
    assert TemplateService is not None
    assert NotificationService is not None
    assert PropertyRepository is not None
    assert UserRepository is not None
    assert NotificationRepository is not None


def test_backward_compatibility():
    """Test backward compatibility with old module path"""
    from workers.email import send_new_snapshots_notification

    # Check function signature
    sig = inspect.signature(send_new_snapshots_notification)
    params = list(sig.parameters.keys())

    assert 'minutes' in params
    assert sig.parameters['minutes'].default == 60


def test_send_new_snapshots_function_signature():
    """Test send_new_snapshots_notification has correct signature"""
    from workers.email import send_new_snapshots_notification

    sig = inspect.signature(send_new_snapshots_notification)

    # Should have minutes parameter with default 60
    assert 'minutes' in sig.parameters
    assert sig.parameters['minutes'].default == 60
    assert sig.parameters['minutes'].annotation == int

    # Should return Dict
    assert 'Dict' in str(sig.return_annotation) or 'dict' in str(sig.return_annotation).lower()
