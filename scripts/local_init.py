"""Create the Pub/Sub topics and subscriptions in the emulator, mirroring Terraform (idempotent)."""

import os

from google.api_core.exceptions import AlreadyExists
from google.cloud import pubsub_v1
from google.protobuf.duration_pb2 import Duration

PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "leadpulse-local")
TASKS = os.environ.get("TASK_TOPIC", "leadpulse-tasks")
DEAD = "leadpulse-dead"
GMAIL = os.environ.get("GMAIL_TOPIC", "leadpulse-gmail-events")
GMAIL_PUSH = os.environ.get("GMAIL_PUSH_ENDPOINT", "http://api:8080/gmail/push")
PUSH_ENDPOINT = os.environ.get("PUSH_ENDPOINT", "http://workers:8080/tasks")
ACK_DEADLINE = int(os.environ.get("ACK_DEADLINE_SECONDS", "110"))
MAX_DELIVERY = int(os.environ.get("MAX_DELIVERY_ATTEMPTS", "10"))
MIN_BACKOFF = int(os.environ.get("MIN_BACKOFF_SECONDS", "10"))
MAX_BACKOFF = int(os.environ.get("MAX_BACKOFF_SECONDS", "120"))


def main() -> None:
    publisher = pubsub_v1.PublisherClient()
    subscriber = pubsub_v1.SubscriberClient()
    tasks = publisher.topic_path(PROJECT, TASKS)
    dead = publisher.topic_path(PROJECT, DEAD)
    gmail = publisher.topic_path(PROJECT, GMAIL)
    for topic in (tasks, dead, gmail):
        try:
            publisher.create_topic(name=topic)
            print("created", topic)
        except AlreadyExists:
            print("exists", topic)
    subscriptions = [
        {
            "name": subscriber.subscription_path(PROJECT, "leadpulse-worker"),
            "topic": tasks,
            "ack_deadline_seconds": ACK_DEADLINE,
            "push_config": {"push_endpoint": PUSH_ENDPOINT},
            "dead_letter_policy": {
                "dead_letter_topic": dead,
                "max_delivery_attempts": MAX_DELIVERY,
            },
            "retry_policy": {
                "minimum_backoff": Duration(seconds=MIN_BACKOFF),
                "maximum_backoff": Duration(seconds=MAX_BACKOFF),
            },
        },
        {
            "name": subscriber.subscription_path(PROJECT, "leadpulse-gmail-push"),
            "topic": gmail,
            "ack_deadline_seconds": 60,
            "push_config": {"push_endpoint": GMAIL_PUSH},
            "dead_letter_policy": {
                "dead_letter_topic": dead,
                "max_delivery_attempts": MAX_DELIVERY,
            },
            "retry_policy": {
                "minimum_backoff": Duration(seconds=MIN_BACKOFF),
                "maximum_backoff": Duration(seconds=MAX_BACKOFF),
            },
        },
        {"name": subscriber.subscription_path(PROJECT, "leadpulse-inspect"), "topic": dead},
    ]
    for request in subscriptions:
        try:
            subscriber.create_subscription(request=request)
            print("created", request["name"])
        except AlreadyExists:
            print("exists", request["name"])


if __name__ == "__main__":
    main()
