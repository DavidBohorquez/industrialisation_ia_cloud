class TemporaryFailure(Exception):
    """A dependency (database, message broker) cannot be reached right now: retry later.

    Adapters translate their driver's connection errors into this one, so the relay and the
    worker can wait and retry without knowing psycopg or pika (ADR-0019).
    """
