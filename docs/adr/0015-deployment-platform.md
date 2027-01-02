# ADR-0015: Deploy with Docker Compose on a Linux server

- **Status:** Accepted
- **Date:** 2027-01-02

## Context

The release workflow publishes two images (ADR-0006, ADR-0008): the API and the training job. Something has to run them in production. What the platform must carry:

- one stateless API, which keeps its model in memory and answers from it;
- one training job, started on demand or by Airflow (ADR-0014);
- a shared folder of model versions;
- one maintainer, and clients that are internal systems of one company. No traffic figures or availability target exist yet.

## Options considered

| Option | For | Against |
|---|---|---|
| **A. Docker Compose on a Linux server** | The same tool and nearly the same file in development, CI and production; the whole platform is a text file; nothing to operate besides Docker | One machine: if it stops, the service stops. No automatic scaling, no scheduling, no built-in zero-downtime update (ADR-0017 adds one) |
| B. Kubernetes | Several machines, self-healing across them, rolling updates, autoscaling, secrets and network policies | A cluster to install, upgrade and secure, for two containers; most of its value appears with several nodes and several teams |
| C. PaaS or serverless containers (Cloud Run, Azure Container Apps, App Service...) | No server to maintain, HTTPS, scaling and traffic splitting included | Needs the cloud, which ADR-0016 rules out today; a scaled-to-zero instance must import scikit-learn and load the model on the first request |
| D. Python and systemd on the server, without containers | Least software | Gives up the tested image: dependencies and Python version are managed by hand on the server |

## Decisions

1. **Docker Compose on one Linux server**, with `docker-compose.prod.yml`. It needs Docker Engine and Docker Compose 2.24 or later.
2. **The server only runs released images.** It needs the compose file, `deploy/`, `scripts/` and `.env.prod`; nothing is built there.
3. **Nothing in the images is specific to Compose.** Settings come from the environment, logs go to stdout, liveness and readiness are separate (`/health`, `/health/ready`, ADR-0003), and the API keeps no state. They can run on B or C without a change to the code.

## Consequences

- The server is a single point of failure. Docker restarts a crashed container and starts the containers again with the machine (`restart: unless-stopped`); nobody replaces the machine. To recover: a new server, `.env.prod`, the `models` volume (restored from a backup, or a model trained again), then `scripts/deploy.sh deploy`. **No backup of that volume is set up yet.**
- Compose does not restart a container that is running but unhealthy; it only reports it.
- Patching the system and Docker is our work, or the infrastructure team's.

**To revisit when** one of these becomes true: an availability target that one machine cannot meet; a load one machine cannot serve; several services or teams sharing the platform; or a cluster the company already operates. With a cluster available, B costs little: each colour becomes a Deployment and the nginx switch a Service selector.
