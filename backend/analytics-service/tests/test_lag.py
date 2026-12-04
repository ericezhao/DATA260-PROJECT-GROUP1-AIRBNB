"""Lag rows survive when kafka-python's end_offsets raises KeyError."""
from app.kafka.lag import _end_offsets, lag_rows


class _Partition:
    def __init__(self, topic, partition):
        self.topic = topic
        self.partition = partition


class _Meta:
    def __init__(self, offset):
        self.offset = offset


class _Consumer:
    """Bulk end_offsets fails the way kafka-python does; single partitions vary."""

    def end_offsets(self, partitions):
        if len(partitions) > 1:
            raise KeyError(partitions[0])
        tp = partitions[0]
        if tp.partition == 99:
            raise KeyError(tp)
        return {tp: 15}


def test_keyerror_on_bulk_end_offsets_keeps_reachable_partitions():
    good = _Partition("booking.approved", 0)
    missing = _Partition("gone.topic", 99)
    found = _end_offsets(_Consumer(), [good, missing])
    assert found == {good: 15}
    assert missing not in found
    rows = lag_rows("analytics-ingest", {good: _Meta(10), missing: _Meta(3)}, found)
    assert rows == [{"group": "analytics-ingest", "topic": "booking.approved", "lag": 5}]
