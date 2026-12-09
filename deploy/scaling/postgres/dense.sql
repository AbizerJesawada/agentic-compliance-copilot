-- Dense vector schema for the multi-replica branch. Apply after core.sql on a
-- Postgres image with the pgvector extension (pgvector/pgvector:pg17).
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS chunk_embeddings (
    chunk_id TEXT PRIMARY KEY,
    embedding vector(384) NOT NULL
);
CREATE INDEX IF NOT EXISTS chunk_embeddings_hnsw
    ON chunk_embeddings USING hnsw (embedding vector_cosine_ops);
