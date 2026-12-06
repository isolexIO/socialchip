from pathlib import Path
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone

from providers import ProviderError
from scheduler import RequestError, Scheduler, timestamp


class Publisher:
    configured_channels = {"x", "facebook", "instagram"}

    def __init__(self):
        self.calls = []
        self.failure = {}

    def publish(self, channel, caption, image_url, delivery_id):
        self.calls.append((channel, caption, image_url, delivery_id))
        if channel in self.failure:
            raise self.failure[channel]
        return f"test-{channel}"


class SchedulerTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "scheduler.sqlite3"
        self.publisher = Publisher()
        self.scheduler = Scheduler(self.db, "demo", self.publisher)

    def future_post(self, channels=None, **extra):
        return {
            "caption": "Weekend special",
            "image_url": "https://example.com/special.jpg",
            "channels": channels or ["facebook", "instagram", "x"],
            "scheduled_at": timestamp(datetime.now(timezone.utc) + timedelta(hours=1)),
            **extra,
        }

    def make_due(self):
        with self.scheduler.transaction() as connection:
            connection.execute("UPDATE deliveries SET next_at='2000-01-01T00:00:00Z'")

    def deliveries(self):
        return {delivery["channel"]: delivery for delivery in self.scheduler.state()["posts"][0]["deliveries"]}

    def test_draft_persists_and_can_be_scheduled(self):
        post_id = self.scheduler.save({"caption": "Draft", "channels": []})
        reopened = Scheduler(self.db, "demo", self.publisher)
        self.assertEqual(reopened.state()["posts"][0]["status"], "draft")
        reopened.save(self.future_post(), post_id)
        self.assertEqual(reopened.state()["posts"][0]["status"], "scheduled")
        self.assertFalse(reopened.publish_next())
        self.make_due()
        while reopened.publish_next():
            pass
        self.assertEqual([call[0] for call in self.publisher.calls], ["facebook", "instagram", "x"])
        self.assertEqual({d["status"] for d in self.deliveries().values()}, {"sent"})

    def test_idempotent_creation_preserves_original_post(self):
        content = self.future_post(request_key="same-attempt")
        post_id = self.scheduler.save(content)
        self.assertEqual(post_id, self.scheduler.save(content))
        self.assertEqual(len(self.scheduler.state()["posts"]), 1)
        with self.assertRaises(RequestError):
            self.scheduler.save(dict(content, caption="Changed"))

    def test_invalid_instagram_and_unconfigured_channels(self):
        with self.assertRaisesRegex(RequestError, "Instagram"):
            self.scheduler.save(self.future_post(["instagram"], image_url=""))
        self.scheduler.channels = ["facebook"]
        with self.assertRaisesRegex(RequestError, "configured"):
            self.scheduler.save(self.future_post(["x"]))

    def test_concurrent_claim_and_restart_do_not_republish(self):
        post_id = self.scheduler.save(self.future_post(["x"]))
        self.make_due()
        claims = []
        workers = [threading.Thread(target=lambda: claims.append(self.scheduler.claim())) for _ in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertEqual(sum(claim is not None for claim in claims), 1)
        self.scheduler.recover_interrupted()
        self.assertEqual(self.deliveries()["x"]["status"], "uncertain")
        self.assertFalse(self.scheduler.publish_next())
        with self.assertRaises(RequestError):
            self.scheduler.manage_delivery(post_id, "x", "retry", {})
        self.scheduler.manage_delivery(post_id, "x", "resolve", {"external_id": "verified-post"})
        self.assertEqual(self.deliveries()["x"]["external_id"], "verified-post")

    def test_confirmed_rate_limit_is_retried_and_uncertain_error_is_not(self):
        self.scheduler.save(self.future_post(["x", "facebook"]))
        self.publisher.failure["x"] = ProviderError("Rate limited", outcome="retry")
        self.publisher.failure["facebook"] = ProviderError("Timed out", outcome="uncertain")
        self.make_due()
        while self.scheduler.publish_next():
            pass
        self.assertEqual(self.deliveries()["x"]["status"], "pending")
        self.assertEqual(self.deliveries()["facebook"]["status"], "uncertain")
        self.publisher.failure.clear()
        self.make_due()
        self.assertTrue(self.scheduler.publish_next())
        self.assertFalse(self.scheduler.publish_next())
        self.assertEqual(self.deliveries()["x"]["status"], "sent")
        self.assertEqual(self.deliveries()["x"]["attempts"], 2)

    def test_cancel_prevents_remaining_deliveries(self):
        post_id = self.scheduler.save(self.future_post(["x", "facebook"]))
        self.make_due()
        self.assertTrue(self.scheduler.publish_next())
        self.scheduler.cancel(post_id)
        self.scheduler.cancel(post_id)
        self.assertFalse(self.scheduler.publish_next())
        self.assertEqual(self.deliveries()["facebook"]["status"], "sent")
        self.assertEqual(self.deliveries()["x"]["status"], "canceled")

    def test_demo_database_cannot_be_opened_in_live_mode(self):
        with self.assertRaisesRegex(SystemExit, "separate SCHEDULER_DB"):
            Scheduler(self.db, "live", self.publisher)


if __name__ == "__main__":
    unittest.main()
