import time
from email.utils import parsedate_to_datetime

import requests
from requests import HTTPError, RequestException
from halopy.config import HaloConfig

# Halo's documented limits are 500 requests/3min or 700/5min; a handful of
# retries with backoff is enough to ride out a burst without hammering it.
MAX_RETRY_ATTEMPTS = 5
BASE_BACKOFF_SECONDS = 1.0


def _extract_request_params(endpoint, **kwargs):
    params = kwargs.copy()
    path_params = {k: params.pop(k) for k in list(params) if k.lower() in endpoint.path_params}
    query_params = {k: params.pop(k) for k in list(params) if k.lower() in endpoint.query_params}
    return path_params, query_params, params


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
        self.login()

    @classmethod
    def from_env_file(cls, env_file):
        config = HaloConfig(_env_file=env_file)
        return cls(config)

    def login(self):
        resp = self.session.post(f"{self.config.base_url}/auth/token",
            data={"client_id": self.config.client_id, "client_secret": self.config.client_secret,
                "scope": self.config.scope, "grant_type": self.config.grant_type, }, )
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


    def request(self, endpoint, **kwargs):
        """
        Send a request to the API.

        Args:
            endpoint: The Endpoint object (e.g. Asset.GET, Agent.LIST).
            **kwargs: Path params, query params, and anything else (e.g. JSON=).
        """

        path_params, query_params, additional_kwargs = _extract_request_params(endpoint, **kwargs)
        # TODO: band-aid. Some IDs come back as floats (123.0). Remove once models/generator are cleaned up.
        for name, value in path_params.items():
            if isinstance(value, float):
                if not value.is_integer():
                    raise ValueError(f"Invalid path param {name}={value}")
                path_params[name] = int(value)
        url = endpoint.url(self.config.base_url, **path_params)
        response = None
        try:
            for attempt in range(MAX_RETRY_ATTEMPTS + 1):
                response = self.session.request(method=endpoint.method, url=url, params=query_params,
                    **additional_kwargs, )
                if response.status_code != 429 or attempt == MAX_RETRY_ATTEMPTS:
                    break
                wait = _retry_after_seconds(response)
                if wait is None:
                    wait = BASE_BACKOFF_SECONDS * (2 ** attempt)
                print(f"429 from Halo; retrying in {wait:.1f}s (attempt {attempt + 1}/{MAX_RETRY_ATTEMPTS})")
                time.sleep(wait)
            response.raise_for_status()
            return response

        except HTTPError:
            assert response is not None
            print(f"HTTP {response.status_code}: {response.reason}")
            print(f"Response body: {response.text}")
            raise

        except RequestException as e:
            print(f"Request failed: {type(e).__name__}: {e}")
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
