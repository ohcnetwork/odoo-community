import base64
import logging

import requests
from rest_framework.exceptions import ValidationError

from care_odoo_community.settings import plugin_settings

logger = logging.getLogger(__name__)


class OdooError(ValidationError):
    def __init__(self, message: str, *, http_status: int | None = None):
        self.http_status = http_status
        super().__init__({"detail": message})

    def __str__(self):
        return str(self.detail["detail"])


class OdooConnectionError(OdooError):
    """A transient failure. Only retry operations with a stable identity."""


class OdooConnector:
    @classmethod
    def _request(cls, endpoint, data, method):
        config = plugin_settings
        credentials = f"{config.CARE_ODOO_USERNAME}:{config.CARE_ODOO_PASSWORD}".encode()
        url = f"{config.CARE_ODOO_PROTOCOL}://{config.CARE_ODOO_HOST}"
        if config.CARE_ODOO_PORT:
            url += f":{config.CARE_ODOO_PORT}"
        headers = {
            "Authorization": "Basic " + base64.b64encode(credentials).decode(),
            "Content-Type": "application/json",
            "X-Odoo-Database": config.CARE_ODOO_DATABASE,
        }
        try:
            response = requests.request(
                method,
                f"{url}/{endpoint}",
                headers=headers,
                json=None if method == "GET" else data,
                # Dispatch waits under the same inventory locks as CARE dispensing.
                timeout=(3, 10) if endpoint == "api/care/inventory/reserve" else (5, 30),
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            logger.error("Odoo transport failed (%s)", type(exc).__name__)
            raise OdooConnectionError("Unable to reach Odoo") from None

        # Neither query strings nor bodies are safe to log, even on errors.
        code = response.status_code
        if code in (408, 429) or code >= 500:
            logger.error("Odoo unavailable (HTTP %d)", code)
            raise OdooConnectionError("Odoo temporarily unavailable", http_status=code)
        if not 200 <= code < 300:
            logger.error("Odoo rejected request (HTTP %d)", code)
            try:
                error = response.json()
            except ValueError:
                error = {}
            message = error.get("message") if isinstance(error, dict) else None
            raise OdooError(message or "Odoo rejected the request", http_status=code)
        logger.info("Odoo %s completed (HTTP %d)", method, code)
        return response

    @classmethod
    def call_api(cls, endpoint: str, data: dict, method: str = "POST") -> dict:
        response = cls._request(endpoint, data, method.upper())
        try:
            result = response.json()
        except ValueError:
            raise OdooError("Invalid response from Odoo", http_status=response.status_code) from None
        if not isinstance(result, dict) or result.get("success") is False:
            raise OdooError("Odoo did not accept the request", http_status=response.status_code)
        return result

    @classmethod
    def download(cls, endpoint: str) -> bytes:
        content = cls._request(endpoint, {}, "GET").content
        if not content.startswith(b"%PDF"):
            raise OdooError("Invalid PDF from Odoo")
        return content
