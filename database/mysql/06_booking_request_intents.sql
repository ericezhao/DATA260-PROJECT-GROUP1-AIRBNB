-- Booking-only authorization receipts. A receipt is not an HTTP processing record.
CREATE TABLE IF NOT EXISTS booking_request_intents (
    reservation_id VARCHAR(36) NOT NULL,
    property_id BIGINT NOT NULL,
    request_digest CHAR(64) NOT NULL,
    trace_id VARCHAR(36) NOT NULL,
    prepared_at DATETIME(6) NOT NULL,
    PRIMARY KEY (reservation_id),
    KEY ix_booking_request_intents_property (property_id)
) ENGINE=InnoDB CHARSET=utf8mb4;
