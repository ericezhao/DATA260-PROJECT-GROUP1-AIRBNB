// Analytics collections owned by Eric Zhao (analytics-service).
// Runs once, on the first start of an empty MongoDB volume.
// The service also creates these indexes on startup so an existing volume stays current.
const dbName = process.env.MONGO_INITDB_DATABASE || "airbnb_group1";
const appDb = db.getSiblingDB(dbName);

appDb.createCollection("event_log");
appDb.event_log.createIndex({ trace_id: 1, timestamp: 1 }, { name: "trace_timestamp" });
appDb.event_log.createIndex({ event_type: 1, timestamp: 1 }, { name: "type_timestamp" });
appDb.event_log.createIndex({ idempotency_key: 1 }, { unique: true, name: "uniq_idempotency_key" });

appDb.createCollection("service_logs");
appDb.service_logs.createIndex({ trace_id: 1, timestamp: 1 }, { name: "trace_timestamp" });
appDb.service_logs.createIndex({ idempotency_key: 1 }, { unique: true, name: "uniq_idempotency_key" });

appDb.createCollection("dlq_records");
appDb.dlq_records.createIndex({ failed_at: 1 }, { name: "failed_at" });
appDb.dlq_records.createIndex(
  { original_topic: 1, partition: 1, offset: 1 },
  { unique: true, name: "uniq_dlq_offset" },
);

appDb.createCollection("rollups");
appDb.rollups.createIndex({ rollup_key: 1 }, { unique: true, name: "uniq_rollup_key" });

appDb.createCollection("analytics_processed_events");
appDb.analytics_processed_events.createIndex(
  { consumer_group: 1, idempotency_key: 1 },
  { unique: true, name: "uniq_consumer_group_idempotency_key" },
);
