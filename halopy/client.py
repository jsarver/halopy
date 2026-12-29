import logging
import threading
import time
from email.utils import parsedate_to_datetime

import requests
from requests import HTTPError, RequestException
from halopy.config import HaloConfig

# Halo's documented limits are 500 requests/3min or 700/5min; a handful of
# retries with backoff is enough to ride out a burst without hammering it.
MAX_RETRY_ATTEMPTS = 5
BASE_BACKOFF_SECONDS = 1.0

# (connect, read) seconds. Pass timeout= on a call to override.
DEFAULT_TIMEOUT = (10, 120)

# Keyword arguments meant for requests itself; everything else belongs to Halo.
REQUESTS_OPTIONS = {"json", "data", "files", "headers", "timeout", "stream", "cookies", "auth",
                    "allow_redirects", "proxies", "hooks", "verify", "cert"}

logger = logging.getLogger(__name__)


def _extract_request_params(endpoint, **kwargs):
    """Split kwargs into (path params, query params, requests options).

    Declared names match in any case and are sent as the spec spells them.
    """
    path_names = {name.lower(): name for name in endpoint.path_params}
    query_names = {name.lower(): name for name in endpoint.query_params}
    path_params, query_params, options = {}, {}, {}
    for key, value in kwargs.items():
        if key.lower() in path_names:
            path_params[path_names[key.lower()]] = value
        elif key.lower() in query_names:
            query_params[query_names[key.lower()]] = value
        elif key in REQUESTS_OPTIONS:
            options[key] = value
        else:
            # The spec has gaps, so send it anyway. But Halo may ignore a misspelled
            # filter and return everything, so don't do it silently.
            logger.warning("%r is not a documented parameter of %s %s; sending it anyway. If it is valid, "
                           "add it to EXTRA_QUERY_PARAMS in halopy/api/overrides.py",
                           key, endpoint.method, endpoint.path)
            query_params[key] = value
    return path_params, query_params, options


def _can_resend(options):
    """False if the body may be a file or stream, which the first attempt used up."""
    return not options.get("files") and isinstance(options.get("data"), (type(None), dict, list, str, bytes))


def _retry_after_seconds(response):
    """Parse Retry-After as either delay-seconds or an HTTP-date. None if absent/unparseable."""
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        pass
    try:
        from datetime import datetime, timezone
        dt = parsedate_to_datetime(value)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


class HaloClient:
    def __init__(self, config: HaloConfig):
        self.config = config
        self.session = requests.Session()
        self.refresh_token = None
        self._login_lock = threading.Lock()
        self.login()

    @classmethod
    def from_env_file(cls, env_file):
        config = HaloConfig(_env_file=env_file)
        return cls(config)

    def login(self):
        resp = self.session.post(f"{self.config.base_url}/auth/token",
            data={"client_id": self.config.client_id, "client_secret": self.config.client_secret,
                "scope": self.config.scope, "grant_type": self.config.grant_type, },
            headers={"Authorization": None},  # don't send an expired token when logging in again
            timeout=DEFAULT_TIMEOUT, )
        resp.raise_for_status()
        token = resp.json()["access_token"]
        self.refresh_token = resp.json().get("refresh_token", None)
        self.session.headers["Authorization"] = f"Bearer {token}"

    def refresh(self):
        resp = self.session.post(f"{self.config.base_url}/auth/token",
                                 data={"client_id": self.config.client_id, 'refresh_token': self.refresh_token,
                                       "scope": self.config.scope, "grant_type": "refresh_token", }, )
        token = resp.json()["access_token"]
        self.refresh_token = resp.json().get("refresh_token", None)
        self.session.headers["Authorization"] = f"Bearer {token}"


    def _renew_login(self, rejected_auth):
        """Log in again, unless another thread already replaced the rejected token."""
        with self._login_lock:
            if self.session.headers.get("Authorization") == rejected_auth:
                logger.info("Halo rejected the access token; logging in again")
                self.login()

    def request(self, endpoint, **kwargs):
        """
        Send a request to the API.

        Args:
            endpoint: The Endpoint object (e.g. Asset.GET, Agent.LIST).
            **kwargs: Path params, query params, and requests options (e.g. json=, timeout=).

        Retries on 429, and once after logging in again on 401. Timeouts are never
        retried, because a write may already have gone through.
        """

        path_params, query_params, additional_kwargs = _extract_request_params(endpoint, **kwargs)
        # TODO: band-aid. Some IDs come back as floats (123.0). Remove once models/generator are cleaned up.
        for name, value in path_params.items():
            if isinstance(value, float):
                if not value.is_integer():
                    raise ValueError(f"Invalid path param {name}={value}")
                path_params[name] = int(value)
        url = endpoint.url(self.config.base_url, **path_params)
        additional_kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
        can_resend = _can_resend(additional_kwargs)
        rate_limit_retries = 0
        logged_in_again = False
        try:
            while True:
                auth = self.session.headers.get("Authorization")
                response = self.session.request(method=endpoint.method, url=url, params=query_params,
                    **additional_kwargs, )
                if response.status_code == 401 and can_resend and not logged_in_again:
                    logged_in_again = True
                    self._renew_login(auth)
                elif response.status_code == 429 and can_resend and rate_limit_retries < MAX_RETRY_ATTEMPTS:
                    wait = _retry_after_seconds(response)
                    if wait is None:
                        wait = BASE_BACKOFF_SECONDS * (2 ** rate_limit_retries)
                    rate_limit_retries += 1
                    logger.warning("429 from Halo; retrying in %.1fs (attempt %d/%d)",
                                   wait, rate_limit_retries, MAX_RETRY_ATTEMPTS)
                    time.sleep(wait)
                else:
                    break
            response.raise_for_status()
            return response

        except HTTPError as e:
            logger.error("HTTP %s: %s (%s %s)", e.response.status_code, e.response.reason,
                         endpoint.method, endpoint.path)
            # Can contain customer data, so only on request
            logger.debug("Response body: %s", e.response.text)
            raise

        except RequestException as e:
            logger.error("Request failed: %s (%s %s)", type(e).__name__, endpoint.method, endpoint.path)
            raise

    def get(self, path_endpoint, **kwargs):
        return self.request(path_endpoint.GET, **kwargs)

    def post(self, path_endpoint, **kwargs):
        return self.request(path_endpoint.POST, **kwargs)

    def list(self, path_endpoint, **kwargs):
        return self.request(path_endpoint.LIST, **kwargs)

    def create(self, path_endpoint, **kwargs):
        return self.request(path_endpoint.CREATE, **kwargs)

    def delete(self, path_endpoint, **kwargs):
        return self.request(path_endpoint.DELETE, **kwargs)
