"""Exceptions used in pyschlage."""

from __future__ import annotations


class Error(Exception):
    """Base error class."""


class NotAuthenticatedError(Error):
    """Raised when you make a request on an object that is not authenticated."""


class NotAuthorizedError(Error):
    """Raised when invalid credentials are used.

    :ivar status_code: The HTTP status code returned by the service, if
        applicable.
    :vartype status_code: int | None
    :ivar error_code: The service error code (for example,
        ``failureMessage.errorCode`` on ``/commands`` errors), if applicable.
    :vartype error_code: str | None
    """

    def __init__(
        self,
        *args: object,
        status_code: int | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(*args)
        self.status_code: int | None = status_code
        self.error_code: str | None = error_code


class UnknownError(Error):
    """Raised when an unknown problem occurs.

    :ivar status_code: The HTTP status code returned by the service, if
        applicable.
    :vartype status_code: int | None
    :ivar error_code: The service error code (for example,
        ``failureMessage.errorCode`` on ``/commands`` errors), if applicable.
    :vartype error_code: str | None
    """

    def __init__(
        self,
        *args: object,
        status_code: int | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(*args)
        self.status_code: int | None = status_code
        self.error_code: str | None = error_code


class InvalidCodeError(Error, ValueError):
    """Raised when the lock will not accept an access code.

    This is also a :class:`ValueError`. In earlier versions, a save with an
    access code that was not a number raised :class:`ValueError`.
    """


class BleSessionError(Error):
    """Raised when a Bluetooth LE session cannot open or cannot be verified."""


class UWeaveError(Error):
    """Raised when a lock reports a failure over Bluetooth LE."""

    def __init__(self, message: str, code: int | None = None) -> None:
        """Initializes a UWeaveError.

        :param message: A description of the failure.
        :type message: str
        :param code: The uWeave error code that the lock reported, if any.
        :type code: int or None
        """
        super().__init__(message)
        self.code = code
        """The uWeave error code that the lock reported, or None."""
