# Optional local account

The local account gives one person a private pilot identity alongside the
region's shared service token. It is disabled unless
`PHEASANT_LOCAL_ACCOUNTS=1` is set on the API process. A local account is a
proof of control of that local account; it does not verify a real-world
identity or grant access to other tenants. Its role is Reader, limited to the
configured knowledge base and its existing document ACLs.

Use this only on a local deployment whose API port is published on
`127.0.0.1`, never on a publicly reachable port. The default accepts only a
loopback socket peer and the exact origins `http://127.0.0.1:8765` and
`http://localhost:8765`. For Docker, an operator may set
`PHEASANT_LOCAL_DOCKER_GATEWAY` to the **single exact private IP** observed
as the host request's socket peer, after verifying the host port is published
only on `127.0.0.1`. This trusts that gateway, so it must be checked again
when the Docker network changes. Forwarded headers and network ranges are
never trusted. If different local ports are required,
`PHEASANT_LOCAL_ORIGINS` is a comma-separated list of exact loopback origins.
Host and Origin must match; cookie-backed changes require the Origin header.

After explicitly enabling the mode, run this from an interactive operator
terminal inside the API container, with the actual configuration path:

```text
docker compose exec api pheasant local-account-bootstrap --config /config/pheasant.yaml
```

The command displays a one-use enrollment credential only to that terminal.
It expires after ten minutes. Open the local UI and enter it with a new
password of at least twelve characters. There is no default password; the
server stores a salted scrypt verifier, not the password. An HttpOnly,
same-site session expires after eight hours and is revoked on logout. A local
person can create a separately revocable personal key for an MCP client using
the existing personal-key flow. Local account requests and local personal keys
are refused outside the allowed local boundary. The shared service token and
Entra sign-in remain separate; after local logout an existing shared bearer
may still provide its ordinary access.

This is a local, single-API-process pilot. Its login attempt limit is
process-local; it is not a distributed login service. It is not an identity
provider or a replacement for organization-wide authentication. Disabling
local mode rejects the account's credentials. Do not expose it through a
public ingress or treat an asserted proxy header as a verified person.
