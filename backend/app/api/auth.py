"""Authentication endpoints (/api/v1/auth/*)."""

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.schemas.auth import LoginRequest, RegisterRequest
from app.security.rate_limit import limit_login, limit_register
from app.services import auth as auth_service

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _set_auth_cookie(response: Response, token: str, max_age: int) -> None:
    settings = get_settings()
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=settings.auth_cookie_secure,
    )


@router.post("/register", status_code=201, dependencies=[Depends(limit_register)])
def register(
    payload: RegisterRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    result = auth_service.register_user(
        db,
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
        diet=payload.diet,
        city=payload.city,
        budget_default=payload.budget_default,
        allergens=payload.allergens,
    )
    _set_auth_cookie(response, result["access_token"], result["expires_in"])
    return {"ok": True, "data": result}


@router.post("/login", dependencies=[Depends(limit_login)])
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    result = auth_service.authenticate_user(
        db,
        email=payload.email,
        password=payload.password,
    )
    _set_auth_cookie(response, result["access_token"], result["expires_in"])
    return {"ok": True, "data": result}


@router.post("/logout")
def logout(response: Response) -> dict:
    settings = get_settings()
    response.delete_cookie(
        key=settings.auth_cookie_name,
        httponly=True,
        samesite="lax",
        secure=settings.auth_cookie_secure,
    )
    return {"ok": True, "data": {"logged_out": True}}
