mock_provider "azurerm" {
  mock_resource "azurerm_storage_account" {
    defaults = {
      id = "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/rg-test/providers/Microsoft.Storage/storageAccounts/stpheasanttest"
    }
  }
  mock_resource "azurerm_storage_container" {
    defaults = {
      id = "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/rg-test/providers/Microsoft.Storage/storageAccounts/stpheasanttest/blobServices/default/containers/pheasant-vectors"
    }
  }
  mock_resource "azurerm_user_assigned_identity" {
    defaults = {
      principal_id = "22222222-2222-4222-8222-222222222222"
      client_id    = "33333333-3333-4333-8333-333333333333"
    }
  }
}

variables {
  storage_account_name = "stpheasanttest"
  location             = "westus3"
  resource_group_name  = "rg-test"
}

run "identity_only_blob" {
  command = apply
  assert {
    condition     = !azurerm_storage_account.vectors.shared_access_key_enabled && !azurerm_storage_account.vectors.allow_nested_items_to_be_public && azurerm_storage_account.vectors.min_tls_version == "TLS1_2"
    error_message = "Vectors are reached only through the managed identity: no shared keys, nothing public."
  }
  assert {
    condition     = azurerm_storage_container.vectors.container_access_type == "private"
    error_message = "The vector container must be private."
  }
  assert {
    condition     = azurerm_role_assignment.vectors.scope == azurerm_storage_container.vectors.id && azurerm_role_assignment.vectors.role_definition_name == "Storage Blob Data Contributor"
    error_message = "Grant the identity data access on the one container, not the account."
  }
  assert {
    condition     = output.vector_uri == "az://pheasant-vectors/prd"
    error_message = "search.vector_store.uri is az://<container>/<prefix>."
  }
  assert {
    condition     = output.container_env.PHEASANT_LANCE_AZURE_CLIENT_ID == "33333333-3333-4333-8333-333333333333" && output.container_env.PHEASANT_LANCE_AZURE_STORAGE_ACCOUNT_NAME == "stpheasanttest"
    error_message = "The apps' environment names the account and the identity, and holds no secret."
  }
}

run "rejects_bad_name" {
  command = plan
  variables {
    storage_account_name = "Bad_Name"
  }
  expect_failures = [var.storage_account_name]
}

run "a_scope_and_container_per_workspace" {
  command = apply
  variables {
    workspaces = ["acme", "globex-industries"]
  }
  assert {
    condition     = length(azurerm_storage_encryption_scope.workspace) == 2 && alltrue([for s in azurerm_storage_encryption_scope.workspace : s.source == "Microsoft.Storage" && s.infrastructure_encryption_required])
    error_message = "Each workspace gets its own Microsoft-managed encryption scope."
  }
  assert {
    condition     = alltrue([for id, c in azurerm_storage_container.workspace : c.default_encryption_scope == azurerm_storage_encryption_scope.workspace[id].name && !c.encryption_scope_override_enabled && c.container_access_type == "private"])
    error_message = "A workspace's container encrypts every blob with its scope and refuses another."
  }
  assert {
    condition     = alltrue([for id, r in azurerm_role_assignment.workspace : r.scope == azurerm_storage_container.workspace[id].id])
    error_message = "The identity's data role is granted per workspace container."
  }
  assert {
    condition     = can(regex("^ws[a-z0-9]{3,61}$", output.workspace_storage["globex-industries"].encryption_scope)) && can(regex("^ws-[a-z0-9-]{3,60}$", output.workspace_storage["acme"].container))
    error_message = "Scope and container names stay within Azure's naming rules."
  }
  assert {
    condition     = azurerm_storage_container.vectors.name == "pheasant-vectors" && output.vector_uri == "az://pheasant-vectors/prd"
    error_message = "The shared container is unchanged."
  }
}

run "no_workspaces_adds_nothing" {
  command = plan
  assert {
    condition     = length(azurerm_storage_encryption_scope.workspace) == 0 && length(azurerm_storage_container.workspace) == 0
    error_message = "A region with no workspaces listed creates no scopes or containers."
  }
}

run "rejects_bad_workspace_id" {
  command = plan
  variables {
    workspaces = ["Bad_Id"]
  }
  expect_failures = [var.workspaces]
}
