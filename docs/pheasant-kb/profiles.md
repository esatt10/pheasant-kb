# Ways to run Pheasant, and what each was tested for

Offer a profile only for what its row says was tested. **Named support** is
empty until someone agrees to answer for it.

| Profile | Tested | Not tested | Named support |
|---|---|---|---|
| **One company, your server** (`compose.yaml`) | CI, daily use | A second host | — |
| **Several companies, one region** | Company separation in the database, sign-in, jobs, connections and history ([tests](../../tests/test_company_boundary.py)); ranking unmoved by a neighbour's growth; [speed by company size](../scale-report.md) | More than three companies under load; an outside security review | — |
| **[Everything inside your network](self-hosted.md)** | The [offline drill](offline-install.md): install, index, search, back up, upgrade, roll back, restore, with no route out | A real local model server; a second host | — |

## Where data goes

| Profile | Model calls | Other outside calls | Region |
|---|---|---|---|
| One company | The provider you configure | Sources you connect, web research when on | Where your server and that provider are |
| Several companies | The same | The same, each company with its own connections | The same for every company in the region |
| Inside your network | Your own servers | None; anything unlisted is refused | Where your servers are |

`pheasant egress -c CONFIG` lists the addresses a configuration would call.
Pheasant does not choose or restrict a provider's processing region.

## People joining and leaving

| Event | What happens | Tested |
|---|---|---|
| Sign in with Microsoft Entra or an OpenID Connect provider | Lands in the company whose sign-in it was | yes |
| Marked inactive in a connected directory | Refused, and every session, key and token revoked | yes |
| Marked active again | Let back in; old keys stay revoked | yes |
| Disabled by an Admin | The same, at once on that process | yes |
| Account check fails | Nobody is withdrawn | yes |
| Time from disabling to refusal across a running fleet | Not measured | no |

Pheasant reads users from a directory it connects to. It does not offer SAML,
or an address your identity provider pushes changes to.

## Not offered

Do not advertise these. No one has asked for them with a deployment to test on.

- A managed install in a customer's own cloud account
- An air-gap certification; the drill is a test on one machine
- Customer-held encryption keys
- Kubernetes, arm64 application images, PostgreSQL other than 17
