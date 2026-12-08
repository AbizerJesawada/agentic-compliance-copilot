# Retrieval hardening

## Retrieval behavior

- Dense retrieval and a persisted SQLite FTS5 index independently retrieve up to 512 candidates each. Hybrid scoring fuses their union, not just a re-ranked dense shortlist. Lexical-only candidates receive no synthetic semantic rank. BM25 and lexical coverage ranks include only actual matches.
- FTS5 uses Porter/unicode61 tokenization. User queries become at most 64 individually quoted tokens joined by OR; raw FTS operators are never interpolated. Result count is SQL-bounded.
- Default searches include only registry documents with `status=indexed`, a chunk path, and no `superseded_by`. An uploaded/failed newer version does not silently expose its superseded predecessor. Unknown/unregistered sources fail closed.
- `search(..., include_history=True)`, `hybrid_search(..., include_history=True)`, `search_similar_chunks(..., include_history=True)`, and `search_lexical_chunks(..., include_history=True)` additionally permit indexed superseded versions. Historical mode does not make failed uploads searchable. No HTTP history option is introduced here.
- Registry identity determines `document_id`, `document_version`, and `document_name`. `source_type=document` is a neutral provenance category, not a claim that a filename denotes a policy, primary record, or summary. Registry enrichment explicitly forces `provenance_verified=False`, overriding arbitrary legacy vector flags. No administrator provenance-classification workflow is shipped, so real uploaded documents cannot self-assert evidence authority. Explicit indexed document IDs/version metadata must agree with the eligible registry record; filenames are not evidence of version or source authority.

## Persistence and compatibility

`CHROMA_DIR/retrieval.sqlite3` is owned by the vector-store service (FTS5 table `chunk_fts` and bootstrap marker); no core migrations changed. Both collection cache and FTS location follow a patched `CHROMA_DIR`; registry uses the existing patchable workspace database path.

On first indexing/deletion or an eligible search, an older dense-only collection is paginated once in batches of 256, imported into FTS, and its source-path metadata normalized for dense prefilters. Subsequent requests read registry metadata and bounded candidate text only, never entire source/chunk corpora. Legacy relative paths resolve against the backend process working directory; moving an installation's data to a different location still requires reindexing those moved paths. Searchable files with identical basenames remain distinct.

Indexing replaces passages by source/chunk-file aliases before upsert, so shorter and empty reindexes clear old passages. The shared `SQLiteIndexLock` coordinates search, bootstrap, indexing, and deletion across API/worker processes using a dedicated `CHROMA_DIR/index-write-lock.sqlite3` SQLite `BEGIN IMMEDIATE` reservation. A thread-local nesting counter and `RLock` make same-thread nested entry reentrant. Only the outermost entry opens a connection; it rolls back/closes on exit, and the OS releases reservations after process crashes. SQLite busy waits and local-thread waits are bounded to at most 30 seconds each; contention surfaces as a retryable operation failure rather than overlapping writes. The lease database is separate from registry and FTS transactions, and its directory follows patched `CHROMA_DIR` on each outer entry. Lexical entries are invalidated before dense replacement and written only after a successful upsert. Delete removes both indexes, including legacy source/chunk-file aliases. These are separate stores, not a distributed atomic transaction: a process crash or dense partial failure can require retry/reindex. API/worker index operations use the shared SQLite lease, so no additional external writer serialization is required for these service entry points. Direct collection writes outside the service lock are unsupported. Registry read-time validation remains authoritative.

## Repair

If the whole lexical database is lost, the missing bootstrap marker automatically causes a new one-time import on the next eligible search. If only FTS rows/table content is lost while the marker remains, explicitly rebuild from dense text/metadata; the helper acquires the same cross-process index lease:

```powershell
$env:HF_HUB_OFFLINE='1'; $env:TRANSFORMERS_OFFLINE='1'
# Run from backend, with the production COMPLIANCE_DATA_DIR configured.
python -B -c "from app.services.vector_store import rebuild_lexical_index; print(rebuild_lexical_index())"
```

`rebuild_lexical_index()` clears the FTS rows and bootstrap marker together and paginates the dense collection again. It does not change registry version/status eligibility. Dense retrieval exceptions propagate; there is no silently successful lexical-only fallback.

## Endpoint integration

Existing signatures remain compatible:

- `index_chunks_file(chunks_path, *, document=None)` optionally accepts the trusted registry document dict. Recovery/reindex callers can pass `document=document` to persist identity immediately; existing upload-before-registration flows work because reads resolve legacy source metadata against the registry.
- `remove_document_chunks(source, chunk_files)` already removes dense and lexical passages; no second lexical-delete call is necessary.
- Keep upload/register/recovery/delete operations under `INDEX_WRITE_LOCK` as existing endpoints do. Do not mark recovery successful before indexing succeeds.
- `retrieval_documents(include_history=False)` is the registry metadata eligibility helper. It does not read source files.

## Tests

[test_retrieval_hardening.py](<backend/tests/test_retrieval_hardening.py>) uses real SQLite registry/FTS with a deterministic dense stub that deliberately misses rare lexical terms, plus actual Chroma with offline supplied embeddings. Its 17 passing tests prove lexical-only retrieval survives a dense miss (including chunk 600 outside a one-candidate dense shortlist), superseded filtering applies to both paths, explicit history restores historical versions, failed-current-upload defaults fail closed, shorter/empty reindexes remove stale passages, bootstrap runs once, explicit FTS repair works, deletion clears both stores, unverified vector authority is neutralized, same-upload registration is idempotent, superseded reindex cannot recover an old version, and unknown/stale explicit identities are excluded before the lexical limit. Additional lock tests prove independent lock-object contention, nesting/exception cleanup, dynamic directory resolution, actual child-process exclusion, and immediate reacquisition after a child calls `os._exit` while holding its reservation (without normal cleanup). Child processes use no captured pipes. Dense exceptions propagate. Existing workspace integration tests also pass (16/16). Runs offline with the existing backend virtualenv and `python -B`.
