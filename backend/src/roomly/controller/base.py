"""Controller helpers: the HTTP boundary between FastAPI and the services.

Controllers stay thin: FastAPI validates path, query and body into typed values and DTOs (422),
the dependencies below resolve the services and the caller (401), and the endpoint calls one
service method and returns its DTO. Endpoints and dependencies that reach the database are
plain ``def``: FastAPI runs them in its thread pool, because the database drivers block.
"""

from typing import Annotated, Any

from fastapi import Depends, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ValidationError

from roomly.entity import User
from roomly.service import Services

MAX_PAGE = 100

_bearer = HTTPBearer(scheme_name="bearerAuth")   # 401 + WWW-Authenticate: Bearer without a token


def services(request: Request) -> Services:
    return request.app.state.services


def bearer_token(credentials: Annotated[HTTPAuthorizationCredentials, Depends(_bearer)]) -> str:
    return credentials.credentials


def current_user(request: Request, token: Annotated[str, Depends(bearer_token)]) -> User:
    """Resolve the live account behind a bearer session."""
    return services(request).account.authenticate(token)


def optional_user(
    request: Request, authorization: Annotated[str | None, Header(include_in_schema=False)] = None,
) -> User | None:
    """The caller on a guest route: None without a bearer token; a token that is not a live session
    is still a 401. The route documents ``security: [{}, {bearerAuth: []}]`` itself."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return services(request).account.authenticate(token.strip())


Svc = Annotated[Services, Depends(services)]
Token = Annotated[str, Depends(bearer_token)]
CurrentUser = Annotated[User, Depends(current_user)]
OptionalUser = Annotated[User | None, Depends(optional_user)]
# OpenAPI for routes that take OptionalUser: no credentials, or a bearer token.
GUEST_OR_BEARER = {"security": [{}, {"bearerAuth": []}]}
Limit = Annotated[int, Query(ge=1, le=MAX_PAGE)]
Offset = Annotated[int, Query(ge=0)]


def from_query[T: BaseModel](cls: type[T], values: dict[str, Any]) -> T:
    """Query parameters validated into a DTO; its errors are 422s located in the query."""
    try:
        return cls.model_validate(values)
    except ValidationError as exc:
        raise RequestValidationError(
            [{**e, "loc": ("query", *e["loc"])} for e in exc.errors(include_url=False)]) from None
