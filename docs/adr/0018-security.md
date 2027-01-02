# ADR-0018: Secure the inputs, the outputs and the access to data

- **Status:** Accepted
- **Date:** 2027-01-02

## Context

The API had no authentication: whoever reached the port could use it, as fast as they wanted. Other protections existed, spread over ADR-0008, ADR-0009, ADR-0012 and ADR-0013. This ADR adds what was missing and gives the whole picture, gaps included.

The clients are systems of the company, not people: each one is configured once, by someone we know.

```
            HTTPS             HTTP, loopback            HTTP, internal Docker network
  client ─────────> TLS proxy ─────────────> nginx ─────────────────────────> api ──ro──> models volume
                    of the host              rate limit, body size,           API key,
                    (not in this repo)       timeouts                         validation
                                                                                             ▲ writes
  ERP primary ──streaming──> replica <───── SELECT only, role ml_reader ───── train ─────────┘
```

## Decisions

1. **API key on `/v1/*`.** Header `X-API-Key`, compared in constant time with the keys of `API_KEYS`; `401` otherwise. Every `/v1` endpoint is declared on one router that carries the check, so a new endpoint is protected by default. `/health` and `/health/ready` stay open: probes need them, and they reveal only the model version.

   | Option | For | Against |
   |---|---|---|
   | **Shared API key** | one header, no other service, fits system-to-system calls | says "an allowed client", not which one; valid until removed |
   | OAuth2 / JWT | identity, scopes, expiry | needs an identity provider; worth it once the company's can be used or people call the API |
   | Mutual TLS | strongest, nothing secret is sent | a certificate authority and a certificate per client to manage |
   | Network filtering only | nothing to code | every machine on the network is trusted |

2. **Several keys, comma-separated, for rotation:** add the new key, deploy, move the clients, remove the old key, deploy. Deploying the same versions again is enough to apply it, without interruption (ADR-0017).
3. **No key configured: open in development, impossible in production.** Without `API_KEYS` the API starts with a warning, so local and test environments work unchanged. `docker-compose.prod.yml` refuses to start without it, keys shorter than 32 characters stop the program (a forgotten `CHANGE_ME` included), and `deploy.sh` refuses a version that answers without a key.
4. **Rate limit in nginx, not in Python.** 10 requests per second per client address, bursts of 20, then `429`. A rejected request never reaches the API, and the counter does not depend on the number of API processes. Behind the TLS proxy every connection comes from one address, so nginx uses the last entry of `X-Forwarded-For`, which that proxy adds.
5. **TLS ends at the host's reverse proxy, in front of nginx.** Our port is published on `127.0.0.1` only, so plain HTTP never leaves the machine. Certificate and renewal belong to whoever runs that proxy.

## Threats and measures

| Threat | Measure | State |
|---|---|---|
| Traffic read or changed on the network | TLS in front of the service, port on loopback only | port: done. **TLS: required, not provided by this repository** |
| Use by an unknown client | API key | done |
| Key guessed from response times | `hmac.compare_digest` on every key | done |
| Key leaked by us | `SecretStr`, never in logs, `repr` or validation errors; accepted in a header only, not in the URL | done |
| Flood, key guessing | rate limit per address, timeouts on slow clients | done for one address. **Not against a distributed attack** |
| Memory exhausted by a huge request | 1 MB body limit in nginx, 1000 orders per batch in the API, memory limit per container | done |
| Malformed or absurd input | Pydantic: types, ranges, allowed categories, unknown fields refused (ADR-0003, ADR-0011) | done |
| Plausible but false input | none: the model answers on what it is given | **open**; the answer is a decision aid |
| Internals revealed by an error | `500` gives a reference only, details in the server's logs; no nginx version | done |
| ERP data changed or overloaded by our code | read replica, `SELECT`-only role, read-only connection, a reader without `save` (ADR-0009, ADR-0012) | done; needs the company to provide replica and role |
| ERP reached through the API | the API never receives `POSTGRES_DSN`, and its Docker network has no way out | done |
| Compromised container | non-root, read-only filesystem, no Linux capability, `no-new-privileges`, models mounted read-only | done for the API and nginx; `train` is non-root without capabilities but writes to its volumes |
| Malicious model file: joblib is pickle, **loading it runs code** | only our training job writes the volume; the API only reads it. Never load a model received from elsewhere | done by access rights. **Files are not signed**: whoever can write the volume controls the API |
| Secrets in Git or in an image | environment variables, `.env.prod` git-ignored, `.dockerignore` allow-list | done. On the server they are in clear in `.env.prod` (`chmod 600`) and in `docker inspect` |
| Tampered dependency | lock files with hashes (ADR-0007); base and nginx images pinned by digest | done. Our own images are deployed by version tag, and are neither signed nor scanned |

## Consequences

- **Additive, not breaking:** nothing changes for a client until `API_KEYS` is set. Setting it breaks every client that does not send the header, so in production clients get their key before version 2.1.0 is deployed.
- **No identity:** a key does not say which client used it, in the logs either, and keys neither expire nor have different rights. Leaking one means replacing it for every client that shares it.
- A body that is not JSON gets `422` before the key is checked (FastAPI parses the body first). The answer reveals nothing but the syntax error, and the order itself is validated only after the key.
- `/docs` and `/openapi.json` stay public: the contract is already public in this repository.
- The `X-Forwarded-For` rule holds only if the TLS proxy appends the address and the port stays on loopback. Without that header, all clients share one limit.
- The limits are starting values, not measured needs. They are in `deploy/nginx/api.conf`.
- Verified: `401` without a key and with a wrong one, `200` with each of two keys; 100 requests from one address gave 23 `200` and 77 `429` while another address was served; forging the start of `X-Forwarded-For` did not avoid the limit; 100 calls to `/health/ready` were all answered; 1000 orders (350 kB) accepted, a 1.1 MB body refused; no outgoing connection from the API container; neither key in any container's log.
- **Next, by value:** the TLS certificate; one named key per client, logged by name; image scanning in CI; a signature or checksum for model files.
