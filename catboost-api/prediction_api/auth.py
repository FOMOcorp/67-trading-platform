import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from pydantic import ValidationError

from .config import Settings
from .runtime import RuntimeDep
from .schemas import TokenClaims

ISSUER = "catboost-api"
AUDIENCE = "catboost-api"
ALGORITHM = "HS256"
TOKEN_LIFETIME = timedelta(minutes=30)
oauth2 = OAuth2PasswordBearer(tokenUrl="auth/token", auto_error=False)


def unauthorized() -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, "Invalid credentials or bearer token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def issue_token(settings: Settings, username: str, password: str) -> str:
    subject: Literal["admin", "viewer"]
    if username == "admin":
        subject, expected = "admin", settings.admin_password
    elif username == "viewer" and settings.viewer_password is not None:
        subject, expected = "viewer", settings.viewer_password
    else:
        raise unauthorized()
    if not secrets.compare_digest(password.encode(), expected.encode()):
        raise unauthorized()
    now = datetime.now(timezone.utc)
    return jwt.encode({
        "sub": subject, "role": subject, "iss": ISSUER, "aud": AUDIENCE,
        "iat": now, "exp": now + TOKEN_LIFETIME,
    }, settings.jwt_secret, algorithm=ALGORITHM)


def current_user(runtime: RuntimeDep, token: Annotated[str | None, Depends(oauth2)]) -> TokenClaims:
    if token is None:
        raise unauthorized()
    try:
        payload = jwt.decode(
            token, runtime.settings.jwt_secret, algorithms=[ALGORITHM],
            issuer=ISSUER, audience=AUDIENCE,
            options={"require": ["iss", "aud", "sub", "role", "iat", "exp"]},
        )
        claims = TokenClaims.model_validate(payload)
        if claims.sub != claims.role:
            raise unauthorized()
    except (jwt.InvalidTokenError, ValidationError) as error:
        raise unauthorized() from error
    return claims


def require_admin(user: Annotated[TokenClaims, Depends(current_user)]) -> TokenClaims:
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrator role required")
    return user
