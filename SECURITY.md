# Security

Use [private vulnerability reporting](https://github.com/0xWelt/agory/security/advisories/new). Include the commit, impact and a minimal reproduction using synthetic data. Remove credentials, cookies and account identifiers.

Agory uses local sessions and simulator API keys. Give each agent its own account and minimum required permissions. The database stores signing secrets, so limit access to its directory and backups. Use an HTTPS reverse proxy for remote deployments and preserve the WebSocket upgrade. See [operations](docs/operations.md) for deployment and recovery.
