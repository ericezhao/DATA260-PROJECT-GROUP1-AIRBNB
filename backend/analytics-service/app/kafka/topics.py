"""Kafka topics this service is planned to produce and consume.

Topic names are defined centrally in shared/kafka/topics.py.
Every message must be a validated shared.kafka.EventEnvelope.
"""
from shared.kafka.topics import ALL_TOPICS, DOMAIN_TOPICS, dlq_topic

PRODUCES: list[str] = []
# analytics-ingest reads every domain topic. analytics-dlq-monitor reads every *.dlq topic.
INGEST_TOPICS: list[str] = list(DOMAIN_TOPICS)
DLQ_TOPICS: list[str] = [dlq_topic(topic) for topic in DOMAIN_TOPICS]
CONSUMES: list[str] = list(ALL_TOPICS)
