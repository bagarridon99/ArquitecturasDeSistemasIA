from prometheus_client import Counter, Gauge, Histogram

LATENCY_BUCKETS = (0.002, 0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.15, 0.18, 0.25, 0.5, 1.0)

REQUEST_DURATION = Histogram(
    "scoring_request_duration_seconds", "Scoring request duration", ["mode"], buckets=LATENCY_BUCKETS)
REQUESTS = Counter(
    "scoring_requests_total", "Scoring requests", ["decision", "mode", "status"])
FALLBACK = Counter("scoring_fallback_total", "Requests decided by rules", ["reason"])
BREAKER_STATE = Gauge("breaker_state", "Circuit breaker: 0 closed, 1 open, 2 half-open")
REDIS_LOOKUP = Histogram(
    "redis_lookup_duration_seconds", "Redis feature lookup",
    buckets=(0.0005, 0.001, 0.002, 0.003, 0.005, 0.01, 0.02, 0.05, 0.1))
GRPC_CALL = Histogram(
    "grpc_call_duration_seconds", "Model gRPC call duration", buckets=LATENCY_BUCKETS)
EVENTS_PUBLISHED = Counter("events_published_total", "Events published to RabbitMQ", ["decision"])
EVENTS_FAILED = Counter("events_publish_failed_total", "Events that could not be published")
