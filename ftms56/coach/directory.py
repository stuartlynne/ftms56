"""HTTPS coach identity registration; no Cloudflare administrative token needed."""
import ipaddress
import json
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request


class DirectoryError(RuntimeError):
    pass


def validate_url(value):
    parts = urllib.parse.urlsplit(value)
    local = False
    try:
        local = ipaddress.ip_address(parts.hostname or "").is_loopback
    except ValueError:
        local = parts.hostname == "localhost"
    if (parts.scheme != "https" and not (parts.scheme == "http" and local)) or not parts.hostname:
        raise ValueError("Directory must use HTTPS (HTTP allowed only on loopback for development)")
    if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
        raise ValueError("Directory must be an origin URL, without credentials, path or query")
    return value.rstrip("/")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Directory:
    def __init__(self, url, token_file):
        self.url = validate_url(url)
        self.token_file = Path(token_file).expanduser() if token_file else None

    @property
    def configured(self):
        return bool(self.token_file and self.token_file.is_file())

    def register(self, store):
        snapshot = store.snapshot()
        if snapshot["coach"] and snapshot["coach"]["directory"] != self.url:
            raise DirectoryError("This coach identity belongs to another directory")
        if snapshot["coach"] and snapshot["coach"]["registered"]:
            return
        if not self.configured:
            raise DirectoryError("A coach registration token file is required; see the coach setup guide")
        token = self.token_file.read_text().strip()
        if not 32 <= len(token) <= 256 or any(c.isspace() for c in token):
            raise DirectoryError("Invalid coach registration token file")
        opener = urllib.request.build_opener(NoRedirect())
        for _ in range(8):
            payload = store.registration_payload(self.url)
            req = urllib.request.Request(self.url + "/v1/coaches/register", data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json", "Authorization": "Bearer " + token,
                                                  "User-Agent": "ftms56-coach/0.1"}, method="POST")
            try:
                with opener.open(req, timeout=12) as response:
                    data = json.loads(response.read(8192))
                if data.get("coach_code") != payload["coach_code"] or data.get("public_key") != payload["public_key"]:
                    raise DirectoryError("Directory returned an unexpected coach identity")
                store.registered()
                return
            except urllib.error.HTTPError as exc:
                exc.close()
                if exc.code == 409:
                    store.registration_collision()
                    continue
                if exc.code == 401:
                    raise DirectoryError("Directory rejected the registration token") from None
                raise DirectoryError(f"Directory returned HTTP {exc.code}; registration can be retried") from None
            except (OSError, ValueError, urllib.error.URLError):
                raise DirectoryError("Directory unavailable or invalid response; registration can be retried") from None
        raise DirectoryError("Could not reserve a unique coach code; retry registration")
