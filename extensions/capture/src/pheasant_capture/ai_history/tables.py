from __future__ import annotations

_OWNED = (
    "principal TEXT NOT NULL, source_id TEXT NOT NULL DEFAULT '__ai_history__', private_owner TEXT"
)

STATEMENTS = tuple(
    text.replace("{owned}", _OWNED).strip()
    for text in (
        "CREATE SEQUENCE IF NOT EXISTS ai_history_seq",
        """CREATE TABLE IF NOT EXISTS ai_channels (
          channel_id TEXT PRIMARY KEY, {owned},
          name TEXT NOT NULL, name_set_by TEXT NOT NULL DEFAULT 'product',
          aliases_json TEXT NOT NULL DEFAULT '[]', revision BIGINT NOT NULL DEFAULT 1,
          joined_into TEXT, created_at DOUBLE PRECISION NOT NULL,
          updated_at DOUBLE PRECISION NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS idx_ai_channels_principal ON ai_channels(principal, name)",
        """CREATE TABLE IF NOT EXISTS ai_groups (
          group_id TEXT PRIMARY KEY, {owned},
          product TEXT NOT NULL, kind TEXT NOT NULL, native_id TEXT NOT NULL,
          name TEXT NOT NULL, channel_id TEXT NOT NULL,
          instructions TEXT, instructions_name TEXT,
          guessed BIGINT NOT NULL DEFAULT 0,
          created_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS idx_ai_groups_channel ON ai_groups(channel_id)",
        "CREATE INDEX IF NOT EXISTS idx_ai_groups_principal ON ai_groups(principal, product)",
        """CREATE TABLE IF NOT EXISTS ai_conversations (
          conversation_id TEXT PRIMARY KEY, {owned},
          product TEXT NOT NULL, native_id TEXT NOT NULL, group_id TEXT NOT NULL,
          channel_id TEXT, parent_id TEXT, branch_of TEXT,
          title TEXT NOT NULL DEFAULT '', title_set_by TEXT NOT NULL DEFAULT 'words',
          aliases_json TEXT NOT NULL DEFAULT '[]', guessed BIGINT NOT NULL DEFAULT 0,
          routes_json TEXT NOT NULL DEFAULT '[]', revision BIGINT NOT NULL DEFAULT 1,
          exchanges BIGINT NOT NULL DEFAULT 0, turns BIGINT NOT NULL DEFAULT 0,
          started_at DOUBLE PRECISION NOT NULL, last_at DOUBLE PRECISION NOT NULL,
          topics_at BIGINT NOT NULL DEFAULT 0,
          held_until DOUBLE PRECISION, held_reason TEXT)""",
        "CREATE INDEX IF NOT EXISTS idx_ai_conversations_principal"
        " ON ai_conversations(principal, last_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_ai_conversations_group ON ai_conversations(group_id)",
        "CREATE INDEX IF NOT EXISTS idx_ai_conversations_native"
        " ON ai_conversations(principal, product, native_id)",
        "CREATE INDEX IF NOT EXISTS idx_ai_conversations_held ON ai_conversations(held_until)"
        " WHERE held_until IS NOT NULL",
        """CREATE TABLE IF NOT EXISTS ai_sessions (
          session_id TEXT PRIMARY KEY, {owned},
          conversation_id TEXT NOT NULL, number BIGINT NOT NULL,
          started_at DOUBLE PRECISION NOT NULL, ended_at DOUBLE PRECISION NOT NULL,
          reported BIGINT NOT NULL DEFAULT 0)""",
        "CREATE INDEX IF NOT EXISTS idx_ai_sessions_conversation"
        " ON ai_sessions(conversation_id, started_at)",
        "CREATE INDEX IF NOT EXISTS idx_ai_sessions_principal"
        " ON ai_sessions(principal, started_at DESC, session_id DESC)",
        """CREATE TABLE IF NOT EXISTS ai_turns (
          turn_id TEXT PRIMARY KEY, {owned},
          conversation_id TEXT NOT NULL, session_id TEXT NOT NULL,
          exchange BIGINT NOT NULL, exchange_key TEXT NOT NULL, seq BIGINT NOT NULL,
          product TEXT NOT NULL, native_id TEXT NOT NULL DEFAULT '', voice TEXT NOT NULL,
          model TEXT, speaker TEXT, at DOUBLE PRECISION NOT NULL, text TEXT NOT NULL,
          match_hash TEXT NOT NULL, masked_json TEXT NOT NULL DEFAULT '[]',
          route TEXT NOT NULL, reader TEXT NOT NULL, schema TEXT NOT NULL,
          seen_json TEXT NOT NULL DEFAULT '[]', aside BIGINT NOT NULL DEFAULT 0,
          used BIGINT NOT NULL DEFAULT 0,
          artifact_id TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS idx_ai_turns_time"
        " ON ai_turns(principal, at DESC, turn_id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_ai_turns_conversation"
        " ON ai_turns(conversation_id, at DESC, turn_id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_ai_turns_exchange"
        " ON ai_turns(conversation_id, exchange_key)",
        "CREATE INDEX IF NOT EXISTS idx_ai_turns_seq ON ai_turns(source_id, seq)",
        "CREATE INDEX IF NOT EXISTS idx_ai_turns_match ON ai_turns(principal, match_hash)",
        "CREATE INDEX IF NOT EXISTS idx_ai_turns_artifact ON ai_turns(artifact_id)",
        """CREATE TABLE IF NOT EXISTS ai_turn_marks (
          turn_id TEXT PRIMARY KEY, {owned}, mark TEXT NOT NULL,
          record_id TEXT, at DOUBLE PRECISION NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS ai_tool_calls (
          call_id TEXT PRIMARY KEY, {owned},
          conversation_id TEXT NOT NULL, exchange_key TEXT NOT NULL,
          name TEXT NOT NULL, target TEXT NOT NULL DEFAULT '', ok BIGINT,
          at DOUBLE PRECISION NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS idx_ai_tool_calls_conversation"
        " ON ai_tool_calls(conversation_id, exchange_key, at)",
        """CREATE TABLE IF NOT EXISTS ai_refs (
          conversation_id TEXT NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL, {owned},
          times BIGINT NOT NULL DEFAULT 1, last_at DOUBLE PRECISION NOT NULL,
          PRIMARY KEY (conversation_id, kind, value))""",
        "CREATE INDEX IF NOT EXISTS idx_ai_refs_principal ON ai_refs(principal, kind, value)",
        """CREATE TABLE IF NOT EXISTS ai_topics (
          topic_id TEXT PRIMARY KEY, {owned},
          name TEXT NOT NULL, name_set_by TEXT NOT NULL DEFAULT 'pheasant',
          aliases_json TEXT NOT NULL DEFAULT '[]', state TEXT NOT NULL DEFAULT 'suggested',
          words_json TEXT NOT NULL DEFAULT '[]', vector_json TEXT, vector_model TEXT,
          revision BIGINT NOT NULL DEFAULT 1, joined_into TEXT,
          created_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS idx_ai_topics_principal ON ai_topics(principal, name)",
        """CREATE TABLE IF NOT EXISTS ai_topic_spans (
          span_id TEXT PRIMARY KEY, {owned},
          conversation_id TEXT NOT NULL, topic_id TEXT NOT NULL,
          first_exchange BIGINT NOT NULL, last_exchange BIGINT NOT NULL,
          set_by TEXT NOT NULL DEFAULT 'pheasant')""",
        "CREATE INDEX IF NOT EXISTS idx_ai_topic_spans_conversation"
        " ON ai_topic_spans(conversation_id, first_exchange)",
        "CREATE INDEX IF NOT EXISTS idx_ai_topic_spans_topic ON ai_topic_spans(topic_id)",
        """CREATE TABLE IF NOT EXISTS ai_changes (
          change_id TEXT PRIMARY KEY, {owned}, seq BIGINT NOT NULL,
          at DOUBLE PRECISION NOT NULL, action TEXT NOT NULL, object TEXT NOT NULL,
          object_id TEXT NOT NULL, conversation_id TEXT, channel_id TEXT,
          made_by TEXT NOT NULL, before_json TEXT NOT NULL DEFAULT '{}',
          after_json TEXT NOT NULL DEFAULT '{}', undone_by TEXT)""",
        "CREATE INDEX IF NOT EXISTS idx_ai_changes_seq ON ai_changes(principal, seq)",
        "CREATE INDEX IF NOT EXISTS idx_ai_changes_time"
        " ON ai_changes(principal, at DESC, change_id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_ai_turns_owner_seq ON ai_turns(principal, seq)",
        """CREATE TABLE IF NOT EXISTS ai_forgotten (
          principal TEXT NOT NULL, kind TEXT NOT NULL, digest TEXT NOT NULL,
          source_id TEXT NOT NULL DEFAULT '__ai_history__', private_owner TEXT,
          batch TEXT NOT NULL, at DOUBLE PRECISION NOT NULL,
          PRIMARY KEY (principal, kind, digest))""",
        """CREATE TABLE IF NOT EXISTS ai_products (
          principal TEXT NOT NULL, product TEXT NOT NULL,
          source_id TEXT NOT NULL DEFAULT '__ai_history__', private_owner TEXT,
          route TEXT, reader TEXT, newest_at DOUBLE PRECISION, received_at DOUBLE PRECISION,
          used_at DOUBLE PRECISION, unknown_json TEXT NOT NULL DEFAULT '{}',
          PRIMARY KEY (principal, product))""",
        """CREATE TABLE IF NOT EXISTS ai_imports (
          import_id TEXT PRIMARY KEY, {owned}, product TEXT NOT NULL, reader TEXT NOT NULL,
          state TEXT NOT NULL, digest TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
          complete BIGINT NOT NULL DEFAULT 1, counts_json TEXT NOT NULL DEFAULT '{}',
          payload BYTEA, created_at DOUBLE PRECISION NOT NULL,
          finished_at DOUBLE PRECISION)""",
        "CREATE INDEX IF NOT EXISTS idx_ai_imports_principal ON ai_imports(principal, created_at)",
    )
)

PRIVATE = {
    name: "source_id"
    for name in (
        "ai_channels",
        "ai_groups",
        "ai_conversations",
        "ai_sessions",
        "ai_turns",
        "ai_turn_marks",
        "ai_tool_calls",
        "ai_refs",
        "ai_topics",
        "ai_topic_spans",
        "ai_changes",
        "ai_forgotten",
        "ai_products",
        "ai_imports",
    )
}
