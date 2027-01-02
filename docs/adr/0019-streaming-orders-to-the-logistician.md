# ADR-0019: Stream new orders to the logistician's screen through RabbitMQ

- **Status:** Accepted
- **Date:** 2027-01-02

## Context

Course sessions 5 and 6 ask for a streaming system that simulates the screen of a logistician who prepares the deliveries of the day. An order must appear there, already scored by the model, shortly after the ERP receives it.

Constraints from earlier decisions: the ERP is read-only for us and read through a replica (ADR-0009, ADR-0012); its rows are translated into our vocabulary (ADR-0011); each dependency has its own setting (ADR-0013). The course suggests RabbitMQ and the Python module Pika.

This is the hot path of a Lambda architecture. The cold path exists: Airflow retrains the model on batches (ADR-0014).

## Options considered

**How do we learn that an order has arrived?**

| Option | For | Against |
|---|---|---|
| The ERP publishes to the queue itself (event-based) | Fastest | Changes a system we do not own; it would write to two systems (database and queue) with no common transaction |
| Change data capture (Debezium) | Reacts to every change, including updates | A Kafka Connect or Debezium server to run, and logical replication rights on the ERP's primary, which nobody owns (ADR-0009) |
| **Poll the replica for ids above the last one seen (micro-batching)** | One short query on a server made for us; nothing changes in the ERP | Up to one interval of delay (2 s); sees new orders, not later changes to them |

**What sits between the reader and the scoring?** No queue (one process does everything) would be enough for the volume: about one order per second, scored in a few milliseconds. The queue is there for decoupling: reading goes on while scoring is down or being updated, one bad order is set aside instead of blocking the others, and workers can be added. RabbitMQ rather than Kafka: one consumer per order, no need to replay history.

**How does the browser get updates?** Server-Sent Events rather than WebSocket: data only flows from server to browser, over plain HTTP, and the browser reconnects by itself. Clicks are ordinary `PUT` requests.

## Decisions

```
 ERP replica ──► relay ──► orders.to-score ──► worker ──► deliveries ──► dashboard ══SSE══► browser
 (read-only)       │        (RabbitMQ)            │      (our PostgreSQL)     ▲                │
                   │              │               └ MLPredict                 └── PUT prepared ┘
                   │              └─ rejected, or 6 crashes ─► orders.to-score.dead
                   └─ position saved in our PostgreSQL
```

1. **Three commands of the serving image:** `relay`, `worker`, `dashboard`. Only the relay reaches the ERP, only the worker loads the model, and the dashboard only knows the deliveries database.
2. **At-least-once delivery, idempotent storage.** Each step writes its result, then records that it is done:

   | Step | First | Then | Crash in between |
   |---|---|---|---|
   | relay | publish, confirmed by the broker | save the position | the page is published again |
   | worker | store the delivery | acknowledge the message | the order is delivered again |

   A repeated order is ignored (`INSERT ... ON CONFLICT DO NOTHING`), so a delivery already marked as prepared stays so. The reverse order would lose orders.
3. **Manual acknowledgement,** unlike the course's example (`auto_ack=True`), where RabbitMQ deletes a message when it sends it: a worker that dies while scoring would lose the order.
4. **Three kinds of failure, three reactions** (contract of `OrderConsumer`): an order that can never be scored (`ValueError`: every message is validated on arrival, types and ranges included) goes to the dead-letter queue; an unreachable database (`TemporaryFailure`) makes the worker wait and retry the same order; anything else is a bug, the worker stops, Docker restarts it, and after 6 deliveries of the same order RabbitMQ sets it aside.
5. **One unacknowledged order at a time** (`prefetch_count=1`). Measured on RabbitMQ 4.4: when a consumer dies, the delivery count of every order it holds goes up. With more, an order that crashes the worker would drag its healthy neighbours to the dead-letter queue.
6. **The position moves past rows that cannot be translated** (`OrderPage.last_order_id` is the last row read, not the last order kept). Otherwise one bad row would block the stream forever. These rows are logged by the reader: unknown category, no date, or a number that is NaN or infinite.
7. **First start: the history is skipped.** The relay starts after the highest id present, because orders from past years are not work to prepare.
8. **Our own database** (`DELIVERIES_DSN`) holds the deliveries and the relay's position: "prepared" is written by us, and nothing of ours is written in the ERP.
9. **"Today" is the latest day received,** because the simulator has its own clock. The screen also says how many orders of earlier days remain. In the simulator, a batch was a whole day; `ORDERS_PER_DAY` spreads a day over several batches.
10. **Access:** the screen asks for `DASHBOARD_PASSWORD` (HTTP Basic, so TLS is needed beyond the local machine). Clicks need a header that a page from another site cannot send (CSRF), and order data is inserted as text, never as HTML.

11. **Production: a compose file of its own** (`docker-compose.streaming.prod.yml`). Compose requires every `${VAR:?}` of a file, even for services that are not started: in `docker-compose.prod.yml`, the streaming passwords would have blocked API deployments (ADR-0017). No blue/green for these services: orders wait in the queue while the worker is replaced. RabbitMQ and the database are on an internal network, without a published port.

## Consequences

- The position relies on ids that grow over time and are written by a single process. This holds for the ERP simulator (`ERP-%08d`). With several concurrent writers, a smaller id could be committed after a larger one and be missed; change data capture would then be the right tool.
- Later changes to an order (its outcome, a cancellation) are not followed.
- An order keeps the prediction of its arrival and the `model_version` that made it; a new model only scores the next orders.
- After a crash, orders can arrive in a different sequence. Nothing depends on it: the screen sorts them.
- Nothing empties `orders.to-score.dead` or alerts on its length: for now, look at it in RabbitMQ's management UI. This belongs to the observability session.
- Each read scans the whole `orders` table: its primary key index uses the database's collation, and the relay compares ids byte by byte (`COLLATE "C"`, ADR-0012). About 1 ms for 11,000 rows; a much larger table would need an index on `order_id COLLATE "C"`, created by the owner of the ERP.
- The dashboard queries its database once per second for each open screen: fine for a few screens, not for hundreds.
- One RabbitMQ node: messages survive a restart of the broker, not the loss of its disk. Orders already published but not scored would then be missing; setting the position back republishes them, and duplicates are ignored.
- No distributed computing (Spark, Hadoop; slides "Calcul Distrib"). Cleaning and training take about 9 s for 3,000,000 synthetic orders on a laptop, and the simulator's history has 11,000. To reconsider when the data no longer fits in one machine's memory.
