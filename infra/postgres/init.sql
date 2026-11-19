-- Schema and roles. Run once by init.sh (psql variables app_pw and ro_pw come from the environment).

CREATE TABLE audit_log (
    id             bigserial PRIMARY KEY,
    transaction_id text        NOT NULL UNIQUE,
    decision       text        NOT NULL CHECK (decision IN ('approve', 'review', 'block')),
    mode           text        NOT NULL CHECK (mode IN ('model', 'fallback')),
    model_version  text,
    score          double precision,
    features       jsonb       NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_log_created_at_idx ON audit_log (created_at);

-- audit_log is append-only: no UPDATE, DELETE or TRUNCATE, for any role.
CREATE FUNCTION audit_log_reject() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only: % is not allowed', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$;
CREATE TRIGGER audit_log_no_update_delete
    BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_reject();
CREATE TRIGGER audit_log_no_truncate
    BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION audit_log_reject();

CREATE TABLE cases (
    id             bigserial PRIMARY KEY,
    transaction_id text        NOT NULL UNIQUE,
    status         text        NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'pending_approval', 'closed_fraud', 'closed_legit')),
    shap           jsonb,
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE case_verdicts (
    id         bigserial PRIMARY KEY,
    case_id    bigint      NOT NULL REFERENCES cases (id),
    "user"     text        NOT NULL,
    verdict    text        NOT NULL CHECK (verdict IN ('fraud', 'legit')),
    approver   text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE labels (
    id             bigserial PRIMARY KEY,
    transaction_id text        NOT NULL,
    is_fraud       boolean     NOT NULL,
    source         text        NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (transaction_id, source)
);

CREATE TABLE model_events (
    id           bigserial PRIMARY KEY,
    event        text        NOT NULL,
    from_version text,
    to_version   text,
    detail       jsonb,
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- Application role: cannot UPDATE or DELETE audit_log (it only inserts and reads).
CREATE ROLE fraude_app LOGIN PASSWORD :'app_pw';
GRANT SELECT, INSERT ON audit_log, labels, model_events TO fraude_app;
GRANT SELECT, INSERT, UPDATE ON cases, case_verdicts TO fraude_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO fraude_app;
REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM fraude_app;

-- Read-only role for Grafana.
CREATE ROLE fraude_ro LOGIN PASSWORD :'ro_pw';
GRANT SELECT ON ALL TABLES IN SCHEMA public TO fraude_ro;
