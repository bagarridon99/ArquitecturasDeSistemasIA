"""Design constants (EP2 + Caso 3) and environment-driven endpoints.

All numbers of the design live here; no other module should hard-code them.
"""
import os
from pathlib import Path

# --- Features -----------------------------------------------------------------
FEATURES = [f"V{i}" for i in range(1, 29)] + ["Amount"]
SEED = 42

# --- Decision thresholds: score < 0.3 approve, 0.3-0.7 review, > 0.7 block ----
APPROVE_BELOW = 0.3
BLOCK_ABOVE = 0.7

# --- Latency budget -----------------------------------------------------------
GRPC_TIMEOUT_S = 0.060        # per model call
GLOBAL_DEADLINE_S = 0.180     # circuit-breaker global deadline
REDIS_LOOKUP_TARGET_MS = 10   # EP2 budget: 3 ms
LATENCY_GOAL_CASE_P99_S = 0.090
LATENCY_GOAL_EP2_P99_S = 0.200
INFERENCE_P99_MAX_MS = 15

# --- Redis feature store ------------------------------------------------------
WINDOW_5M_MS = 5 * 60 * 1000
FLAG_PANIC = "flags:panic"
FLAG_CANARY_PCT = "flags:canary_pct"
FLAG_INJECT_LATENCY_MS = "flags:inject_latency_ms"   # fault injection (TC-08)
FLAG_INJECT_NAN = "flags:inject_nan"                 # fault injection (TC-06)
FLAG_CANDIDATE_DELAY_MS = "flags:candidate_delay_ms" # degraded candidate (TC-15)
FLAG_FORCE_BAD_CANDIDATE = "flags:force_bad_candidate"
FLAG_RETRAIN_PAUSED = "flags:retrain_paused"      # keeps the monitor from retraining (tests/demo)
KEY_PROMOTE_DECISION = "promote:decision"
KEY_DRIFT_STATE = "drift:state"
IDEMPOTENCY_TTL_S = 3600

# --- Fallback rules (deterministic, no model). Amount in dataset units --------
RULES_BLOCK_AMOUNT = 3000.0
RULES_BLOCK_SUM_5M = 6000.0
RULES_REVIEW_AMOUNT = 1000.0
RULES_REVIEW_CNT_5M = 10

# --- Input guardrails ---------------------------------------------------------
MAX_BODY_BYTES = 16 * 1024
FEATURE_ABS_MAX = 1000.0      # |V1..V28| above this is treated as invalid features
AMOUNT_MAX = 1_000_000.0      # Amount must be within [0, AMOUNT_MAX]
MODEL_VERSION_PATTERN = r"^v\d+$"

# --- Circuit breaker ----------------------------------------------------------
BREAKER_CONSECUTIVE_FAILURES = 5
BREAKER_WINDOW = 20
BREAKER_MIN_CALLS = 10
BREAKER_ERROR_RATE = 0.5
BREAKER_OPEN_SECONDS = 5.0
BREAKER_HALF_OPEN_SUCCESSES = 3

# --- RabbitMQ -----------------------------------------------------------------
EXCHANGE_EVENTS = "fraud.events"
EXCHANGE_DLX = "fraud.dlx"
QUEUE_DLQ = "q.dlq"
DELIVERY_LIMIT = 3
ROUTING_KEYS = {
    "approve": "transaccion.aprobada",
    "review": "transaccion.revision",
    "block": "transaccion.bloqueada",
}

# --- Alerts (EP2 section 8.2) -------------------------------------------------
ALERT_P99_S = 0.18
ALERT_FALLBACK_RATIO = 0.01
ALERT_5XX_RATIO = 0.005
ALERT_PSI = 0.2
ALERT_BLOCK_RATE_DEVIATION = 0.5

# --- Retraining / canary (env can lower them for the demo) --------------------
PSI_THRESHOLD = 0.2
RETRAIN_MIN_LABELS = int(os.environ.get("RETRAIN_MIN_LABELS", 5000))
RETRAIN_MIN_HOURS = float(os.environ.get("RETRAIN_MIN_HOURS", 24))
SHADOW_P99_MAX_MS = 15
CANARY_PCT = 10
CANARY_ROLLBACK_P99_S = 0.18

# --- Load scenarios (informe tecnico 7.2): target TPS, 60 s warm-up + 5 min steady --
LOAD_SCENARIOS = {"nominal": 2.3, "high": 100.0, "peak": 1000.0, "degraded": 100.0}
LOAD_WARMUP_S = int(os.environ.get("LOAD_WARMUP_S", 60))
LOAD_STEADY_S = int(os.environ.get("LOAD_STEADY_S", 300))
SIM_CUSTOMERS = 2000   # synthetic customers: the dataset has no customer id
DRIFT_FEATURES = ["V4", "V10", "V11", "V12", "V14", "V17"]   # shifted by k sigma with --drift

# --- Environment-driven endpoints --------------------------------------------
REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379/0")
RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://guest:guest@rabbitmq:5672/")
MODEL_SERVICE_ADDR = os.environ.get("MODEL_SERVICE_ADDR", "model-service:50051")
MLFLOW_TRACKING_URI = os.environ.get("MLFLOW_TRACKING_URI", "http://mlflow:5000")
PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://prometheus:9090")
DATABASE_URL = os.environ.get("DATABASE_URL", "")

# --- Model registry -----------------------------------------------------------
MODEL_NAME = "fraude-xgb"
EXPERIMENT_NAME = "fraude-xgb"
ALIAS_CHAMPION = "champion"
ALIAS_CANDIDATE = "candidate"

# --- Paths --------------------------------------------------------------------
DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
MODELS_DIR = Path(os.environ.get("MODELS_DIR", "/app/models"))
RESULTS_DIR = Path(os.environ.get("RESULTS_DIR", "/app/results"))
CHAMPION_DIR = MODELS_DIR / "champion"

# --- Business definitions -----------------------------------------------------
# fraude efectivo = fraud with decision approve / total transactions
# falso positivo  = legitimate with decision block / total blocks
