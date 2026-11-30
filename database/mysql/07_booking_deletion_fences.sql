-- Booking owns these locks and permanent deletion records.
CREATE TABLE IF NOT EXISTS booking_deletion_fences (
    entity_type VARCHAR(8) NOT NULL,
    entity_id BIGINT NOT NULL,
    deleted_at DATETIME(6),
    host_id BIGINT,
    PRIMARY KEY (entity_type, entity_id)
) ENGINE=InnoDB CHARSET=utf8mb4;

-- Keep the accepted host on the authorization receipt, which can survive
-- an HTTP transaction rollback after Kafka acknowledged the request.
SET @booking_host_snapshot_ddl = IF(
    EXISTS (
        SELECT 1 FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'booking_request_intents' AND COLUMN_NAME = 'host_id'
    ),
    'DO 0',
    'ALTER TABLE booking_request_intents ADD COLUMN host_id BIGINT NULL'
);
PREPARE booking_host_snapshot_stmt FROM @booking_host_snapshot_ddl;
EXECUTE booking_host_snapshot_stmt;
DEALLOCATE PREPARE booking_host_snapshot_stmt;
