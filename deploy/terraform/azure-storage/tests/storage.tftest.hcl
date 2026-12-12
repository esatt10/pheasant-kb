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
