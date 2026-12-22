POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS graph_nodes_fts (
  node_id TEXT PRIMARY KEY,
  source_id TEXT,
  body TEXT,
  search_vector tsvector GENERATED ALWAYS AS (
    to_tsvector('simple', coalesce(body, ''))
  ) STORED
);
CREATE INDEX IF NOT EXISTS idx_graph_nodes_fts_vector
  ON graph_nodes_fts USING GIN (search_vector);
CREATE INDEX IF NOT EXISTS idx_graph_nodes_fts_source ON graph_nodes_fts(source_id);
"""

NODE_INDEXES = (
    "graph_nodes_fts",
    "idx_graph_nodes_fts_vector",
    "idx_graph_nodes_fts_source",
)
