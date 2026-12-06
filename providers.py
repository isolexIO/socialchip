"""Publish scheduled deliveries through the official social APIs."""

import hashlib
from collections import OrderedDict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import http.client
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


CHANNELS = frozenset({"x", "facebook", "instagram"})
MAX_RESPONSE_SIZE = 65_536


class ProviderError(Exception):
    """Classify a sanitized provider failure for the delivery worker."""

    def __init__(self, message, outcome="failed", retry_after=0):
        super().__init__(message)
        self.outcome = outcome
        self.retry_after = retry_after


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _retry_delay(value):
    try:
        if value.isascii() and value.isdecimal() and len(value) <= 8:
            return int(value)
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            return 0
        return max(0, int((when - datetime.now(timezone.utc)).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return 0


def _object(response):
    payload = response.read(MAX_RESPONSE_SIZE + 1)
    if len(payload) > MAX_RESPONSE_SIZE:
        raise ValueError("The provider response exceeded its size limit.")
    result = json.loads(payload)
    if not isinstance(result, dict):
        raise ValueError("The provider returned an unexpected response.")
    return result


def _identifier(payload, channel, publishing=True):
    post_id = payload.get("id") if isinstance(payload, dict) else None
    if isinstance(post_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,200}", post_id):
        return post_id
    if publishing:
        raise ProviderError(f"{channel} did not return a post ID. Verify the social account.", "uncertain")
    raise ProviderError(f"{channel} did not return a media container ID.", "retry")


class DemoPublisher:
    configured_channels = CHANNELS

    def __init__(self, _path=None):
        pass

    def publish(self, channel, caption, image_url, delivery_id):
        if channel not in self.configured_channels:
            raise ProviderError("This channel is unavailable.")
        sample_id = hashlib.sha256(f"{channel}:{delivery_id}".encode()).hexdigest()[:16]
        return f"demo-{channel}-{sample_id}"


class LivePublisher:
    def __init__(self, credentials, graph_version=None, opener=None):
        self.credentials = credentials
        self.configured_channels = frozenset(credentials)
        self.graph = f"https://graph.facebook.com/{graph_version}"
        self.opener = opener or build_opener(ProxyHandler({}), _NoRedirect())
        self.instagram_containers = OrderedDict()

    @classmethod
    def from_environment(cls):
        def read(name):
            value = os.environ.get(name, "").strip()
            if value and not all(33 <= ord(char) <= 126 for char in value):
                raise SystemExit(f"{name} must not contain whitespace or control characters.")
            return value

        credentials = {}
        x_token = read("X_ACCESS_TOKEN")
        if x_token:
            credentials["x"] = (None, x_token)
        for channel, id_var, token_var in (
            ("facebook", "FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_TOKEN"),
            ("instagram", "INSTAGRAM_ACCOUNT_ID", "INSTAGRAM_ACCESS_TOKEN"),
        ):
            account_id, token = read(id_var), read(token_var)
            if bool(account_id) != bool(token):
                raise SystemExit(f"Both {id_var} and {token_var} are required for {channel}.")
            if account_id:
                if not re.fullmatch(r"[0-9]{1,32}", account_id):
                    raise SystemExit(f"{id_var} must be a numeric Graph API identifier.")
                credentials[channel] = (account_id, token)
        version = read("META_GRAPH_VERSION")
        if {"instagram", "facebook"} & credentials.keys() and not re.fullmatch(r"v[0-9]+\.[0-9]+", version):
            raise SystemExit("Set META_GRAPH_VERSION to a supported version, such as the version configured in your Meta app.")
        return cls(credentials, version)

    @staticmethod
    def _http_failure(error, channel, publishing, waiting_for_media):
        status = error.code
        headers = error.headers or {}
        graph_error = {}
        try:
            result = _object(error)
            if isinstance(result.get("error"), dict):
                graph_error = result["error"]
        except (ValueError, OSError, http.client.HTTPException):
            pass
        graph_code = graph_error.get("code")
        if status == 429 or (400 <= status < 500 and graph_code in (4, 17, 32, 613)):
            raise ProviderError(f"{channel} limited publishing. Retry after the provider's limit resets.",
                                "retry", _retry_delay(headers.get("Retry-After", "")))
        if waiting_for_media and 400 <= status < 500 and graph_code == 9007:
            raise ProviderError("Instagram is still processing the photo.", "retry", 60)
        if status in (401, 403) or graph_code == 190:
            raise ProviderError(f"{channel} rejected the credentials or permissions. Check the account configuration.")
        if status == 408 or status >= 500 or status < 400:
            outcome = "uncertain" if publishing else "retry"
            message = (f"{channel} did not confirm delivery. Check the social account before retrying."
                       if publishing else f"{channel} could not prepare the media.")
            raise ProviderError(message, outcome)
        raise ProviderError(f"{channel} rejected the request (HTTP {status}). Check the content and account configuration.")

    def _post(self, url, token, channel, body, *, form=False, publishing=True, waiting_for_media=False):
        data = urlencode(body).encode() if form else json.dumps(body).encode()
        content_type = "application/x-www-form-urlencoded" if form else "application/json"
        request = Request(url, data=data, method="POST", headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": content_type,
            "Accept": "application/json",
        })
        try:
            with self.opener.open(request, timeout=15) as response:
                payload = _object(response)
        except HTTPError as error:
            with error:
                self._http_failure(error, channel, publishing, waiting_for_media)
        except (URLError, OSError, ValueError, http.client.HTTPException):
            if publishing:
                raise ProviderError(f"{channel} did not confirm delivery. Check the social account before retrying.",
                                    "uncertain") from None
            raise ProviderError(f"{channel} could not prepare the media.", "retry") from None
        return payload

    def publish(self, channel, caption, image_url, delivery_id):
        if channel not in self.credentials:
            raise ProviderError("Configure this channel on the server before publishing.")
        account_id, token = self.credentials[channel]
        if channel == "x":
            response = self._post("https://api.x.com/2/tweets", token, "X", {"text": caption})
            return _identifier(response.get("data"), "X")
        if channel == "facebook":
            if image_url:
                response = self._post(f"{self.graph}/{account_id}/photos", token, "Facebook", {
                    "url": image_url, "caption": caption, "published": "true",
                }, form=True)
                return _identifier({"id": response.get("post_id") or response.get("id")}, "Facebook")
            response = self._post(f"{self.graph}/{account_id}/feed", token, "Facebook", {"message": caption}, form=True)
            return _identifier(response, "Facebook")

        if not image_url:
            raise ProviderError("Instagram requires a public JPEG image URL.")
        container_id = self.instagram_containers.pop(delivery_id, None)
        if not container_id:
            response = self._post(f"{self.graph}/{account_id}/media", token, "Instagram", {
                "image_url": image_url, "caption": caption,
            }, form=True, publishing=False)
            container_id = _identifier(response, "Instagram", publishing=False)
        try:
            response = self._post(f"{self.graph}/{account_id}/media_publish", token, "Instagram", {
                "creation_id": container_id,
            }, form=True, waiting_for_media=True)
        except ProviderError as error:
            if error.outcome == "retry":
                self.instagram_containers[delivery_id] = container_id
                if len(self.instagram_containers) > 256:
                    self.instagram_containers.popitem(last=False)
            raise
        return _identifier(response, "Instagram")
