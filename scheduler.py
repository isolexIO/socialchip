"""Store posts and publish each due channel once unless a retry is known to be safe."""

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from urllib.parse import urlsplit

from providers import ProviderError


CHANNELS = ("x", "facebook", "instagram")
KEY = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")


class RequestError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def timestamp(value=None):
    return (value or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="microseconds")


def parse_post(body, available_channels):
    caption = body.get("caption", "")
    if not isinstance(caption, str) or len(caption) > 5000 or "\x00" in caption:
        raise RequestError("Enter a caption of up to 5,000 characters.")
    caption = caption.strip()

    image = body.get("image_url") or ""
    if not isinstance(image, str) or len(image) > 2048 or any(c.isspace() for c in image):
        raise RequestError("Enter a public HTTPS image URL.")
    if image:
        try:
            url = urlsplit(image)
            valid_url = url.scheme == "https" and url.hostname and not url.username and not url.password
        except ValueError:
            valid_url = False
        if not valid_url:
            raise RequestError("Enter a public HTTPS image URL.")

    channels = body.get("channels")
    if not isinstance(channels, list) or not all(isinstance(c, str) and c in CHANNELS for c in channels):
        raise RequestError("Select valid channels.")
    if len(channels) != len(set(channels)):
        raise RequestError("Select each channel once.")

    schedule = body.get("scheduled_at")
    if schedule is None:
        return caption, image, json.dumps(channels), None
    if not isinstance(schedule, str) or len(schedule) > 40:
        raise RequestError("Enter a valid scheduled time with a time zone.")
    try:
        when = datetime.fromisoformat(schedule)
        if when.tzinfo is None:
            raise ValueError
        schedule = timestamp(when)
    except (ValueError, OverflowError):
        raise RequestError("Enter a valid scheduled time with a time zone.") from None
    if schedule <= timestamp():
        raise RequestError("Choose a scheduled time in the future.")
    if not channels or not set(channels).issubset(available_channels):
        raise RequestError("Select at least one configured channel.")
    if "x" in channels and (not caption or len(caption) > 280):
        raise RequestError("X needs a caption of up to 280 characters. X applies its own limit to links and Unicode.")
    if "facebook" in channels and not (caption or image):
        raise RequestError("Facebook needs a caption or image.")
    if "instagram" in channels and (not image or len(caption) > 2200):
        raise RequestError("Instagram needs a public HTTPS JPEG and supports captions up to 2,200 characters.")

    return caption, image, json.dumps(channels), schedule


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS posts (
  id TEXT PRIMARY KEY, created_at TEXT NOT NULL, caption TEXT NOT NULL,
  image_url TEXT NOT NULL, channels TEXT NOT NULL, scheduled_at TEXT,
  canceled INTEGER NOT NULL DEFAULT 0, request_key TEXT UNIQUE,
  original_request TEXT
);
CREATE TABLE IF NOT EXISTS deliveries (
  post_id TEXT NOT NULL REFERENCES posts (id) ON DELETE CASCADE,
  channel TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
  next_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  external_id TEXT, error TEXT,
  PRIMARY KEY (post_id, channel)
);
CREATE INDEX IF NOT EXISTS due_deliveries ON deliveries(status, next_at);
"""


class Scheduler:
    def __init__(self, path, mode, publisher):
        self.path = path
        self.mode = mode
        self.publisher = publisher
        self.channels = [c for c in CHANNELS if c in publisher.configured_channels]
        with self.transaction() as connection:
            connection.executescript(SCHEMA)
        with self.transaction() as connection:
            connection.execute("INSERT OR IGNORE INTO settings VALUES ('mode', ?)", (mode,))
            stored_mode = connection.execute("SELECT value FROM settings WHERE key='mode'").fetchone()[0]
            if stored_mode != mode:
                raise SystemExit("Use separate SCHEDULER_DB files for demo mode and live mode.")

    @contextmanager
    def transaction(self, write=True):
        connection = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def recover_interrupted(self):
        with self.transaction() as connection:
            connection.execute(
                """UPDATE deliveries SET status='uncertain', error=?
                   WHERE status='sending'""",
                ("Publishing was interrupted. Check the social account before retrying.",),
            )

    def save(self, body, post_id=None):
        request_key = body.get("request_key") if post_id is None else None
        original_request = None
        if request_key is not None:
            if not isinstance(request_key, str) or not KEY.fullmatch(request_key):
                raise RequestError("Invalid request key.")
            original_request = json.dumps(body, sort_keys=True, ensure_ascii=True)
        with self.transaction() as connection:
            if request_key is not None:
                existing = connection.execute(
                    "SELECT id, original_request FROM posts WHERE request_key=?", (request_key,)
                ).fetchone()
                if existing:
                    if existing["original_request"] != original_request:
                        raise RequestError("This request key has already been used.", 409)
                    return existing["id"]

            caption, image, channels, scheduled_at = parse_post(body, self.channels)
            if post_id is None:
                post_id = uuid4().hex
                connection.execute(
                    """INSERT INTO posts (id, created_at, caption, image_url, channels,
                       scheduled_at, request_key, original_request) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (post_id, timestamp(), caption, image, channels, scheduled_at, request_key, original_request),
                )
            else:
                post = self.get_post(connection, post_id)
                if post["scheduled_at"] is not None or post["canceled"]:
                    raise RequestError("Only drafts can be edited.", 409)
                connection.execute(
                    """UPDATE posts SET caption=?, image_url=?, channels=?, scheduled_at=?
                       WHERE id=?""",
                    (caption, image, channels, scheduled_at, post_id),
                )
            if scheduled_at:
                connection.executemany(
                    "INSERT INTO deliveries (post_id, channel, next_at) VALUES (?, ?, ?)",
                    [(post_id, channel, scheduled_at) for channel in json.loads(channels)],
                )
        return post_id

    @staticmethod
    def get_post(connection, post_id):
        row = connection.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        if row is None:
            raise RequestError("Post not found.", 404)
        return row

    def cancel(self, post_id):
        with self.transaction() as connection:
            post = self.get_post(connection, post_id)
            if post["canceled"]:
                return
            pending = connection.execute(
                "SELECT 1 FROM deliveries WHERE post_id=? AND status='pending'", (post_id,)
            ).fetchone()
            if post["scheduled_at"] and not pending:
                raise RequestError("This post has no pending deliveries to cancel.", 409)
            connection.execute("UPDATE posts SET canceled=1 WHERE id=?", (post_id,))
            connection.execute(
                """UPDATE deliveries SET status='canceled', error=NULL
                   WHERE post_id=? AND status='pending'""",
                (post_id,),
            )

    def manage_delivery(self, post_id, channel, action, body):
        with self.transaction() as connection:
            post = self.get_post(connection, post_id)
            delivery = connection.execute(
                "SELECT * FROM deliveries WHERE post_id=? AND channel=?", (post_id, channel)
            ).fetchone()
            if delivery is None:
                raise RequestError("Delivery not found.", 404)
            if action == "retry":
                if post["canceled"] or delivery["status"] not in ("failed", "uncertain"):
                    raise RequestError("This delivery cannot be retried.", 409)
                if delivery["status"] == "uncertain" and body.get("verified_absent") is not True:
                    raise RequestError("Confirm that the post is absent from the social account before retrying.")
                if channel not in self.channels:
                    raise RequestError("Configure this channel before retrying.")
                connection.execute(
                    """UPDATE deliveries SET status='pending', next_at=?, error=NULL
                       WHERE post_id=? AND channel=?""",
                    (timestamp(), post_id, channel),
                )
            else:
                if delivery["status"] != "uncertain":
                    raise RequestError("Only uncertain deliveries can be marked published.", 409)
                external_id = body.get("external_id")
                if not isinstance(external_id, str) or not 1 <= len(external_id.strip()) <= 200:
                    raise RequestError("Enter the published post ID.")
                connection.execute(
                    """UPDATE deliveries SET status='sent', external_id=?, error=NULL
                       WHERE post_id=? AND channel=?""",
                    (external_id.strip(), post_id, channel),
                )

    def state(self):
        with self.transaction(write=False) as connection:
            rows = connection.execute(
                """SELECT id, caption, image_url, channels, scheduled_at, canceled
                   FROM posts ORDER BY created_at DESC, id DESC"""
            ).fetchall()
            by_post = {row["id"]: dict(row, deliveries=[]) for row in rows}
            for row in connection.execute(
                """SELECT post_id, channel, status, attempts, external_id, error, next_at
                   FROM deliveries ORDER BY channel"""
            ):
                delivery = dict(row)
                by_post[delivery.pop("post_id")]["deliveries"].append(delivery)
        for post in by_post.values():
            states = {delivery["status"] for delivery in post["deliveries"]}
            post["channels"] = json.loads(post["channels"])
            if post.pop("canceled"):
                status = "canceled"
            elif post["scheduled_at"] is None:
                status = "draft"
            elif "sending" in states:
                status = "publishing"
            elif "pending" in states:
                status = "scheduled"
            else:
                status = "complete"
            post["status"] = status
        return {"mode": self.mode, "channels": self.channels, "posts": list(by_post.values())}

    def claim(self):
        with self.transaction() as connection:
            delivery = connection.execute(
                """SELECT d.post_id, d.channel, d.attempts, p.caption, p.image_url
                   FROM deliveries d JOIN posts p ON p.id=d.post_id
                   WHERE d.status='pending' AND d.next_at<=? AND p.canceled=0
                   ORDER BY d.next_at, d.post_id, d.channel LIMIT 1""",
                (timestamp(),),
            ).fetchone()
            if delivery:
                connection.execute(
                    """UPDATE deliveries SET status='sending', attempts=attempts+1
                       WHERE post_id=? AND channel=?""",
                    (delivery["post_id"], delivery["channel"]),
                )
        return delivery

    def publish_next(self):
        delivery = self.claim()
        if delivery is None:
            return False
        post_id, channel = delivery["post_id"], delivery["channel"]
        error = external_id = None
        next_at = timestamp()
        try:
            external_id = self.publisher.publish(
                channel, delivery["caption"], delivery["image_url"], f"{post_id}:{channel}"
            )
            if not isinstance(external_id, str) or not external_id:
                raise ProviderError("The provider returned no post ID. Verify the social account.", outcome="uncertain")
            status = "sent"
        except ProviderError as failure:
            error = str(failure)
            status = "uncertain" if failure.outcome == "uncertain" else "failed"
            if failure.outcome == "retry" and delivery["attempts"] < 3:
                status = "pending"
                delay = max(60 * 2 ** delivery["attempts"], getattr(failure, "retry_after", 0) or 0)
                next_at = timestamp(datetime.now(timezone.utc) + timedelta(seconds=min(delay, 86400)))
        except Exception:
            status = "uncertain"
            error = "An unexpected response interrupted publishing. Check the social account before retrying."

        with self.transaction() as connection:
            if status == "pending" and self.get_post(connection, post_id)["canceled"]:
                status = "canceled"
                error = None
            connection.execute(
                """UPDATE deliveries SET status=?, next_at=?, external_id=?, error=?
                   WHERE post_id=? AND channel=?""",
                (status, next_at, external_id, error, post_id, channel),
            )
        return True
