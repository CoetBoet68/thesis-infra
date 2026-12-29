CREATE TABLE IF NOT EXISTS bert_training (
    id bigserial PRIMARY KEY, text text NOT NULL, label text NOT NULL,
    source text NOT NULL, date_added timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS mapper_training (
    id bigserial PRIMARY KEY, ref_date timestamptz NOT NULL, intent text NOT NULL,
    prompt text NOT NULL, target jsonb NOT NULL, source text NOT NULL, date_added timestamptz NOT NULL
);
