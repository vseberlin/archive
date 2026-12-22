"""Shared staff boundary for private research handlers."""
from django.core.exceptions import PermissionDenied


def operator(request):
    if not request.user.is_staff:
        raise PermissionDenied
