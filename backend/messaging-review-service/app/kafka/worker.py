from shared.kafka.consumer import run_consumer

from app.config import settings
from app.services.messaging import handle_booking_event


if __name__ == "__main__":
    run_consumer(
        topics=["booking.approved", "booking.cancelled"],
        group_id="messaging-review-service",
        handler=handle_booking_event,
        bootstrap_servers=settings.kafka_bootstrap_servers,
        client_id="messaging-review-consumer",
    )