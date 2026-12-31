"""Global cross-episode knowledge (V0.4, ADR-034): a deterministic SQLite index over the episodes' knowledge records,
with an explicit role per record, lexical retrieval (FTS5 when available) and evidence-linked relationship
candidates. Nothing here calls a model or decides semantic equivalence."""
