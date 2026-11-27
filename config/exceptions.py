"""Small helpers shared by every app's views."""

from rest_framework import status
from rest_framework.exceptions import APIException


class Conflict(APIException):
    """409: the request clashes with the current state (booked, out of stock...)."""

    status_code = status.HTTP_409_CONFLICT
    default_detail = "Conflict with the current state of the resource."
    default_code = "conflict"


class BadRequest(APIException):
    """400 with a single {"detail": "..."} message (not a field error)."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "Bad request."
    default_code = "bad_request"


def constraint_name(exc):
    """Name of the constraint Postgres reports for an IntegrityError, or ""."""
    diag = getattr(exc.__cause__, "diag", None)
    return getattr(diag, "constraint_name", None) or ""


class InvalidMove(APIException):
    """400 that says where something is in its workflow and where it may go."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "invalid_move"

    def __init__(self, thing, current, wanted, allowed):
        if not allowed:
            message = f"This {thing} is {current}, which is final. It can't be moved."
        else:
            message = (
                f"Can't move this {thing} from {current} to {wanted}. "
                f"Allowed: {', '.join(allowed)}."
            )
        super().__init__(
            {"detail": message, "current_status": current, "allowed_moves": list(allowed)}
        )
