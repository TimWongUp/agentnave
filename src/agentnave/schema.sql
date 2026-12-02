-- The conversation database (ADR-0026): Python creates it, the tray reads and cleans it.
-- Used for new databases and the one-time v1 migration. Future schema changes need a version.
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('show', 'task')),
    title TEXT NOT NULL,
    created TEXT NOT NULL,
    host TEXT,
    host_source TEXT NOT NULL,
    manager_session TEXT,
    cwd TEXT,
    review INTEGER NOT NULL,
    isolated INTEGER NOT NULL,
    seats TEXT NOT NULL,
    sessions TEXT NOT NULL,
    rev INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS conversations_manager ON conversations (manager_session);
CREATE TABLE IF NOT EXISTS entries (
    conversation_id TEXT NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (conversation_id, position)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS rounds (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
    number INTEGER NOT NULL,
    body TEXT NOT NULL,
    UNIQUE (conversation_id, number)
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    provider TEXT NOT NULL,
    session_id TEXT,
    status TEXT NOT NULL,
    body TEXT NOT NULL,
    UNIQUE (conversation_id, position)
);
CREATE INDEX IF NOT EXISTS tasks_session ON tasks (provider, session_id);
CREATE TABLE IF NOT EXISTS views (
    conversation_id TEXT PRIMARY KEY REFERENCES conversations (id) ON DELETE CASCADE,
    rev INTEGER NOT NULL,
    written_ms INTEGER NOT NULL,
    body TEXT NOT NULL
);
-- Boss handover (ADR-0033): which boss writes each workspace (conversations.manager_session)
-- now. A workspace without a row belongs to the boss that created it.
CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    owner_host TEXT,
    owner_file TEXT,
    pending INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    released TEXT,
    previous_host TEXT,
    previous_file TEXT,
    title TEXT,
    cwd TEXT,
    origin TEXT,
    owner_account TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS workspaces_owner ON workspaces (owner);
-- A boss that passed on a workspace it had taken over: it stays refused, as the creator is by
-- its own row, until it takes a workspace over again.
CREATE TABLE IF NOT EXISTS former_bosses (
    boss TEXT PRIMARY KEY,
    workspace TEXT NOT NULL
);
-- Handover links between independent workspaces (ADR-0099).
CREATE TABLE IF NOT EXISTS workspace_links (
    source_workspace TEXT NOT NULL,
    target_boss TEXT NOT NULL,
    target_workspace TEXT,
    target_host TEXT,
    claimed_at TEXT NOT NULL,
    PRIMARY KEY (source_workspace, target_boss)
);
CREATE INDEX IF NOT EXISTS workspace_links_target_boss ON workspace_links (target_boss);
CREATE INDEX IF NOT EXISTS workspace_links_target_workspace ON workspace_links (target_workspace);
CREATE TABLE IF NOT EXISTS message_sections (
    conversation_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    content_sha TEXT NOT NULL,
    head_source TEXT NOT NULL CHECK (head_source IN ('author', 'derived')),
    card_json TEXT NOT NULL,
    sections_json TEXT NOT NULL,
    total_chars INTEGER NOT NULL,
    total_lines INTEGER NOT NULL,
    capture_incomplete INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (conversation_id, message_id),
    FOREIGN KEY (conversation_id) REFERENCES conversations (id) ON DELETE CASCADE
) WITHOUT ROWID;
