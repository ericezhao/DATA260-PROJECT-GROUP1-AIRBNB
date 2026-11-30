-- Property & Search service schema (owner: Sanjana Reddy Katham).
-- API design document sections 4, 7 and 13; project spec sections 3.2 and 4.
-- MySQL 8.4, InnoDB, utf8mb4. Every statement is safe to re-run.
--
-- Runs automatically on the first start of an empty MySQL volume. For an existing volume,
-- apply it (and load the sample data) from the repository root with:
--   PYTHONPATH=. .venv/bin/python scripts/load_property_seed.py
-- Only property-service writes these tables. The booking worker may read
-- availability_blocks (read-only).

-- ---------------------------------------------------------------------------
-- Listings. host_id refers to user-service hosts (no cross-service FK).
-- version: optimistic lock for /properties/update.
-- availability_version: compare-and-increment counter for /properties/availability/update.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS properties (
    property_id           INT               NOT NULL AUTO_INCREMENT,
    host_id               INT               NOT NULL,
    title                 VARCHAR(120)      NOT NULL,
    description           TEXT              NOT NULL,
    property_type         ENUM('apartment','house','condo','cabin','private_room','shared_room') NOT NULL,
    address_line1         VARCHAR(200)      NOT NULL,
    city                  VARCHAR(80)       NOT NULL,
    state                 CHAR(2)           NOT NULL,
    postal_code           VARCHAR(10)       NOT NULL,
    country               VARCHAR(60)       NOT NULL DEFAULT 'USA',
    latitude              DECIMAL(9,6)      NOT NULL,
    longitude             DECIMAL(9,6)      NOT NULL,
    capacity              TINYINT UNSIGNED  NOT NULL,
    bedrooms              TINYINT UNSIGNED  NOT NULL,
    bathrooms             DECIMAL(3,1)      NOT NULL,
    nightly_price         DECIMAL(10,2)     NOT NULL,
    cleaning_fee          DECIMAL(10,2)     NOT NULL DEFAULT 0.00,
    currency              CHAR(3)           NOT NULL DEFAULT 'USD',
    status                ENUM('draft','active','inactive','deleted') NOT NULL DEFAULT 'active',
    rating                DECIMAL(3,2)      NULL,
    review_count          INT UNSIGNED      NOT NULL DEFAULT 0,
    version               INT UNSIGNED      NOT NULL DEFAULT 1,
    availability_version  INT UNSIGNED      NOT NULL DEFAULT 1,
    created_datetime      DATETIME(6)       NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    updated_datetime      DATETIME(6)       NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (property_id),
    -- search: WHERE city = ? AND status = 'active' AND nightly_price BETWEEN ? AND ?
    INDEX idx_city_status_price (city, status, nightly_price),
    -- byHost: WHERE host_id = ? AND status IN (...)
    INDEX idx_host (host_id, status),
    -- search_strategy "fulltext": MATCH(title, description) AGAINST (q)
    FULLTEXT INDEX ft_title_description (title, description),
    CONSTRAINT ck_properties_capacity     CHECK (capacity BETWEEN 1 AND 16),
    CONSTRAINT ck_properties_bedrooms     CHECK (bedrooms BETWEEN 0 AND 20),
    CONSTRAINT ck_properties_bathrooms    CHECK (bathrooms BETWEEN 0 AND 20 AND bathrooms * 2 = FLOOR(bathrooms * 2)),
    CONSTRAINT ck_properties_price        CHECK (nightly_price BETWEEN 10.00 AND 10000.00),
    CONSTRAINT ck_properties_cleaning_fee CHECK (cleaning_fee BETWEEN 0.00 AND 1000.00),
    CONSTRAINT ck_properties_currency     CHECK (currency = 'USD'),
    CONSTRAINT ck_properties_rating       CHECK (rating IS NULL OR rating BETWEEN 1.00 AND 5.00),
    CONSTRAINT ck_properties_latitude     CHECK (latitude BETWEEN -90 AND 90),
    CONSTRAINT ck_properties_longitude    CHECK (longitude BETWEEN -180 AND 180),
    CONSTRAINT ck_properties_versions     CHECK (version >= 1 AND availability_version >= 1)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- Amenities (API doc section 4). The (amenity, property_id) index serves the
-- "every requested amenity present" search filter.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS property_amenities (
    property_id  INT  NOT NULL,
    amenity      ENUM('wifi','kitchen','parking','washer','air_conditioning','heating','pool',
                      'pet_friendly','workspace','tv','hot_tub','ev_charger') NOT NULL,
    PRIMARY KEY (property_id, amenity),
    INDEX idx_amenity_property (amenity, property_id),
    CONSTRAINT fk_amenities_property FOREIGN KEY (property_id)
        REFERENCES properties (property_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- Photos. file_key names a file in backend/property-service/media/pool/;
-- url is the public path served by GET /media/properties/<property_id>/<position>.jpg.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS property_photos (
    photo_id     INT               NOT NULL AUTO_INCREMENT,
    property_id  INT               NOT NULL,
    position     TINYINT UNSIGNED  NOT NULL,
    file_key     VARCHAR(120)      NOT NULL,
    url          VARCHAR(300)      NOT NULL,
    PRIMARY KEY (photo_id),
    UNIQUE KEY uq_photos_property_position (property_id, position),
    CONSTRAINT ck_photos_position CHECK (position >= 1),
    CONSTRAINT fk_photos_property FOREIGN KEY (property_id)
        REFERENCES properties (property_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- Availability blocks. start_date inclusive, end_date exclusive.
-- blocked = host block; held = pending reservation; booked = approved reservation.
-- Booking-sourced rows (source 'booking') are written only by the
-- property-availability-sync consumer and carry the reservation_id.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS availability_blocks (
    availability_id   INT           NOT NULL AUTO_INCREMENT,
    property_id       INT           NOT NULL,
    start_date        DATE          NOT NULL,
    end_date          DATE          NOT NULL,
    status            ENUM('blocked','held','booked') NOT NULL,
    source            ENUM('host','booking') NOT NULL,
    reservation_id    CHAR(36)      NULL,
    guest_id          INT           NULL,
    note              VARCHAR(200)  NULL,
    updated_datetime  DATETIME(6)   NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (availability_id),
    UNIQUE KEY uq_blocks_reservation (reservation_id),
    -- overlap checks and calendar reads: WHERE property_id = ? AND start_date < ? AND end_date > ?
    INDEX idx_property_dates (property_id, start_date, end_date),
    CONSTRAINT ck_blocks_dates CHECK (end_date > start_date),
    CONSTRAINT fk_blocks_property FOREIGN KEY (property_id)
        REFERENCES properties (property_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- Saved properties. guest_id refers to user-service guests (no cross-service FK).
-- The primary key is the unique (guest_id, property_id) constraint.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS saved_properties (
    guest_id     INT          NOT NULL,
    property_id  INT          NOT NULL,
    saved_at     DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (guest_id, property_id),
    INDEX idx_saved_property (property_id),
    CONSTRAINT fk_saved_property FOREIGN KEY (property_id)
        REFERENCES properties (property_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- Consumer de-duplication (API doc 3.3, shared.kafka.idempotency).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS property_processed_events (
    consumer_group   VARCHAR(64)   NOT NULL,
    idempotency_key  VARCHAR(256)  NOT NULL,
    processed_at     TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (consumer_group, idempotency_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- Furthest state reached by each reservation, so booking events that arrive out of
-- order cannot move a reservation backwards (property-availability-sync).
-- Rank: held (booking.pending) < booked (booking.approved) < released
-- (booking.declined / booking.cancelled, including expiry). released is terminal.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS property_reservation_states (
    reservation_id    CHAR(36)     NOT NULL,
    property_id       INT          NOT NULL,
    state             ENUM('held','booked','released') NOT NULL,
    last_event        VARCHAR(40)  NOT NULL,
    updated_datetime  DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (reservation_id),
    INDEX idx_reservation_states_property (property_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Recorded once, so re-running this script does not add duplicate rows.
INSERT INTO schema_info (component, version)
SELECT 'property-service', '0.1.0' FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM schema_info WHERE component = 'property-service' AND version = '0.1.0');
