-- One Vinted session, one program: the API only queues jobs here, the single worker process runs them.
CREATE TABLE jobs (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind        text        NOT NULL,
    params      jsonb       NOT NULL DEFAULT '{}'::jsonb,
    status      text        NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed')),
    result      jsonb,
    created_at  timestamptz NOT NULL DEFAULT now(),
    started_at  timestamptz,
    finished_at timestamptz
);
CREATE INDEX jobs_queue_idx ON jobs (status, id);

-- Last time each scheduled task ran, so a restart does not rerun everything at once.
CREATE TABLE schedule_state (
    task    text        PRIMARY KEY,
    last_at timestamptz NOT NULL
);
