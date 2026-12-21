-- Durable scan runs, findings, and published GitHub artifacts.
-- Uses text account/repository ids matching the scan job payload (Auth0 / API),
-- and change_fingerprint instead of a change_record FK until that catalog is fully wired.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS repo_scan (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id              uuid,
    account_id          text NOT NULL,
    repository_id       text NOT NULL,
    provider            text NOT NULL,
    commit_sha          text NOT NULL,
    trigger             text NOT NULL,
    status              text NOT NULL DEFAULT 'queued',
    changes_considered  integer NOT NULL DEFAULT 0,
    files_parsed        integer NOT NULL DEFAULT 0,
    findings_count      integer NOT NULL DEFAULT 0,
    skipped_reason      text,
    findings_path       text,
    started_at          timestamptz NOT NULL DEFAULT now(),
    finished_at         timestamptz,
    error               text,
    CONSTRAINT repo_scan_status_ck CHECK (status IN (
        'queued', 'running', 'succeeded', 'failed', 'skipped_no_dependency'
    )),
    CONSTRAINT repo_scan_trigger_ck CHECK (trigger IN (
        'scheduled', 'new_change', 'push', 'manual'
    ))
);

CREATE INDEX IF NOT EXISTS repo_scan_repo_ix
    ON repo_scan (repository_id, started_at DESC);
CREATE INDEX IF NOT EXISTS repo_scan_account_ix
    ON repo_scan (account_id, started_at DESC);
CREATE INDEX IF NOT EXISTS repo_scan_job_ix
    ON repo_scan (job_id);

CREATE TABLE IF NOT EXISTS finding (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    scan_id             uuid NOT NULL REFERENCES repo_scan(id) ON DELETE CASCADE,
    account_id          text NOT NULL,
    repository_id       text NOT NULL,
    change_fingerprint  text NOT NULL,
    -- location
    file_path           text NOT NULL,
    start_line          integer NOT NULL,
    end_line            integer NOT NULL,
    start_byte          integer,
    end_byte            integer,
    -- what matched
    match_kind          text NOT NULL,
    symbol_ref          text,
    snippet             text,
    anchor_hash         text NOT NULL,
    change_type         text NOT NULL,
    severity            text NOT NULL,
    surface_ref         text NOT NULL,
    detail              text NOT NULL DEFAULT '',
    renamed_to          text,
    -- scoring
    confidence          numeric(6,4) NOT NULL,
    score_factors       jsonb NOT NULL DEFAULT '{}'::jsonb,
    decided_action      text,
    decision_reason     text,
    status              text NOT NULL DEFAULT 'open',
    fingerprint         text NOT NULL,
    first_seen_at       timestamptz NOT NULL DEFAULT now(),
    last_seen_at        timestamptz NOT NULL DEFAULT now(),
    resolved_at         timestamptz,
    CONSTRAINT finding_match_kind_ck CHECK (match_kind IN (
        'operation_call', 'param_keyword', 'param_dict_key', 'response_attribute',
        'response_subscript', 'string_literal', 'raw_http_path', 'version_pin', 'text_only'
    )),
    CONSTRAINT finding_status_ck CHECK (status IN (
        'open', 'fixed', 'dismissed', 'snoozed', 'stale', 'false_positive'
    )),
    CONSTRAINT finding_action_ck CHECK (
        decided_action IS NULL OR decided_action IN (
            'off', 'alert_only', 'issue_with_diff', 'pr_draft', 'pr_ready'
        )
    ),
    CONSTRAINT finding_fp_uq UNIQUE (fingerprint)
);

CREATE INDEX IF NOT EXISTS finding_repo_status_ix
    ON finding (repository_id, status, confidence DESC);
CREATE INDEX IF NOT EXISTS finding_scan_ix
    ON finding (scan_id);
CREATE INDEX IF NOT EXISTS finding_account_ix
    ON finding (account_id, status);
CREATE INDEX IF NOT EXISTS finding_change_ix
    ON finding (change_fingerprint);

CREATE TABLE IF NOT EXISTS published_artifact (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    finding_id          uuid NOT NULL REFERENCES finding(id) ON DELETE CASCADE,
    repository_id       text NOT NULL,
    change_fingerprint  text NOT NULL,
    github_repository   text NOT NULL,
    kind                text NOT NULL,
    external_number     integer,
    external_url        text,
    branch_name         text,
    state               text NOT NULL DEFAULT 'open',
    is_draft            boolean NOT NULL DEFAULT false,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT published_artifact_kind_ck CHECK (kind IN ('pull_request', 'issue')),
    CONSTRAINT published_artifact_state_ck CHECK (state IN (
        'open', 'merged', 'closed', 'draft'
    )),
    CONSTRAINT published_artifact_uq UNIQUE (repository_id, change_fingerprint, kind)
);

CREATE INDEX IF NOT EXISTS published_artifact_finding_ix
    ON published_artifact (finding_id);
CREATE INDEX IF NOT EXISTS published_artifact_state_ix
    ON published_artifact (state, updated_at DESC);
