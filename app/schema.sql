-- Schéma uzla (spec: sekcia Dátový model). Spúšťa sa pri každom štarte, preto IF NOT EXISTS.

CREATE TABLE IF NOT EXISTS tickets (
    id          UUID PRIMARY KEY,                 -- generuje uzol pri vytvorení (uuid4)
    origin_node TEXT NOT NULL,                    -- pôvod záznamu = vlastník (smie ho meniť)
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    priority    TEXT NOT NULL CHECK (priority IN ('nizka', 'stredna', 'vysoka')),
    status      TEXT NOT NULL CHECK (status IN ('nova', 'riesi_sa', 'vyriesena')),
    assignee    TEXT NOT NULL DEFAULT '',
    version     INT  NOT NULL,                    -- 1 pri vytvorení, +1 pri každej zmene
    updated_at  TIMESTAMPTZ NOT NULL,
    deleted     BOOLEAN NOT NULL DEFAULT FALSE,   -- tombstone: záznam sa nemaže, len označí
    checksum    TEXT NOT NULL                     -- SHA-256 z kanonického JSON polí záznamu
);

-- Odchádzajúce operácie. Zapisujú sa v tej istej transakcii ako zmena v tickets.
CREATE TABLE IF NOT EXISTS outbox (
    seq        BIGSERIAL PRIMARY KEY,             -- poradie odosielania
    op_id      UUID NOT NULL UNIQUE,              -- identita operácie (idempotencia u príjemcu)
    ticket_id  UUID NOT NULL,
    op_type    TEXT NOT NULL CHECK (op_type IN ('CREATE', 'UPDATE', 'DELETE')),
    version    INT  NOT NULL,
    payload    JSONB NOT NULL,                    -- celý stav záznamu vrátane checksum
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Stav doručenia každej operácie ku každému peerovi (NULL delivered_at = čaká).
CREATE TABLE IF NOT EXISTS outbox_delivery (
    op_id        UUID NOT NULL REFERENCES outbox (op_id),
    target_node  TEXT NOT NULL,
    delivered_at TIMESTAMPTZ,
    attempts     INT NOT NULL DEFAULT 0,
    last_error   TEXT,
    PRIMARY KEY (op_id, target_node)
);

CREATE INDEX IF NOT EXISTS outbox_delivery_pending
    ON outbox_delivery (target_node) WHERE delivered_at IS NULL;

-- Prijaté operácie (zoznam už spracovaných op_id = idempotencia).
CREATE TABLE IF NOT EXISTS inbox (
    op_id       UUID PRIMARY KEY,
    source_node TEXT NOT NULL,
    op_type     TEXT NOT NULL,
    ticket_id   UUID NOT NULL,
    applied     BOOLEAN NOT NULL,                 -- false = ignorovaná (staršia verzia)
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
