# -*- coding: utf-8 -*-
"""Аутентификация и RBAC: хеши паролей, пользователи, роли; сюда — менять вход и права доступа

Services/auth — модуль аутентификации и RBAC.

Фасадный экспорт публичного API (единственный канал публичного API).

Импортируйте ТОЛЬКО через этот модуль:
    from Services.auth import (
        AuthError, InvalidCredentials, WeakPassword,
        User, Role, AuthConfig,
        PasswordPolicy, LockoutPolicy,
        BcryptHasher,
        LockoutTracker,
        YamlUserStorage,
        PermissionsRegistry, PermissionDescriptor,
        IAuthManager, IUserStorage, IPasswordHasher,
    )

Внутренние пути sub-package (crypto/, storage/, security/) — приватные.
"""

from __future__ import annotations

# --- Исключения ---
from .exceptions import (
    AccountLocked,
    AuditImmutableError,
    AuthError,
    DevPasswordRequired,
    InvalidCredentials,
    LastAdminError,
    PermissionDenied,
    RoleNotFound,
    SessionExpired,
    StorageCorrupted,
    UserAlreadyExists,
    UserNotFound,
    WeakPassword,
)

# --- Модели ---
from .models import AuditEntry, AuthConfig, Role, SessionEntry, User

# --- Crypto: hasher + политики ---
from .crypto import BcryptHasher, LockoutPolicy, PasswordPolicy

# --- Storage ---
from .storage import YamlUserStorage

# --- Security: lockout + permissions ---
from .security import LockoutTracker, PermissionDescriptor, PermissionsRegistry

# --- Interfaces (Protocol) ---
from .interfaces import IAuditWriter, IAuthManager, IPasswordHasher, ISessionTracker, IUserStorage

# --- Manager (Группа B) ---
from .manager import AuthManager

# --- Audit & Session (PR4 Group B) ---
from .audit_writer import AuditWriter
from .journal_audit import JournalAuditWriter
from .session_tracker import SessionTracker

__all__ = [
    # Исключения
    "AuthError",
    "InvalidCredentials",
    "UserNotFound",
    "UserAlreadyExists",
    "RoleNotFound",
    "PermissionDenied",
    "WeakPassword",
    "AuditImmutableError",
    "DevPasswordRequired",
    "StorageCorrupted",
    "SessionExpired",
    "LastAdminError",
    "AccountLocked",
    # Модели
    "User",
    "Role",
    "AuthConfig",
    # Crypto
    "BcryptHasher",
    "PasswordPolicy",
    "LockoutPolicy",
    # Storage
    "YamlUserStorage",
    # Security
    "LockoutTracker",
    "PermissionsRegistry",
    "PermissionDescriptor",
    # Interfaces
    "IAuthManager",
    "IUserStorage",
    "IPasswordHasher",
    "IAuditWriter",
    "ISessionTracker",
    # Manager
    "AuthManager",
    # Модели аудита
    "AuditEntry",
    "SessionEntry",
    # Audit & Session (PR4)
    "AuditWriter",
    "JournalAuditWriter",
    "SessionTracker",
]
