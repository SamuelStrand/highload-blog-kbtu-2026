# SIS-4: scale-out and resilience

At 40 offered requests/s, caching cut database-backed reads from 456 to 117 (74% fewer) with zero request errors. Under overload at 960 offered requests/s, the cached single-pod trials delivered 79.31 and 80.84 successful requests/s. The HPA trial reached four pods and delivered 506.61 successful requests/s. Even then, 45,339 of the 96,000 peak requests failed. These results show where caching and scaling helped and where the service still shed load. [Load measurements](full/SUMMARY.md) | [Cache comparison](smoke-verified/SUMMARY.md)

## Design and workload

The lab serves the SIS-2 posts and comments API with a single PostgreSQL primary. All Kubernetes load configurations use the same internal HTTP Service, JSON contracts, fixture and benchmark client. The fixture contains 100 authors, 10,000 posts and 20,000 comments. The Service sends traffic to independent Hypercorn processes. Connection pools are capped at five per API pod, so four pods can check out at most twenty API database connections. Workers and probes have separate operational overhead.

Individual posts, author pages and comment pages use Redis cache-aside with TTLs of 60, 20 and 10 seconds plus 0–2 seconds of jitter. A page key includes the parent, generation, limit and cursor. Readers sample the generation before querying PostgreSQL. If an invalidation races a cache fill, the older result is stored under the older generation. Only successful reads populate Redis. A Redis error opens a two-second circuit per API process. During that interval up to four concurrent reads per process may fall back to the database. Excess reads get 503 with Retry-After.

Creating a post or comment inserts an outbox row in the same PostgreSQL transaction as the resource and idempotency receipt. A relay claims pending rows, publishes to Kafka and marks them sent after acknowledgment. A crash between acknowledgment and commit can redeliver an event. The consumer changes the Redis page generation before committing its offset. A repeated event generates another fresh token, so an earlier cached page cannot become current again. Database writes continue while Kafka or the consumer is down. Lists can be stale until invalidation or TTL expiry. The broker uses one partition and one persistent replica. The single-node cluster measures recovery of processes on the same host.

## Experiments

| Configuration | API pods | Redis reads | Comparison |
|---|---:|---|---|
| A | 1 | Bypass | Database baseline |
| B | 1 | Enabled | Cache effect against A |
| C | HPA 1–4, 60% of 250m CPU request | Enabled | Scaling effect against B |

k6 schedules open-loop requests through Service DNS, with 30% point reads, 30% author feeds, 30% comment lists and 10% idempotent creations. Each phase uses the same ordered operation mix and deterministic hot IDs. Peak-phase throughput divides successes by scheduled peak duration. Percentiles cover successful HTTP request durations. Failures and dropped iterations are separate counters. Metrics Server samples resource utilization, and the harness records per-pod read counts to verify traffic distribution. The submitted peak trials ran in order A, B, C, B. Each peak lasted 100 seconds. Warm-up and cooldown are excluded from peak percentiles. The dedicated lab database and Redis are reset between trials.

## Scaling results and bottleneck analysis

At 960 offered requests/s, the first cached single-pod trial delivered 80.84 successful requests/s. With autoscaling enabled, Kubernetes increased the deployment to four API pods and the service delivered 506.61 successful requests/s. The p99 for successful requests fell from 1,978.82 ms to 235.16 ms. During this 100-second overload test the scaled deployment still returned 45,339 failures, which motivated the investigation of API CPU and database fallback below. [Verified samples and trial table](full/SUMMARY.md) · [Observed scaling](full/latency-and-scaling.png)

The [40 RPS smoke test](smoke-verified/SUMMARY.md) completed with zero errors and no dropped iterations across A, B and C. B recorded 117 source reads compared with 456 for A across all phases. C reached two API pods during the short traffic step. The full run uses a higher load to probe saturation.

With caching and one API pod, the calibration served 320 successful requests/s at an offered 320, with p99 of 105.66 ms. At 640 offered requests/s the same pod delivered 257.57 successful requests/s, with 11,431 failed requests and 43 dropped iterations across the run. Near the end, the API used 995m CPU against its 1-core limit, while PostgreSQL used 52m. The application counted 27 Redis errors, 148 admitted database fallbacks and 11,021 rejected fallbacks during that trial. The raw samples show HTTP 503 for the failures. This links most failures at that step to the fallback admission limit. The four-pod HPA observation supports API capacity as a contributing bottleneck. The available samples do not isolate the cause of each Redis timeout or establish a repeatable scaling factor. [Calibration telemetry](full/cal-640-timeline.json)

## Correctness and recovery

All 68 automated tests passed. The Windows PostgreSQL regression and SIS-4 component tests are recorded in [JUnit](tests.xml). They exercise the API contract, PostgreSQL transactions, identical POST replay, rollback, stale cache fills, bounded fallback and the existing protocol and database checks.

The live verification ran in Kubernetes v1.32.2 on a single WSL2 kind node. Repeating a point read produced one cache hit with zero additional reads from PostgreSQL. During Kafka loss the API committed a write and replayed the same ID on retry. The relay retained one pending event. After the broker rollout, the harness observed invalidation after 35.18 seconds and verified both list page sizes. Redelivering the same event refreshed the generation again. Stopping the consumer separately left the message in Kafka, and the pages refreshed 2.55 seconds after its rollout. With Redis offline a read succeeded through the PostgreSQL fallback. After Redis returned, a cache hit was observed within 1.61 seconds of starting the recovery check. Deleting one of two API pods produced zero failed probes in 70 observations. [Recorded recovery checks](recovery.json)
