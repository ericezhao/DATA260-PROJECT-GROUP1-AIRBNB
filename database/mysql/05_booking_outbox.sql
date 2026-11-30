-- Booking-only additive migration. Apply after 04_bookings.sql.
CREATE TABLE IF NOT EXISTS booking_outbox (
    id BIGINT NOT NULL AUTO_INCREMENT,
    property_id BIGINT NOT NULL,
    event_key VARCHAR(256) COLLATE utf8mb4_0900_bin NOT NULL,
    envelope JSON NOT NULL,
    created_at DATETIME(6) NOT NULL,
    next_attempt_at DATETIME(6) NOT NULL,
    attempts INT NOT NULL DEFAULT 0,
    published_at DATETIME(6) NULL,
    last_error VARCHAR(500) NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_booking_outbox_event UNIQUE (event_key),
    KEY ix_booking_outbox_ready (published_at, next_attempt_at, id),
    KEY ix_booking_outbox_property (property_id, published_at, id)
) ENGINE=InnoDB CHARSET=utf8mb4;
