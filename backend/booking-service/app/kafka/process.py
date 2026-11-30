"""Signal handling for standalone Booking processes."""

import signal
from threading import Event


def stop_on_signal() -> Event:
    stop = Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    return stop
