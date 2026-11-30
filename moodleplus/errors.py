"""Errors raised by the service layer. The message is always ready to show to the user."""


class ServiceError(Exception):
    """Base error. `status` is the HTTP code the route answers with."""

    status = 400

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ValidationError(ServiceError):
    """Bad input from the user."""

    status = 400


class NotFound(ServiceError):
    """The requested item doesn't exist."""

    status = 404


class Forbidden(ServiceError):
    """The user isn't allowed to do this."""

    status = 403
