"""Analytics calls. `track_event` records a CONVERSION and must survive any flag cleanup."""

EVENTS = []
EXPOSURES = []


def track_event(name, **props):
    EVENTS.append((name, props))


def track_exposure(flag, variant):
    """Experiment exposure: only meaningful while the flag's experiment runs."""
    EXPOSURES.append((flag, variant))
