import base64
import functools
import logging

from psycopg2 import IntegrityError
from pydantic import ValidationError

from odoo import SUPERUSER_ID
from odoo.exceptions import AccessDenied, AccessError, ConcurrencyError, UserError
from odoo.http import request
from odoo.sql_db import PG_CONCURRENCY_EXCEPTIONS_TO_RETRY
from odoo.tools import api_key

_logger = logging.getLogger(__name__)


class CareError(ValueError):
    """Actionable error safe to return to CARE, without patient or credential data."""


class UserAuthentication:
    @staticmethod
    def get_authenticated_user(auth_header):
        # Use Odoo's non-interactive policy (including MFA and API key restrictions).
        # Never upgrade an anonymous web session into a service-user session.
        try:
            scheme, value = (auth_header or "").split(" ", 1)
            if scheme.lower() != "basic":
                raise ValueError()
            login, secret = base64.b64decode(value, validate=True).decode().split(":", 1)
            if not login or not secret:
                raise ValueError()
            env = request.env(user=None, context={}, su=False)
            info = env["res.users"].authenticate(
                {"type": "password", "login": login, "password": secret},
                {"interactive": False, "REMOTE_ADDR": request.httprequest.remote_addr},
            )
            if not info or not info.get("uid") or info.get("mfa") == "enforce":
                raise ValueError()
        except (ValueError, AccessDenied) as exc:
            raise ValueError("Invalid CARE credentials") from exc

        env = env(user=info["uid"], su=False)
        if (
            env.uid == SUPERUSER_ID
            or env.user.share
            or not env.user.has_group("care_connector.group_care_integration")
            or (info.get("auth_method") == "apikey" and api_key.is_readonly_api_key(secret))
        ):
            raise AccessError("CARE integration access required")
        # Ignore cookies and any company or context supplied by the caller.
        context = dict(env["res.users"].context_get(), allowed_company_ids=[env.user.company_id.id])
        return env(context=context)


def _failure(status, message):
    return request.make_json_response({"success": False, "message": message}, status=status)


def care_endpoint(schema, *, group=None):
    """Guard a JSON API endpoint. Catch failures *outside* the transaction savepoint."""

    def decorate(handler):
        @functools.wraps(handler)
        def wrapped(self, /, **kwargs):
            try:
                env = UserAuthentication.get_authenticated_user(
                    request.httprequest.headers.get("Authorization")
                )
            except ValueError:
                return _failure(401, "Invalid CARE credentials")
            except AccessError:
                return _failure(403, "CARE integration access required")

            try:
                if {"env", "data", "self"} & kwargs.keys():
                    raise CareError("Invalid request parameters")
                if group and not env.user.has_group(group):
                    raise AccessError("Missing business permission")
                if request.httprequest.method == "GET":
                    data = schema.model_validate(request.httprequest.args.to_dict())
                else:
                    data = schema.model_validate_json(request.httprequest.get_data())
                with env.cr.savepoint():
                    result = handler(self, env, data, **kwargs)
                    return request.make_json_response({"success": True, **result})
            except AccessError:
                return _failure(403, "The integration user lacks permission for this operation")
            except CareError as exc:
                return _failure(400, str(exc))
            except ValidationError:
                return _failure(400, "Invalid CARE request. Check the required fields and values.")
            except (ConcurrencyError, *PG_CONCURRENCY_EXCEPTIONS_TO_RETRY):
                # Odoo retries the transaction on a fresh snapshot.
                raise
            except IntegrityError:
                return _failure(409, "Conflicting record. Review the CARE identifier and retry.")
            except (UserError, ValueError):
                return _failure(400, "Odoo rejected the request. Check configuration and document state.")
            except Exception as exc:
                # Never interpolate exception text or payloads into logs or responses.
                _logger.error("CARE %s failed (%s)", handler.__name__, type(exc).__name__)
                return _failure(500, "Odoo could not process the CARE request")

        return wrapped

    return decorate
