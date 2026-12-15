### Fixed

- **Generated production profiles pass the tenant settings to all processes** (generated-deploy-tenancy).
  For apps without the tenancy module, choose `TENANCY_MODE` in the production
  environment. In single-tenant mode, also supply a stable `SINGLE_TENANT_ID`
  so tenant-scoped routes keep seeing the same data across deployments.
