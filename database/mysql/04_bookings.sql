-- Booking-owned schema. The Docker entrypoint applies this on a new volume.
-- For an existing volume, see the Booking Service README.
-- Host and pricing are resolved by the worker before a request becomes pending_host.

CREATE TABLE IF NOT EXISTS booking_processed_events (
	consumer_group VARCHAR(64) COLLATE utf8mb4_0900_bin NOT NULL,
	idempotency_key VARCHAR(256) COLLATE utf8mb4_0900_bin NOT NULL,
	processed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
	PRIMARY KEY (consumer_group, idempotency_key)
) ENGINE=InnoDB CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS idempotency_keys (
	idempotency_key VARCHAR(256) COLLATE utf8mb4_0900_bin NOT NULL,
	actor_id VARCHAR(128) NOT NULL,
	request_hash VARCHAR(64) NOT NULL,
	http_status INTEGER NOT NULL,
	response_body JSON NOT NULL,
	created_at DATETIME(6) NOT NULL,
	expires_at DATETIME(6) NOT NULL,
	PRIMARY KEY (idempotency_key),
	KEY ix_idempotency_keys_expires_at (expires_at)
) ENGINE=InnoDB CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS property_locks (
	property_id BIGINT NOT NULL,
	created_at DATETIME(6) NOT NULL,
	PRIMARY KEY (property_id)
) ENGINE=InnoDB CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS reservations (
	reservation_id VARCHAR(36) NOT NULL,
	property_id BIGINT NOT NULL,
	guest_id BIGINT NOT NULL,
	host_id BIGINT,
	check_in DATE NOT NULL,
	check_out DATE NOT NULL,
	guest_count INTEGER NOT NULL,
	guest_message VARCHAR(1000),
	booking_datetime DATETIME(6) NOT NULL,
	status ENUM('processing','pending_host','approved','declined','cancelled','rejected','expired') NOT NULL,
	nightly_price DECIMAL(10, 2),
	cleaning_fee DECIMAL(10, 2),
	subtotal DECIMAL(10, 2),
	service_fee DECIMAL(10, 2),
	total DECIMAL(10, 2),
	currency VARCHAR(3) NOT NULL DEFAULT 'USD',
	cancellation_reason TEXT,
	cancelled_by VARCHAR(128),
	trace_id VARCHAR(36) NOT NULL,
	created_at DATETIME(6) NOT NULL,
	updated_at DATETIME(6) NOT NULL,
	PRIMARY KEY (reservation_id),
	CONSTRAINT ck_reservation_stay CHECK (DATEDIFF(check_out, check_in) BETWEEN 1 AND 30),
	CONSTRAINT ck_reservation_guest_count CHECK (guest_count >= 1),
	CONSTRAINT ck_reservation_currency CHECK (currency = 'USD'),
	KEY ix_reservations_check_in (check_in),
	KEY ix_reservations_check_out (check_out),
	KEY ix_reservations_guest_id (guest_id),
	KEY ix_reservations_host_id (host_id),
	KEY ix_reservations_property_id (property_id),
	KEY ix_reservations_status (status)
) ENGINE=InnoDB CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS reservation_nights (
	reservation_id VARCHAR(36) NOT NULL,
	night_date DATE NOT NULL,
	property_id BIGINT NOT NULL,
	PRIMARY KEY (reservation_id, night_date),
	CONSTRAINT uq_reservation_nights_property_date UNIQUE (property_id, night_date),
	FOREIGN KEY(reservation_id) REFERENCES reservations (reservation_id)
) ENGINE=InnoDB CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS reservation_status_history (
	id BIGINT NOT NULL AUTO_INCREMENT,
	reservation_id VARCHAR(36) NOT NULL,
	previous_status ENUM('processing','pending_host','approved','declined','cancelled','rejected','expired'),
	new_status ENUM('processing','pending_host','approved','declined','cancelled','rejected','expired') NOT NULL,
	actor_id VARCHAR(128) NOT NULL,
	trace_id VARCHAR(36) NOT NULL,
	timestamp DATETIME(6) NOT NULL,
	reason TEXT,
	PRIMARY KEY (id),
	FOREIGN KEY(reservation_id) REFERENCES reservations (reservation_id),
	KEY ix_status_history_reservation_timestamp (reservation_id, timestamp)
) ENGINE=InnoDB CHARSET=utf8mb4;
