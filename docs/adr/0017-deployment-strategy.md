# ADR-0017: Blue/green deployment, and two kinds of rollback

- **Status:** Accepted
- **Date:** 2027-01-02

## Context

Until now a new version replaced the running container (`up -d api`): requests failed while it started, and a broken version was discovered in production. The API has **two versions that change independently** (ADR-0006), and they fail differently:

| | `APP_VERSION` (code, an image tag) | `MODEL_VERSION` (a folder in the `models` volume) |
|---|---|---|
| A bad one usually shows as | a crash, a 5xx, a failed healthcheck | **HTTP 200 with wrong answers** |
| Detected by | the checks of a deployment, within seconds | comparing predictions with real outcomes, which arrive days later (ADR-0010) |
| Rolling back means | the previous image | the previous model, with the same image |

A healthcheck proves that a model is loaded, never that it is right.

## Options considered

| Strategy | How | Here |
|---|---|---|
| Big bang | stop the old, start the new | Simplest. An interruption at every deployment, and another to go back |
| Rolling | replace the instances one by one | Made for several instances; we have one. Both versions answer during the update |
| **Blue/green** | start the new beside the old, switch all the traffic at once | The new version is checked before it gets traffic; going back is the same switch. Costs twice the memory during the switch |
| Canary | send 5 %, then 20 %... to the new one | Limits the damage, but only if someone measures each share. We have no metrics, and a wrong model would not show in error rates |
| Shadow | copy the traffic to the new one, discard its answers, compare | The only one here that evaluates a *model* on real traffic without risk. Needs storage of both predictions and their outcomes |
| Hotfix | not a strategy: a branch for an urgent fix (ADR-0006) | Deployed like any other version. Roll back first, fix next |

## Decisions

1. **Blue/green on one server.** `docker-compose.prod.yml` declares `api-blue` and `api-green`, the same service with its own `APP_VERSION` and `MODEL_VERSION` each, and an nginx `proxy`, the only published port. One colour is live, the other is stopped outside deployments.

   ```
                                      ┌──> api-blue    app 2.1.0, model 2.0.0    live
   client ──> TLS proxy ──> nginx ────┤
                 (ADR-0018)           └ ─> api-green   app 2.1.0, model 2.1.0    started, checked, then live
   ```

2. **`scripts/deploy.sh deploy <APP_VERSION> <MODEL_VERSION>`** does it in this order. Until step 3, clients notice nothing whatever happens; after it, a failure switches back.
   1. Start the idle colour, wait for its healthcheck (60 s at most).
   2. Call it directly: `/health/ready` reports the requested `model_version`; a prediction is refused without an API key and accepted with one. An image older than the API keys is therefore refused instead of opening the API.
   3. Switch: write the colour in `deploy/state/live.conf`, `nginx -t`, graceful reload (the old nginx workers finish their requests).
   4. Check through the published port: five answers in a row from the new colour and model.
   5. Wait for the old workers to end, stop the old colour.
3. **`scripts/deploy.sh rollback` is a deployment of the previous pair of versions,** with the same checks. The pair covers both cases of the table above: after a model-only deployment, it brings back the old model with the same image. A second rollback returns to the version just left.
4. **The state is two files on the host,** `live.conf` (the live colour) and `versions.env` (the versions of each colour and the previous ones). They are written only by the script, and nginx reads the first at start-up, so restarts change nothing. A stopped colour stays stopped (`restart: unless-stopped`).
5. **Rejected:** switching with container labels (Traefik), which gives the proxy access to the Docker socket, root-equivalent on the host (ADR-0014, decision 6); and a static nginx `upstream`, with which nginx refuses to start while the API is absent. The colour is a variable, resolved by Docker's DNS at run time.

## Consequences

- Verified on a developer machine (Docker Desktop, 8 simulated clients, about 50 requests per second in total, half of them on persistent connections):

  | Scenario | Requests | Not 200 | Result |
  |---|---|---|---|
  | deploy green, new image tag and new model | 530 | 0 | green live, 7 s |
  | rollback | 535 | 0 | blue live, 7 s |
  | deploy a model that does not exist | 405 | 0 | exit 1, blue never left |
  | deploy an image that does not exist | 266 | 0 | exit 1, blue never left |
  | failure simulated after the switch | 1132 | 0 | exit 1, switched back; green served 603 requests meanwhile |

  The two image tags of this test held the same code. CI replays a deployment, a failed one and a rollback on Linux. A reboot of the host itself was not tested, only the restart of each container.
- A deployment needs the memory of two APIs for a few seconds (1 GB limit each).
- **A model that answers wrongly passes every check above.** Today the protection is a person reading the model card before promoting it (ADR-0014, decision 7), then `rollback` if clients complain. **Shadow is the candidate for validating models later**: the idle colour receives a copy of the traffic (nginx `mirror`) and its predictions are compared with the live ones, then with the outcomes. It first needs predictions to be stored.
- During the switch, two requests in a row can be answered by two model versions. `model_version` is in every prediction, so a client can tell.
- The two versions share the `models` volume, and a code version must be able to load the model it is given: scikit-learn does not guarantee that a model saved by one version loads in another. Step 2 detects a load failure, not a silent difference.
- Only the last pair is remembered. For an older one: `deploy` with its numbers.
- A change of `proxy` itself (nginx version, port) recreates it, which interrupts the service for a moment.
- `kill -9` or a power cut during a deployment leaves the lock (`deploy/state/lock`, to delete by hand) and possibly both colours running. nginx still follows `live.conf`.
