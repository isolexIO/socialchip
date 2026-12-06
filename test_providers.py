import io
import json
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs

from providers import DemoPublisher, LivePublisher, ProviderError, _NoRedirect


class FakeOpener:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return io.BytesIO(json.dumps(response).encode())


def http_error(status, headers=None, body=None):
    return HTTPError("https://example.test", status, "Private details",
                     headers or {}, io.BytesIO(json.dumps(body or {}).encode()))


class ProviderTest(TestCase):
    def setUp(self):
        self.credentials = {
            "x": (None, "x-test-token"),
            "facebook": ("123", "page-test-token"),
            "instagram": ("456", "instagram-test-token"),
        }

    def live(self, *responses):
        opener = FakeOpener(*responses)
        return LivePublisher(self.credentials, "v99.0", opener), opener.requests

    def test_demo_returns_stable_fake_ids(self):
        demo = DemoPublisher()
        value = demo.publish("x", "Today", "", "post1:x")
        self.assertTrue(value.startswith("demo-x-"))
        self.assertEqual(value, DemoPublisher().publish("x", "Today", "", "post1:x"))
        self.assertNotEqual(value, demo.publish("x", "Today", "", "post2:x"))

    def test_x_sends_text_only_using_user_token(self):
        live, requests = self.live({"data": {"id": "456"}})
        self.assertEqual(live.publish("x", "New menu", "https://example.test/promo.jpg", "1"), "456")
        request, = requests
        self.assertEqual(request.full_url, "https://api.x.com/2/tweets")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer x-test-token")
        self.assertEqual(json.loads(request.data), {"text": "New menu"})

    def test_facebook_text_and_photo_routes(self):
        live, requests = self.live({"id": "123_456"}, {"id": "789", "post_id": "123_789"})
        self.assertEqual(live.publish("facebook", "Today's special", "", "1"), "123_456")
        self.assertEqual(live.publish("facebook", "New hours", "https://example.test/photo.jpg", "2"), "123_789")
        self.assertEqual([r.full_url.split("/")[-1] for r in requests], ["feed", "photos"])
        self.assertEqual(parse_qs(requests[0].data.decode()), {"message": ["Today's special"]})
        self.assertEqual(parse_qs(requests[1].data.decode()), {
            "url": ["https://example.test/photo.jpg"], "caption": ["New hours"], "published": ["true"],
        })
        self.assertTrue(all(r.get_header("Authorization") == "Bearer page-test-token" for r in requests))

    def test_instagram_can_reuse_container_after_definite_processing_rejection(self):
        live, requests = self.live({"id": "container1"}, http_error(400, body={"error": {"code": 9007}}),
                                   {"id": "published1"})
        with self.assertRaises(ProviderError) as failed:
            live.publish("instagram", "Today", "https://example.test/photo.jpg", "1")
        self.assertEqual(failed.exception.outcome, "retry")
        self.assertEqual(live.publish("instagram", "Today", "https://example.test/photo.jpg", "1"), "published1")
        self.assertEqual([r.full_url.split("/")[-1] for r in requests], ["media", "media_publish", "media_publish"])
        self.assertEqual(parse_qs(requests[-1].data.decode()), {"creation_id": ["container1"]})

    def test_timeout_on_publish_and_prepare_have_different_outcomes(self):
        scenarios = [
            ("facebook", "", [URLError("test access token")], "uncertain"),
            ("instagram", "https://example.test/photo.jpg", [URLError("test access token")], "retry"),
            ("instagram", "https://example.test/photo.jpg", [{"id": "container1"}, TimeoutError()], "uncertain"),
        ]
        for channel, image_url, responses, expected in scenarios:
            with self.subTest(channel=channel, expected=expected):
                live, _ = self.live(*responses)
                with self.assertRaises(ProviderError) as failure:
                    live.publish(channel, "Today", image_url, "1")
                self.assertEqual(failure.exception.outcome, expected)
                self.assertNotIn("access token", str(failure.exception))

    def test_response_classes_and_retry_header(self):
        for status, expected in [(400, "failed"), (401, "failed"), (429, "retry"), (502, "uncertain")]:
            with self.subTest(status=status):
                live, _ = self.live(http_error(status, {"Retry-After": "120"}))
                with self.assertRaises(ProviderError) as failure:
                    live.publish("x", "Today", "", "1")
                self.assertEqual(failure.exception.outcome, expected)
                self.assertEqual(failure.exception.retry_after, 120 if status == 429 else 0)

    def test_success_without_post_id_is_uncertain(self):
        live, _ = self.live({"data": {}})
        with self.assertRaises(ProviderError) as failed:
            live.publish("x", "Today", "", "1")
        self.assertEqual(failed.exception.outcome, "uncertain")

    def test_config_exposes_only_configured_channels(self):
        with patch.dict("os.environ", {"X_ACCESS_TOKEN": "test-token"}, clear=True):
            self.assertEqual(LivePublisher.from_environment().configured_channels, {"x"})
        with patch.dict("os.environ", {"FACEBOOK_PAGE_ID": "123"}, clear=True):
            with self.assertRaises(SystemExit):
                LivePublisher.from_environment()

    def test_authorized_redirect_is_not_followed(self):
        self.assertIsNone(_NoRedirect().redirect_request(None, None, 307, "", {}, "https://example.test"))
