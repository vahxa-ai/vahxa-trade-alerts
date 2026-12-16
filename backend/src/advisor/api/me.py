"""``getCurrentUser``: who the access token belongs to."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import TypeAdapter, ValidationError
from pydantic.networks import EmailStr

from advisor.api.auth import ROLE_RANK, Principal, current_principal
from advisor.contracts import rest

router = APIRouter(tags=["User"])
_email = TypeAdapter(EmailStr)


def _valid_email(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return _email.validate_python(value)
    except ValidationError:
        return None  # a malformed claim should not turn into a 500


@router.get("/v1/me", operation_id="getCurrentUser", response_model=rest.UserProfile, response_model_exclude_none=True)
async def get_current_user(principal: Principal = Depends(current_principal)) -> rest.UserProfile:
    return rest.UserProfile(
        id=principal.subject,
        email=_valid_email(principal.email),
        name=principal.name,
        roles=sorted(principal.roles, key=ROLE_RANK.__getitem__),
    )
