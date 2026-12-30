import re
from ipaddress import ip_address
from urllib.parse import quote, urlencode, urlsplit

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


def _valid_base(value):
    """Allow a web app origin and optional deployment prefix, never a login or redirect URL."""
    if any(ord(c) < 33 or ord(c) == 127 or c in "\\?#@" for c in value):
        return False
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if not host or parts.port == 0 or parts.netloc.endswith(":"):
            return False
        try:
            loopback = ip_address(host).is_loopback
        except ValueError:
            if not re.fullmatch(r"[A-Za-z0-9.-]+", host) or ".." in host:
                return False
            loopback = host == "localhost"
        if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
            return False
        return all(
            re.fullmatch(r"[a-zA-Z0-9._~-]+", segment) and segment not in {".", ".."}
            for segment in parts.path.rstrip("/").split("/")[1:]
        )
    except ValueError:
        return False


class ResCompany(models.Model):
    _inherit = "res.company"

    care_rounding_id = fields.Many2one(
        "account.cash.rounding", string="CARE invoice rounding", check_company=True
    )
    care_base_url = fields.Char(
        string="CARE web address",
        copy=False,
        help="The staff-facing CARE web app for this company, for example https://care.example.org.",
    )

    @api.constrains("care_base_url")
    def _check_care_base_url(self):
        if not self.env.is_system() and not self.env.su:
            raise AccessError(_("Only an administrator can configure the CARE web address."))
        for company in self:
            if company.care_base_url and not _valid_base(company.care_base_url):
                raise ValidationError(
                    _(
                        "Enter an HTTPS web address without credentials, query parameters or a fragment. "
                        "HTTP is allowed on localhost for development."
                    )
                )

    def _care_url(self, *segments, query=None):
        """Build staff routes only from the local company setting and individual path components."""
        if not self or not self.care_base_url:
            return False
        path = []
        for segment in segments:
            if not segment or str(segment) in (".", "..") or any(c in str(segment) for c in "/\\?#%"):
                return False
            path.append(quote(str(segment), safe=""))
        url = self.care_base_url.rstrip("/") + "/" + "/".join(path)
        return url + "?" + urlencode(query) if query else url

    def _care_open(self, url):
        self.ensure_one()
        if not self.care_base_url or not url or not url.startswith(self.care_base_url.rstrip("/") + "/"):
            raise ValidationError(_("Configure the CARE web address and link this record first."))
        return {"type": "ir.actions.act_url", "url": url, "target": "new"}


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    care_rounding_id = fields.Many2one(related="company_id.care_rounding_id", readonly=False)
    care_base_url = fields.Char(related="company_id.care_base_url", readonly=False)
