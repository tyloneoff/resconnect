BEGIN;

-- BEGIN RES CONNECT CABINET CHECKOUT CONTRACT
CREATE TABLE IF NOT EXISTS res_connect_checkout_purchases (
    id uuid PRIMARY KEY,
    token_hash text NOT NULL UNIQUE CHECK (length(token_hash) = 43),
    checkout_authorization_hash text NOT NULL UNIQUE CHECK (length(checkout_authorization_hash) = 43),
    support_reference text NOT NULL UNIQUE CHECK (support_reference ~ '^RES-[A-Z2-7]{12}$'),
    stable_user_id text NOT NULL CHECK (stable_user_id ~ '^rc_[A-Za-z0-9_-]{43}$'),
    contact_type text NOT NULL CHECK (contact_type IN ('email', 'telegram')),
    contact_hash text NOT NULL CHECK (length(contact_hash) = 43),
    telegram_id bigint NULL CHECK (telegram_id IS NULL OR telegram_id > 0),
    purchase_kind text NOT NULL DEFAULT 'SUBSCRIPTION'
        CHECK (purchase_kind IN ('SUBSCRIPTION', 'DEVICE_ADDON')),
    period_days integer NOT NULL,
    extra_devices integer NOT NULL DEFAULT 0 CHECK (extra_devices BETWEEN 0 AND 8),
    entitlement_effective_at timestamptz NULL,
    entitlement_target_expiry timestamptz NULL,
    entitlement_target_device_limit integer NULL CHECK (entitlement_target_device_limit BETWEEN 2 AND 10),
    entitlement_target_status text NULL CHECK (entitlement_target_status IN ('ACTIVE', 'DISABLED')),
    entitlement_target_marker text NULL CHECK (
        entitlement_target_marker IS NULL
        OR entitlement_target_marker ~ '^res-connect-entitlements:[0-9a-f]{64}$'
    ),
    entitlement_generation_state text NOT NULL DEFAULT 'NONE'
        CHECK (entitlement_generation_state IN ('NONE', 'APPLYING', 'APPLIED', 'REVOKED')),
    entitlement_generation_action text NULL
        CHECK (entitlement_generation_action IN ('CONFIRM', 'CHARGEBACK')),
    amount_kopeks integer NOT NULL CHECK (amount_kopeks > 0),
    status text NOT NULL CHECK (
        status IN (
            'CREATING', 'PENDING', 'INPROGRESS', 'CONFIRMED', 'DELIVERED',
            'FAILED', 'CANCELED', 'EXPIRED', 'CREATE_FAILED',
            'FULFILLMENT_BLOCKED', 'CHARGEBACKED'
        )
    ),
    panel_uuid uuid NULL,
    subscription_url text NULL,
    delivered_at timestamptz NULL,
    chargeback_at timestamptz NULL,
    fulfillment_count integer NOT NULL DEFAULT 0 CHECK (fulfillment_count BETWEEN 0 AND 1),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (
        (status = 'DELIVERED' AND panel_uuid IS NOT NULL AND subscription_url IS NOT NULL
            AND delivered_at IS NOT NULL AND fulfillment_count = 1)
        OR status <> 'DELIVERED'
    ),
    CHECK (status <> 'CHARGEBACKED' OR chargeback_at IS NOT NULL),
    CONSTRAINT res_connect_checkout_purchases_entitlement_generation_contract_check CHECK (
        entitlement_generation_state <> 'APPLYING'
        OR (
            entitlement_generation_action IS NOT NULL
            AND entitlement_effective_at IS NOT NULL
            AND entitlement_target_device_limit IS NOT NULL
            AND entitlement_target_status IS NOT NULL
            AND entitlement_target_marker IS NOT NULL
            AND (
                entitlement_target_status <> 'ACTIVE'
                OR entitlement_target_expiry IS NOT NULL
            )
        )
    )
);

ALTER TABLE res_connect_checkout_purchases
    ADD COLUMN IF NOT EXISTS telegram_id bigint NULL CHECK (telegram_id IS NULL OR telegram_id > 0);

ALTER TABLE res_connect_checkout_purchases
    ADD COLUMN IF NOT EXISTS purchase_kind text NOT NULL DEFAULT 'SUBSCRIPTION'
        CHECK (purchase_kind IN ('SUBSCRIPTION', 'DEVICE_ADDON'));


ALTER TABLE res_connect_checkout_purchases
    ADD COLUMN IF NOT EXISTS entitlement_effective_at timestamptz NULL;
ALTER TABLE res_connect_checkout_purchases
    ADD COLUMN IF NOT EXISTS entitlement_target_expiry timestamptz NULL;
ALTER TABLE res_connect_checkout_purchases
    ADD COLUMN IF NOT EXISTS entitlement_target_device_limit integer NULL
        CHECK (entitlement_target_device_limit BETWEEN 2 AND 10);
ALTER TABLE res_connect_checkout_purchases
    ADD COLUMN IF NOT EXISTS entitlement_target_status text NULL
        CHECK (entitlement_target_status IN ('ACTIVE', 'DISABLED'));
ALTER TABLE res_connect_checkout_purchases
    ADD COLUMN IF NOT EXISTS entitlement_target_marker text NULL
        CHECK (entitlement_target_marker IS NULL OR entitlement_target_marker ~ '^res-connect-entitlements:[0-9a-f]{64}$');
ALTER TABLE res_connect_checkout_purchases
    ADD COLUMN IF NOT EXISTS entitlement_generation_state text NOT NULL DEFAULT 'NONE'
        CHECK (entitlement_generation_state IN ('NONE', 'APPLYING', 'APPLIED', 'REVOKED'));
ALTER TABLE res_connect_checkout_purchases
    ADD COLUMN IF NOT EXISTS entitlement_generation_action text NULL
        CHECK (entitlement_generation_action IN ('CONFIRM', 'CHARGEBACK'));

ALTER TABLE res_connect_checkout_purchases
    DROP CONSTRAINT IF EXISTS res_connect_checkout_purchases_entitlement_generation_contract_check;
ALTER TABLE res_connect_checkout_purchases
    ADD CONSTRAINT res_connect_checkout_purchases_entitlement_generation_contract_check CHECK (
        entitlement_generation_state <> 'APPLYING'
        OR (
            entitlement_generation_action IS NOT NULL
            AND entitlement_effective_at IS NOT NULL
            AND entitlement_target_device_limit IS NOT NULL
            AND entitlement_target_status IS NOT NULL
            AND entitlement_target_marker IS NOT NULL
            AND (
                entitlement_target_status <> 'ACTIVE'
                OR entitlement_target_expiry IS NOT NULL
            )
        )
    );

UPDATE res_connect_checkout_purchases
SET entitlement_effective_at = COALESCE(delivered_at, created_at)
WHERE status = 'DELIVERED' AND entitlement_effective_at IS NULL;

UPDATE res_connect_checkout_purchases
SET entitlement_generation_state = 'APPLIED'
WHERE status = 'DELIVERED' AND entitlement_generation_state = 'NONE';

CREATE UNIQUE INDEX IF NOT EXISTS res_connect_entitlement_applying_uidx
    ON res_connect_checkout_purchases(telegram_id)
    WHERE telegram_id IS NOT NULL AND entitlement_generation_state = 'APPLYING';

-- The original checkout accepted only subscription periods.  Device-limit
-- add-ons intentionally use period_days=0 so a successful payment can never
-- be mistaken for a renewal.  These names are stable on both fresh and
-- upgraded installations, making this bootstrap file safe to re-apply.
ALTER TABLE res_connect_checkout_purchases
    DROP CONSTRAINT IF EXISTS res_connect_checkout_purchases_period_days_check;
ALTER TABLE res_connect_checkout_purchases
    ADD CONSTRAINT res_connect_checkout_purchases_period_days_check
    CHECK (period_days IN (0, 3, 30, 90));

ALTER TABLE res_connect_checkout_purchases
    DROP CONSTRAINT IF EXISTS res_connect_checkout_purchases_kind_contract_check;
ALTER TABLE res_connect_checkout_purchases
    ADD CONSTRAINT res_connect_checkout_purchases_kind_contract_check CHECK (
        (purchase_kind = 'SUBSCRIPTION' AND period_days IN (3, 30, 90))
        OR
        (purchase_kind = 'DEVICE_ADDON' AND period_days = 0
            AND extra_devices BETWEEN 1 AND 8)
    );

ALTER TABLE res_connect_checkout_purchases
    ADD COLUMN IF NOT EXISTS checkout_authorization_hash text NULL
        CHECK (checkout_authorization_hash IS NULL OR length(checkout_authorization_hash) = 43);

ALTER TABLE res_connect_checkout_purchases
    ADD COLUMN IF NOT EXISTS support_reference text NULL
        CHECK (support_reference IS NULL OR support_reference ~ '^RES-[A-Z2-7]{12}$');

CREATE UNIQUE INDEX IF NOT EXISTS res_connect_checkout_authorization_hash_uidx
    ON res_connect_checkout_purchases(checkout_authorization_hash)
    WHERE checkout_authorization_hash IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS res_connect_checkout_support_reference_uidx
    ON res_connect_checkout_purchases(support_reference)
    WHERE support_reference IS NOT NULL;

-- Reserve one device-limit mutation per Telegram identity until it reaches a
-- terminal state. Without this guard two browser tabs could both pass the
-- pre-payment panel read and charge for capacity that only one can receive.
CREATE UNIQUE INDEX IF NOT EXISTS res_connect_device_addon_inflight_uidx
    ON res_connect_checkout_purchases(telegram_id)
    WHERE purchase_kind = 'DEVICE_ADDON'
      AND status IN (
          'CREATING', 'PENDING', 'INPROGRESS', 'CONFIRMED',
          'FULFILLMENT_BLOCKED'
      );

CREATE TABLE IF NOT EXISTS res_connect_checkout_payments (
    id uuid PRIMARY KEY,
    purchase_id uuid NOT NULL UNIQUE
        REFERENCES res_connect_checkout_purchases(id) ON DELETE RESTRICT,
    correlation_payload text NOT NULL UNIQUE
        CHECK (correlation_payload ~ '^res-connect:[0-9a-f-]{36}$'),
    provider_transaction_id text NULL UNIQUE,
    provider_status text NOT NULL CHECK (
        provider_status IN (
            'CREATING', 'PENDING', 'INPROGRESS', 'CONFIRMED',
            'FAILED', 'CANCELED', 'EXPIRED', 'CREATE_FAILED', 'CHARGEBACKED'
        )
    ),
    last_callback_sha256 text NULL
        CHECK (last_callback_sha256 IS NULL OR last_callback_sha256 ~ '^[0-9a-f]{64}$'),
    callback_count integer NOT NULL DEFAULT 0 CHECK (callback_count >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS res_connect_checkout_purchases_created_idx
    ON res_connect_checkout_purchases(created_at);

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
    CHECK (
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

-- Upgrade the pre-activation schema in place.  The old expires_at value was
-- calculated when the claim was merely reserved.  Keep it only as the stable
-- provisional create value; the nullable expires_at below is the one-time
-- activation expiry persisted after the panel user is durably observed.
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

-- END RES CONNECT CABINET CHECKOUT CONTRACT

-- This singleton is deliberately written only after the complete DDL contract
-- above succeeds.  ON_ERROR_STOP plus the surrounding transaction means a
-- partial application can never advertise a healthy schema.  The runtime
-- checks both fields exactly; the SHA-256 is over the normalized text between
-- the BEGIN/END contract sentinels.
CREATE TABLE IF NOT EXISTS res_connect_checkout_schema_contract (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    schema_version integer NOT NULL CHECK (schema_version > 0),
    contract_sha256 text NOT NULL CHECK (contract_sha256 ~ '^[0-9a-f]{64}$'),
    applied_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO res_connect_checkout_schema_contract (
    singleton,
    schema_version,
    contract_sha256,
    applied_at
)
VALUES (
    true,
    2,
    'f13fcc53e27fe462273f7238f7e2b984b929e624cbe49869c49e91a9ffc0e778',
    now()
)
ON CONFLICT (singleton) DO UPDATE
SET schema_version = EXCLUDED.schema_version,
    contract_sha256 = EXCLUDED.contract_sha256,
    applied_at = EXCLUDED.applied_at;

COMMIT;
