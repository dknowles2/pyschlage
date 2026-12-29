"""Client library for interacting with Schlage WiFi locks."""

from .api import Schlage
from .auth import Auth
from .credential import Credential, CredentialType
from .lock import DualDoorConfig, Lock, LockSchedule, RelatedDevice

__all__ = (
    "Auth",
    "Credential",
    "CredentialType",
    "DualDoorConfig",
    "Lock",
    "LockSchedule",
    "RelatedDevice",
    "Schlage",
)
