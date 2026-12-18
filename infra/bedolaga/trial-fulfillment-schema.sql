BEGIN;

-- BEGIN RES CONNECT TRIAL FULFILLMENT CONTRACT
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = 'res_connect_trial_runtime'
    ) THEN
        CREATE ROLE res_connect_trial_runtime
            LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION;
    END IF;
END
$$;

ALTER ROLE res_connect_trial_runtime PASSWORD :'trial_runtime_password';

CREATE TABLE IF NOT EXISTS res_connect_trial_fulfillments (
    claim_id uuid PRIMARY KEY,
    telegram_id bigint NOT NULL CHECK (telegram_id > 0),
    source text NOT NULL CHECK (source IN ('ONBOARDING', 'PROMO')),
    duration_hours integer NOT NULL CONSTRAINT ck_res_connect_trial_duration_hours
        CHECK (duration_hours BETWEEN 1 AND 1440),
    device_limit integer NOT NULL CHECK (device_limit BETWEEN 1 AND 10),
    status text NOT NULL CHECK (status IN ('PENDING', 'DELIVERED', 'BLOCKED')),
    provisional_expires_at timestamptz NOT NULL,
    expires_at timestamptz NULL,
    panel_uuid uuid NULL,
    subscription_url text NULL,
    delivered_at timestamptz NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_res_connect_trial_delivered_activation CHECK (
        (status = 'DELIVERED' AND expires_at IS NOT NULL AND panel_uuid IS NOT NULL
            AND subscription_url IS NOT NULL AND delivered_at IS NOT NULL)
        OR status <> 'DELIVERED'
    )
);

ALTER TABLE res_connect_trial_fulfillments
    DROP CONSTRAINT IF EXISTS res_connect_trial_fulfillments_telegram_id_key;
ALTER TABLE res_connect_trial_fulfillments
    DROP CONSTRAINT IF EXISTS uq_res_connect_trial_fulfillments_telegram_source;
ALTER TABLE res_connect_trial_fulfillments
    ADD CONSTRAINT uq_res_connect_trial_fulfillments_telegram_source
        UNIQUE (telegram_id, source);
ALTER TABLE res_connect_trial_fulfillments
    DROP CONSTRAINT IF EXISTS res_connect_trial_fulfillments_duration_hours_check;
ALTER TABLE res_connect_trial_fulfillments
    DROP CONSTRAINT IF EXISTS ck_res_connect_trial_duration_hours;
ALTER TABLE res_connect_trial_fulfillments
    ADD CONSTRAINT ck_res_connect_trial_duration_hours
        CHECK (duration_hours BETWEEN 1 AND 1440);

-- Upgrade the earlier checkout-owned trial table without touching any payment
-- table. The operation is repeatable and the contract marker is written only
-- after the complete transaction succeeds.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'res_connect_trial_fulfillments'
          AND column_name = 'provisional_expires_at'
    ) THEN
        ALTER TABLE res_connect_trial_fulfillments
            ADD COLUMN provisional_expires_at timestamptz NULL;
        UPDATE res_connect_trial_fulfillments
        SET provisional_expires_at = expires_at;
        ALTER TABLE res_connect_trial_fulfillments
            ALTER COLUMN expires_at DROP NOT NULL;
        UPDATE res_connect_trial_fulfillments
        SET expires_at = NULL
        WHERE status <> 'DELIVERED';
    END IF;
END
$$;

ALTER TABLE res_connect_trial_fulfillments
    ALTER COLUMN provisional_expires_at SET NOT NULL,
    ALTER COLUMN expires_at DROP NOT NULL;

ALTER TABLE res_connect_trial_fulfillments
    DROP CONSTRAINT IF EXISTS ck_res_connect_trial_delivered_activation;

ALTER TABLE res_connect_trial_fulfillments
    ADD CONSTRAINT ck_res_connect_trial_delivered_activation CHECK (
        (status = 'DELIVERED' AND expires_at IS NOT NULL AND panel_uuid IS NOT NULL
            AND subscription_url IS NOT NULL AND delivered_at IS NOT NULL)
        OR status <> 'DELIVERED'
    );

CREATE INDEX IF NOT EXISTS res_connect_trial_fulfillments_created_idx
    ON res_connect_trial_fulfillments(created_at);

-- Refuse to publish a healthy contract marker over a manually drifted ledger.
DO $$
DECLARE
    claim_id_attnum smallint;
    telegram_id_attnum smallint;
    source_attnum smallint;
    invalid_column_count integer;
BEGIN
    SELECT count(*)
    INTO invalid_column_count
    FROM (
        VALUES
            ('claim_id', 'uuid', 'NO'),
            ('telegram_id', 'bigint', 'NO'),
            ('source', 'text', 'NO'),
            ('duration_hours', 'integer', 'NO'),
            ('device_limit', 'integer', 'NO'),
            ('status', 'text', 'NO'),
            ('provisional_expires_at', 'timestamp with time zone', 'NO'),
            ('expires_at', 'timestamp with time zone', 'YES'),
            ('panel_uuid', 'uuid', 'YES'),
            ('subscription_url', 'text', 'YES'),
            ('delivered_at', 'timestamp with time zone', 'YES'),
            ('created_at', 'timestamp with time zone', 'NO'),
            ('updated_at', 'timestamp with time zone', 'NO')
    ) AS required(column_name, data_type, is_nullable)
    LEFT JOIN information_schema.columns AS observed
      ON observed.table_schema = current_schema()
     AND observed.table_name = 'res_connect_trial_fulfillments'
     AND observed.column_name = required.column_name
    WHERE observed.column_name IS NULL
       OR observed.data_type <> required.data_type
       OR observed.is_nullable <> required.is_nullable;

    IF invalid_column_count <> 0 THEN
        RAISE EXCEPTION 'trial fulfillment ledger columns do not match the reviewed contract';
    END IF;

    SELECT attnum INTO claim_id_attnum
    FROM pg_attribute
    WHERE attrelid = 'res_connect_trial_fulfillments'::regclass
      AND attname = 'claim_id'
      AND NOT attisdropped;

    SELECT attnum INTO telegram_id_attnum
    FROM pg_attribute
    WHERE attrelid = 'res_connect_trial_fulfillments'::regclass
      AND attname = 'telegram_id'
        AND NOT attisdropped;

    SELECT attnum INTO source_attnum
    FROM pg_attribute
    WHERE attrelid = 'res_connect_trial_fulfillments'::regclass
      AND attname = 'source'
      AND NOT attisdropped;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'res_connect_trial_fulfillments'::regclass
          AND contype = 'p'
          AND convalidated
          AND conkey = ARRAY[claim_id_attnum]::smallint[]
    ) THEN
        RAISE EXCEPTION 'trial fulfillment ledger claim_id primary key is missing';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'res_connect_trial_fulfillments'::regclass
          AND contype = 'u'
          AND convalidated
          AND conkey = ARRAY[telegram_id_attnum, source_attnum]::smallint[]
    ) THEN
        RAISE EXCEPTION 'trial fulfillment ledger Telegram/source uniqueness is missing';
    END IF;
END
$$;

GRANT CONNECT ON DATABASE bedolaga_production TO res_connect_trial_runtime;
GRANT USAGE ON SCHEMA public TO res_connect_trial_runtime;
REVOKE CREATE ON SCHEMA public FROM res_connect_trial_runtime;
REVOKE ALL PRIVILEGES ON res_connect_trial_fulfillments FROM res_connect_trial_runtime;
GRANT SELECT, INSERT, UPDATE ON res_connect_trial_fulfillments
    TO res_connect_trial_runtime;
-- END RES CONNECT TRIAL FULFILLMENT CONTRACT

CREATE TABLE IF NOT EXISTS res_connect_trial_schema_contract (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    schema_version integer NOT NULL CHECK (schema_version > 0),
    contract_sha256 text NOT NULL CHECK (contract_sha256 ~ '^[0-9a-f]{64}$'),
    applied_at timestamptz NOT NULL DEFAULT now()
);

REVOKE ALL PRIVILEGES ON res_connect_trial_schema_contract
    FROM res_connect_trial_runtime;
GRANT SELECT ON res_connect_trial_schema_contract TO res_connect_trial_runtime;

REVOKE ALL PRIVILEGES ON res_connect_checkout_purchases
    FROM res_connect_trial_runtime, PUBLIC;
REVOKE ALL PRIVILEGES ON res_connect_checkout_payments
    FROM res_connect_trial_runtime, PUBLIC;
REVOKE ALL PRIVILEGES ON res_connect_checkout_schema_contract
    FROM res_connect_trial_runtime, PUBLIC;

INSERT INTO res_connect_trial_schema_contract (
    singleton,
    schema_version,
    contract_sha256,
    applied_at
)
VALUES (
    true,
    2,
    '0679ba0a64858dadbd90b914b111a847a1b969cd5f70b0d7a8a32484465a02c8',
    now()
)
ON CONFLICT (singleton) DO UPDATE
SET schema_version = EXCLUDED.schema_version,
    contract_sha256 = EXCLUDED.contract_sha256,
    applied_at = EXCLUDED.applied_at;

COMMIT;
