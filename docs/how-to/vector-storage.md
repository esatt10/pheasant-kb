# Vector storage: smaller in memory, cheaper on disk

Three settings cut what a region pays to hold its vectors. Each is off by
default and can be turned back off; none changes what a search returns except
where it says so.

## Search a pooled knowledge base's own vectors

Nothing to set. A search scoped to sources (a pooled knowledge base, a
`source_name`, `exclude_sources`) filters before the top-k: on disk through a
bitmap index on `source_id` the indexer keeps at the end of a sync, and in a
resident table through a per-source mask. Before this, a pooled knowledge base
of 200 passages in a region of 60,000 got whatever of its passages survived a
region-wide top-k, which was often none.

## Hold int8 in memory

```yaml
search:
  vector_store:
    resident: true
    resident_dtype: int8     # float32 by default
    resident_rescore: 4
```

The resident table keeps one byte per dimension and a scale per vector, under a
third of `float32`'s bytes (4 bytes x dimensions per vector). It picks
`k x resident_rescore` candidates by the int8 product and re-ranks them on the
`float32` vectors read from disk, so the order returned is `float32`'s; a result
that int8 ranked below the candidate cut is the only thing that can differ.

## Keep the table in Blob storage

```yaml
search:
  vector_store:
    uri: az://pheasant-vectors/prd    # each table is <uri>/<kb_id>
```

LanceDB reads object storage directly, so the table no longer needs a file share
beside Postgres. No secret goes in the config. `deploy/terraform/azure-storage`
makes a private container that only a managed identity can reach, and its
`container_env` output is the environment each tier needs
(`PHEASANT_LANCE_AZURE_STORAGE_ACCOUNT_NAME`, the identity's client id). On
Container Apps the identity endpoint is picked up from `IDENTITY_ENDPOINT`. Any
other LanceDB option can be set as `PHEASANT_LANCE_<OPTION>`.

Moving an existing region is the owner's step:

1. Apply `deploy/terraform/azure-storage` and attach its identity to the api,
   indexer and graph apps.
2. Stop the indexer, then copy `<path>/<kb_id>/` to `<uri>/<kb_id>/`
   (`azcopy copy '<path>/<kb_id>' 'https://<account>.blob.core.windows.net/pheasant-vectors/prd/' --recursive`).
3. Set `search.vector_store.uri` and restart every tier.
4. Check `GET /knowledge-bases/overview` reports the same passages and vector
   bytes, and that a search returns what it did.

Rolling back is unsetting `uri` and restarting; the file-share copy is untouched
until you delete it.

## Postgres

Two savings happen on their own and one is a setting:

- **Embeddings reused.** A passage whose text is already stored copies that
  vector instead of calling the model (`search.embeddings.reuse_vectors`, on).
  A copied repository reused 347 of 347 vectors in testing.
- **Compressed long text.** New long values in the content tables are stored
  with lz4 rather than pglz, once per region at start. Existing rows keep
  their compression until rewritten.
- **The tsvector index.** Under `pg_textsearch`,
  `storage.keep_tsvector_index: false` drops the GIN index the BM25 arm does
  not use (46% of `chunks_fts`'s bytes on the repository's docs).

Azure Database for PostgreSQL Flexible Server does not offer pg_textsearch
(Microsoft said in February 2026 it is not on its roadmap; it is in the Azure
HorizonDB preview). On Flexible Server set `storage.lexical_index: tsvector`
and keep the GIN, or keep running `deploy/postgres` on a managed disk with a
larger `shared_buffers`.
