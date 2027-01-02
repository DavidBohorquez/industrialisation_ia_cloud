# ADR-0016: Host on the company's premises

- **Status:** Accepted
- **Date:** 2027-01-02

## Context

ADR-0015 chose the platform; this one chooses where the server is. Two facts weigh on it:

- **The data is on the company's network.** Training reads the ERP's PostgreSQL replica (ADR-0009), which nobody has owned since its administrator left. Orders hold business data.
- **The images are not.** They are on `ghcr.io`, and any host that can reach it over HTTPS can pull them.

## Options considered

| | On-premise server | Cloud | Local (a developer's machine) |
|---|---|---|---|
| Access to the ERP replica | direct, internal network | a VPN or a private link to open, or a copy of the data outside | through the developer's own access |
| Where the orders are | stay inside | leave, so a contract, a region and a GDPR review | on a laptop |
| Cost | a server the company buys and maintains, whatever the load | pay per use; cheap for occasional work, continuous for an API that is always on | none |
| Hardware failure, scaling | ours to handle, slow | handled by the provider, fast | not handled |
| Managed services (registry, secrets, backups, metrics) | to build or go without | available | none |
| Who can call the API | internal systems, directly | anyone we allow, from anywhere | the developer |

## Decisions

1. **Production runs on a Linux server on the company's network**, next to the data and to the clients of the API.
2. **The server opens outgoing HTTPS to `ghcr.io` (images) and Docker Hub (nginx)**, and receives no connection from GitHub: deploying is a command run on the server, not a CI job. CI never holds production credentials.
3. **Local stays the development environment** (`docker-compose.yml`), and `docker-compose.test.yml` the test one, with fake data. Neither serves real clients.

## Consequences

- No order leaves the company, and no new access to an unowned database has to be opened.
- We depend on the company for the machine, its network, its power and its TLS certificate (ADR-0018).
- `ghcr.io` being down prevents deploying a version the server does not have yet. It stops neither the running API nor a rollback to an image still on the server.
- A deployment needs someone with access to the server; there is no automatic deployment on release.

**What would trigger a move to the cloud:** clients outside the company; an availability target that needs several sites; a load that varies too much for a fixed server; a model that needs GPUs from time to time; or the ERP itself moving. The images would not change. What surrounds them would map to:

| Today | AWS | Google Cloud | Azure |
|---|---|---|---|
| `ghcr.io` | ECR (or keep `ghcr.io`) | Artifact Registry | Container Registry |
| API colours, Compose | ECS on Fargate | Cloud Run | Container Apps |
| nginx, TLS, rate limit | Application Load Balancer + WAF | Load Balancing + Cloud Armor | Application Gateway + WAF |
| `models` volume | S3 | Cloud Storage | Blob Storage |
| `.env.prod` | Secrets Manager | Secret Manager | Key Vault |
| Airflow (ADR-0014) | MWAA | Managed Airflow (Cloud Composer) | a self-hosted Airflow on AKS |
| ERP replica | stays on site, reached by VPN, or RDS | the same, or Cloud SQL | the same, or Azure Database for PostgreSQL |

The code change is one adapter: a `ModelRepository` for object storage instead of `FileModelRepository` (ADR-0000).
