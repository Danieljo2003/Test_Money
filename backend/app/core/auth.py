from functools import lru_cache
from urllib.parse import urlsplit

import jwt
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientConnectionError, PyJWTError

from app.core.config import Settings


class InvalidNeonToken(ValueError):
    pass


class NeonAuthUnavailable(RuntimeError):
    pass


class NeonAuthConfigurationError(RuntimeError):
    pass


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> PyJWKClient:
    return PyJWKClient(url, cache_keys=True, timeout=5)


def verify_neon_access_token(token: str, settings: Settings) -> str:
    base_url = settings.neon_auth_base_url.strip().rstrip("/")
    if not base_url:
        raise NeonAuthConfigurationError("NEON_AUTH_BASE_URL no está configurada.")

    parsed_base_url = urlsplit(base_url)
    if parsed_base_url.scheme != "https" or not parsed_base_url.netloc:
        raise NeonAuthConfigurationError("NEON_AUTH_BASE_URL debe usar HTTPS.")

    jwks_url = settings.neon_auth_jwks_url.strip()
    if not jwks_url:
        jwks_url = f"{base_url}/.well-known/jwks.json"

    origin = f"{parsed_base_url.scheme}://{parsed_base_url.netloc}"
    try:
        signing_key = _jwks_client(jwks_url).get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["EdDSA"],
            issuer=origin,
            audience=origin,
            options={"require": ["exp", "iat", "sub"]},
        )
    except PyJWKClientConnectionError as exc:
        raise NeonAuthUnavailable("No se pudo consultar la clave de Neon Auth.") from exc
    except (PyJWTError, ValueError, KeyError) as exc:
        raise InvalidNeonToken("El token de acceso no es válido.") from exc

    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        raise InvalidNeonToken("El token no contiene un usuario válido.")
    return subject
