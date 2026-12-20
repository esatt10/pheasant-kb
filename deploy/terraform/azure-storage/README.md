# Azure Blob for vector tables

This module adds a private Blob container for pheasant's LanceDB vector tables,
a user-assigned managed identity, and a **Storage Blob Data Contributor** role
on that one container. Shared keys are off, so the identity is the only way in:
no account key is generated, kept in state or copied into an app.

```hcl
module "vectors" {
  source               = "./azure-storage"
  storage_account_name = "stpheasantvectors"
  location             = azurerm_resource_group.pheasant.location
  resource_group_name  = azurerm_resource_group.pheasant.name
  prefix               = "prd"
}
```

Then, on every tier that reads or writes vectors (api, indexer, graph):

1. Attach `module.vectors.identity_id` as a user-assigned identity.
2. Add `module.vectors.container_env` to the app's environment (account name
   and the identity's client id; nothing secret).
3. Set `search.vector_store.uri` to `module.vectors.vector_uri`
   (`az://pheasant-vectors/prd`); each knowledge base's table is
   `<uri>/<kb_id>`.

Applying this module creates storage and changes nothing that runs. Moving an
existing region's vectors from its file share is the owner's step and is in
`docs/how-to/vector-storage.md`: copy the table folder, point the config at
the URI, restart, and check `GET /knowledge-bases/overview` reports the same
chunk count. Rolling back is unsetting `uri`; the file-share copy is untouched.

## Company workspaces

`workspaces` lists [company workspace](../../../docs/how-to/workspaces.md)
ids. Each gets its own encryption scope (Microsoft-managed key, with
infrastructure encryption) and a private container whose default scope is
that one and which refuses any other, with the identity's data role on that
container alone. `workspace_storage` names each one's container, scope and
table URI. Listing none (the default) creates nothing, and the shared
container above is unchanged either way.

This step provisions the storage only. The vector store still writes every
knowledge base's table under `vector_uri`; pointing a workspace's tables at
its own container is a later change in the application.

## Check without applying

```bash
terraform fmt -check -recursive
terraform init -backend=false
terraform validate
terraform test          # mock provider, no Azure credentials
```

A `terraform plan` against a real subscription needs `az login` and a backend;
it creates nothing, and `apply` is the owner's decision.
