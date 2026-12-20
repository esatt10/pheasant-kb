terraform {
  required_version = ">= 1.11.0"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = ">= 5.12.0" }
  }
}

variable "storage_account_name" {
  type        = string
  description = "Globally unique, 3-24 lower-case letters and digits."
  validation {
    condition     = can(regex("^[a-z0-9]{3,24}$", var.storage_account_name))
    error_message = "A storage account name is 3-24 lower-case letters and digits."
  }
}
variable "location" { type = string }
variable "resource_group_name" { type = string }
variable "container_name" {
  type    = string
  default = "pheasant-vectors"
}
variable "prefix" {
  type        = string
  default     = "prd"
  description = "Folder under the container; each knowledge base's table is <prefix>/<kb_id>."
}
variable "identity_name" {
  type    = string
  default = "id-pheasant-vectors"
}
variable "replication_type" {
  type    = string
  default = "ZRS"
}
variable "workspaces" {
  type        = set(string)
  default     = []
  description = "Company workspace ids. Each gets its own encryption scope and a container whose blobs it encrypts."
  validation {
    condition     = alltrue([for id in var.workspaces : can(regex("^[a-z0-9][a-z0-9-]{1,62}$", id))])
    error_message = "A workspace id is 2-63 lower-case letters, digits and hyphens, starting with a letter or digit."
  }
}
variable "tags" {
  type    = map(string)
  default = {}
}

# Blob for LanceDB tables. Shared keys are off: the only way in is the
# user-assigned identity below, so no secret is generated, stored in state or
# copied into a container app.
resource "azurerm_storage_account" "vectors" {
  name                            = var.storage_account_name
  location                        = var.location
  resource_group_name             = var.resource_group_name
  account_kind                    = "StorageV2"
  account_tier                    = "Standard"
  account_replication_type        = var.replication_type
  access_tier                     = "Hot"
  https_traffic_only_enabled      = true
  min_tls_version                 = "TLS1_2"
  shared_access_key_enabled       = false
  allow_nested_items_to_be_public = false
  default_to_oauth_authentication = true
  tags                            = var.tags

  blob_properties {
    versioning_enabled = false
    delete_retention_policy { days = 7 }
    container_delete_retention_policy { days = 7 }
  }
}

resource "azurerm_storage_container" "vectors" {
  name                  = var.container_name
  storage_account_id    = azurerm_storage_account.vectors.id
  container_access_type = "private"
}

resource "azurerm_user_assigned_identity" "vectors" {
  name                = var.identity_name
  location            = var.location
  resource_group_name = var.resource_group_name
  tags                = var.tags
}

# Scoped to the one container, not the account.
resource "azurerm_role_assignment" "vectors" {
  scope                = azurerm_storage_container.vectors.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.vectors.principal_id
  principal_type       = "ServicePrincipal"
}

locals {
  vector_uri = "az://${azurerm_storage_container.vectors.name}/${var.prefix}"
  workspace_names = {
    for id in var.workspaces : id => {
      scope     = "ws${substr(replace(id, "-", ""), 0, 53)}${substr(sha1(id), 0, 8)}"
      container = "ws-${substr(id, 0, 52)}-${substr(sha1(id), 0, 8)}"
    }
  }
}

# One encryption scope per company workspace, and a container that encrypts
# every blob with it and refuses another scope. Keys stay Microsoft-managed;
# moving one scope to a customer-managed key later changes no container.
resource "azurerm_storage_encryption_scope" "workspace" {
  for_each                           = local.workspace_names
  name                               = each.value.scope
  storage_account_id                 = azurerm_storage_account.vectors.id
  source                             = "Microsoft.Storage"
  infrastructure_encryption_required = true
}

resource "azurerm_storage_container" "workspace" {
  for_each                          = local.workspace_names
  name                              = each.value.container
  storage_account_id                = azurerm_storage_account.vectors.id
  container_access_type             = "private"
  default_encryption_scope          = azurerm_storage_encryption_scope.workspace[each.key].name
  encryption_scope_override_enabled = false
}

resource "azurerm_role_assignment" "workspace" {
  for_each             = local.workspace_names
  scope                = azurerm_storage_container.workspace[each.key].id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.vectors.principal_id
  principal_type       = "ServicePrincipal"
}

output "storage_account_name" { value = azurerm_storage_account.vectors.name }
output "container_name" { value = azurerm_storage_container.vectors.name }
output "identity_id" { value = azurerm_user_assigned_identity.vectors.id }
output "identity_client_id" { value = azurerm_user_assigned_identity.vectors.client_id }

# Set as search.vector_store.uri on every tier that reads or writes vectors.
output "vector_uri" { value = local.vector_uri }

# Each workspace's container, encryption scope and table URI.
output "workspace_storage" {
  value = {
    for id, names in local.workspace_names : id => {
      container        = azurerm_storage_container.workspace[id].name
      encryption_scope = azurerm_storage_encryption_scope.workspace[id].name
      vector_uri       = "az://${azurerm_storage_container.workspace[id].name}/${var.prefix}"
    }
  }
}

# Non-secret environment for those tiers; attach identity_id to each app too.
output "container_env" {
  value = {
    PHEASANT_LANCE_AZURE_STORAGE_ACCOUNT_NAME = azurerm_storage_account.vectors.name
    PHEASANT_LANCE_AZURE_CLIENT_ID            = azurerm_user_assigned_identity.vectors.client_id
    AZURE_CLIENT_ID                           = azurerm_user_assigned_identity.vectors.client_id
  }
}
