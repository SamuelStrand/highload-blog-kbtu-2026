# SIS-3 database tuning for the Blog Platform

The full run completed **30 trials and 180,000 measured HTTP/2 requests with zero errors**. On the mixed blog workload, the move from the SIS-2 configuration to SIS-3 changed median p95 from **296.13 to 293.08 ms**, p99 from **350.78 to 360.97 ms**, and successful throughput from **111.50 to 115.58 requests/s**. The standby absorbed 56.25% of the application's SQL statements. The outcome for tail latency depended on the repetition.

| Experiment, all operations in its workload | p95 before → after (ms) | p99 before → after (ms) | Successful RPS before → after |
|---|---:|---:|---:|
| Feed indexes | 208.05 → 84.83 | 248.62 → 106.39 | 138.35 → 268.94 |
| Hash partitions | 285.23 → 92.06 | 368.77 → 120.30 | 174.47 → 280.40 |
| Connection pooling | 481.78 → 239.75 | 571.32 → 297.64 | 55.50 → 178.23 |
| Replica routing with equal pools | 361.47 → 335.02 | 452.75 → 407.21 | 84.23 → 105.87 |
| **SIS-2 → SIS-3, mixed workload** | **296.13 → 293.08** | **350.78 → 360.97** | **111.50 → 115.58** |

Each cell compares the medians of three trials on the same workload. An additional 6,000 warm-up requests are excluded. Including data restoration, plan capture, warm-up and artifact writing, the full experiment took about 29 minutes 37 seconds on Windows 11 with PostgreSQL 15.7, Python 3.12.6, 10 physical cores and 15.6 GiB of RAM. [Per-operation results](runs/full/SUMMARY.md) · [Raw-data audit](runs/full/validation.json)

![Median p95 and p99 in milliseconds by experiment, on logarithmic axes](runs/full/latency.png)

## Workload and schema

The service publishes posts, reads one post by UUID, lists an author's posts and lists or creates comments on a post. PostgreSQL 15 stores durable idempotency records for writes. SIS-3 evaluates five configurations of this existing API on one Windows machine. HTTP/2, TLS, JSON serialization, application code and PostgreSQL version are fixed across each pair.

| Table | Key and access path | Workload it supports |
|---|---|---|
| `users` | UUID primary key, unique handle | Verify the author on a write |
| `posts` | UUID primary key, B-tree `(author_id, created_at DESC, id DESC)` | Read one post or return an ordered author feed |
| `comments` | UUID primary key, B-tree `(post_id, created_at DESC, id DESC)` | Return an ordered comment thread for an existing post |
| `idempotency_records` | UUID primary key, unique `(user_id, operation, idem_key)` | Atomically reserve a write and return its original result on retry |

A list query fixes the leading column of its B-tree. The remaining columns give the requested order, including a unique tie-breaker for timestamps. The service reads up to 21 records for a page of 20. The extra record determines whether another page exists. Subsequent pages use a strict tuple comparison on `(created_at, id)`.

The original SIS-2 deployment already has both feed indexes and a shared SQLAlchemy pool of 20 connections. The index experiment removes just the two feed indexes from a copy. The overall comparison uses the actual SIS-2 schema and pool. The [initial migration](../../migrations/versions/0001_initial.py) defines the baseline constraints.

## Protocol for the measurements

The full fixture has **1,000 users, 100,000 posts and 500,000 comments**. Seed post bodies contain 512 ASCII bytes of generated text and comment bodies contain 128. UUIDs, text and timestamps are deterministic. A third of posts go to ten popular authors and about two thirds of comments go to 128 popular posts. The client directs approximately 60% of list requests to a small group of popular authors or posts. The remaining targets include ordinary authors with empty feeds and posts with short threads. For parents with sufficient history, the client samples both the first page and a page starting after the 40th record. Each new measured post has a fresh idempotency key. The writing user is separate from the sampled author feeds.

The loader builds a flat database from the SIS-2 migration, inserts data in batches and runs `ANALYZE`. The other layouts are derived from the flat fixture. The partition conversion copies the complete posts table, compares payloads by UUID, recreates the foreign key from comments and validates row counts inside one transaction. Each trial restores an isolated working database from its prepared template. The saved SQL plans include SHA-256 digests of the rows returned by the same query and parameters across all three layouts.

The [fixture and schema code](../../src/blog_service/sis3/dataset.py) contains the complete conversion. The [measurement client](../../src/blog_service/sis3/benchmark.py) defines the target mix and timing boundaries. The [application profiles](../../src/blog_service/sis3/runtime.py) implement the connection counters and node selection.

| Pair | Before | After | Measured requests per side, per repeat |
|---|---|---|---|
| Indexes | Flat tables without the two feed indexes | Flat tables with the SIS-2 indexes | 2,000 author feeds and 2,000 comment lists |
| Partitions | Flat indexed posts | 8 hash partitions on post UUID, equivalent indexes | 2,000 point reads and 2,000 author feeds |
| Pooling | One physical database connection per checkout with `NullPool` | One reusable pool capped at 20 | 2,000 point reads |
| Replica | Two pools of 4 and 16, both on primary | Same pools, list reads on standby | 10,000 mixed requests |
| Overall | Flat indexed SIS-2 schema, one primary pool of 20 | Partitioned posts, primary pool of 4, standby list pool of 16 | 10,000 mixed requests |

The mixture contains exactly 30% point reads, 30% author feeds, 30% comment lists and 10% writes. The harness holds up to 20 requests in flight and issues the next request when a worker becomes available. It runs 200 warm-up requests, waits for the standby to replay a control transaction, clears the pool counters and starts the batch timer. Every pair runs three times in before/after, after/before and before/after order. A pair shares an input trace, including operation order, target IDs, request bodies, cursors and idempotency keys. Each repeat uses a different deterministic shuffle.

Client latency starts immediately before HTTPX sends a prepared request and ends after it reads the entire response. It includes waiting for the HTTP connection, server work, database work and response transfer. The client records the negotiated HTTP version, status, error, body size and elapsed milliseconds for each attempt. Automatic retries and payload compression are disabled. Both sides use identical HTTP timeouts and the existing PostgreSQL statement and lock timeouts. A protocol mismatch invalidates the trial.

For each trial, p95 and p99 use linear interpolation over successful requests. Successful RPS is the number of successes divided by the full measured batch duration. An operation's RPS in a mixed batch uses that same duration. The summary gives the median and range of the three per-trial statistics. Latency reduction in percent is `100 × (before − after) / before`. The [paired differences](runs/full/paired.csv) report this for each matched repetition.

## Execution plans

The harness runs `EXPLAIN (ANALYZE, BUFFERS, SETTINGS, FORMAT JSON)` separately from HTTP timing. It records query parameters and the complete plan tree. The following observations come from the saved full-size fixture. Buffer counts refer to shared buffer hits plus reads reported at the plan root. A shared block read can be satisfied by the operating system cache.

| Query | Without feed indexes | Flat indexed | Hash-partitioned posts |
|---|---|---|---|
| Popular author's first page | Sequential scan and sort, 7,699 buffer accesses | Ordered index scan, 24 buffer accesses | Merge Append over 8 local indexes, 42 buffer accesses |
| Popular comment thread, first page | Parallel sequential scan, sort and Gather Merge, 13,604 buffer accesses | Ordered index scan, 14 buffer accesses | Same comment index, 14 buffer accesses |
| Popular comment thread, later page | Parallel scan and sort, 13,546 buffer accesses | Index scan starting at the cursor, 14 buffer accesses | Same comment index, 14 buffer accesses |
| One post by UUID | Primary-key index, 4 buffer accesses | Primary-key index, 4 buffer accesses | Only `posts_p4` is visited, 3 buffer accesses |

For the popular author's first page, the unindexed scan discarded 96,666 rows. Once the index provided the requested order, execution stopped after finding 21 entries. The popular comment query returned 21 rows in both layouts. Its individual SQL execution time in this plan sample fell from 38.724 ms to 0.119 ms. These figures describe two executions with planner instrumentation. The end-to-end distribution comes from the independent HTTP measurements.

The partition key is `id`, so a point read can prune seven partitions. A feed predicate supplies the author ID. PostgreSQL must merge candidates from all eight local indexes for that query. Both paths preserve a global UUID primary key on posts and a validated `comments.post_id` reference. An ordinary thread with only two matching comments used a bitmap index scan and a small sort even with the feed index present. The optimizer adapts to the selectivity of the actual parameter. [Flat plans](runs/full/plans/flat.json) · [Unindexed plans](runs/full/plans/noindex.json) · [Partitioned plans](runs/full/plans/hash8.json)

The index comparison also has a storage cost. Relative to the copy without the two feed indexes, the flat indexed fixture used about 8.45 MiB more for posts and 44.73 MiB more for comments, including their indexes. The measurements use `pg_total_relation_size`. For a partitioned parent, the harness sums the leaf relations. PostgreSQL documents both partition pruning and the buffer counts used to interpret these plans. [Partitioning](https://www.postgresql.org/docs/15/ddl-partitioning.html) · [EXPLAIN](https://www.postgresql.org/docs/15/sql-explain.html)

## Read routing and verification

The primary listens on port 55433. A second PostgreSQL process listens on port 55434 in hot standby mode. The standby starts from `pg_basebackup` and receives physical WAL using a dedicated replication login and slot. The application opens its writer pool on primary and its list pool on standby. Authentication, idempotent writes and immediate point reads use the writer pool. Lists can lag until replay. During the replica-only comparison the standby streams on both sides. Only the target of the 16-connection list pool changes. The overall baseline uses primary for every application query while the lab standby continues to stream.

The verification harness exercises the real routed HTTP API. Identical POSTs return the same resource ID and status 201, changing the payload with the same key returns 409, and an immediate point read returns the committed post. After an independently observed replay barrier the post appears in the standby feed. The harness checks two consecutive pages of posts and comments, rejects a missing-parent insert, and records SQLSTATE `25006` when a direct write is attempted on standby. SQLAlchemy events count successful physical connects, checkouts, concurrent checked-out connections and SQL statements through each application engine. Each engine also checks its actual database, port and recovery state at startup. [Live verification evidence](runs/full/verification.json)

After restarting the nodes, a second check on the full-size fixture counted exactly one stored post and one idempotency record after the replay. Both nodes resumed streaming. All 65 automated tests passed, including the SIS-2 regression suite, the workload checks and the test that protects an active experiment from a competing resume. [Post-run checks](postrun-verification.json) · [JUnit results](test-results.xml)

## What the controlled comparisons show

**Feed indexes.** The successful HTTP p99 for the combined list workload fell in every pair, by 57.6%, 56.2% and 56.1%. Median successful throughput rose from 138.35 to 268.94 requests/s. The measured statement counts stayed fixed: each author feed executed one query and each thread executed a parent check plus its page query. The observed change agrees with the reduced buffer work in the SQL plans. These indexes were already present in SIS-2, so this comparison demonstrates their value independently.

**Post partitions.** The same mixed workload of point reads and author feeds produced p99 values of 106.57 → 105.84, 508.23 → 120.30 and 368.77 → 427.80 ms. The direction changed in the third pair. Partition pruning is directly visible on a UUID lookup. The same layout introduces an eight-way merge for author reads. The repeat-to-repeat spread is too large to assign the difference between the overall median values solely to pruning.

**Connection reuse.** A batch of 2,000 point reads opened 2,000 physical PostgreSQL connections in every `NullPool` trial. The bounded pool opened zero additional connections after warm-up in all three repetitions, serving the measured reads with peaks of 9, 10 and 9 checked-out connections. Median p99 fell from 571.32 to 297.64 ms, with reductions of 46.6%, 43.6% and 51.4% in the matched pairs. Reuse avoids a new TCP connection, authentication and PostgreSQL backend initialization for each read. [First trial without pooling](runs/full/trials/pooling-1-before.json) · [Same workload with pooling](runs/full/trials/pooling-1-after.json)

**Read replica.** Each mixed batch executed 16,000 application SQL statements. Sending the two list operations to the standby moved 6,000 HTTP requests and 9,000 SQL statements off the primary. Every comment list executes a second query to check its parent post. The primary handled the remaining 7,000 statements, a **56.25% reduction in its application SQL count**. Both configurations had the same connection ceilings. Median p99 changed from 452.75 to 407.21 ms and successful RPS from 84.23 to 105.87. The third repetition went from 429.04 to 431.38 ms, so the size and direction of the latency change varied. Load redistribution is directly measured. The timings include the cost of running the second database process on the same machine. In the routed trials the maximum sampled feedback lag was 7,040 bytes. A one-second sampling interval can miss short gaps. [Routing before](runs/full/trials/replica-1-before.json) · [Routing after](runs/full/trials/replica-1-after.json)

**Combined configuration.** Compared with the indexed, pooled SIS-2 baseline, the final configuration reduced median p95 by 1.03%, raised median p99 by 2.91% and raised median successful throughput by 3.66%. The three matched p99 measurements were 416.62 → 444.80, 350.78 → 327.90 and 344.64 → 360.97 ms. The throughput comparison also changed direction between repetitions. This experiment provides no consistent tail-latency or throughput win over SIS-2 on the local mixed workload.

The combined change involves two opposing effects observed in the controlled comparisons. The standby takes over list queries, while author feeds now merge eight indexes. Point reads and writes share a primary pool capped at four connections. That pool reached four busy connections in every final trial, whereas the baseline shared pool peaked at nine or ten. Assigning a portion of the end-to-end delay specifically to pool waiting would require separate checkout-wait timing. The reproducible benefit of the final configuration here is the redistribution of read work. The original service already received the benefits of indexing and connection reuse.

## Reproduction

Run the PowerShell commands from the [repository README](../../README.md). The full benchmark captures plans, verifies write and read routing, warms each configuration and writes one raw CSV per measured batch. The smoke profile exercises the same five comparisons on a smaller fixture.

```powershell
uv run --frozen blogctl sis3 setup
uv run --frozen blogctl sis3 status
uv run --frozen blogctl sis3 benchmark --profile smoke
uv run --frozen blogctl sis3 benchmark --profile full
uv run --frozen blogctl sis3 audit reports/sis3/runs/full
```

The audit reads the recorded CSV files and independently recalculates trial percentiles, throughput, error counts and summary statistics. It regenerates the target sequence from the fixture for each repeat and checks its fingerprint. The output includes a SHA-256 digest for every raw file.

| Evidence | How to read it |
|---|---|
| [Environment and parameters](runs/full/metadata.json) | Machine, package versions, concurrency, request counts and actual execution order |
| [Fixture manifest](runs/full/dataset.json) | Record counts, sample parents and real continuation cursors |
| [Raw observations](runs/full/observations/) | One CSV row per measured HTTP request, grouped into files by experiment, side and repeat |
| [Individual trials](runs/full/trials.csv) | Per-operation and aggregate latency, RPS, duration and errors |
| [Database telemetry](runs/full/trials/) | Physical connects, peak checkouts, SQL counts on each node and sampled WAL lag in bytes |
| [Summary and ranges](runs/full/summary.csv) | Medians, minimums and maximums across the three repeats |
| [Short demonstration](runs/smoke/SUMMARY.md) | All five comparisons with four requests in flight and 40 observations per side |

During the defence, run `sis3 status` to show the two node roles, then `sis3 verify --profile smoke` to demonstrate read visibility and duplicate protection. Open `comments_hot_first` in the unindexed and flat plans to compare a scan and sort with a bounded index scan. Open `post_by_id` and `posts_hot_first` in the partitioned plan to show pruning and fan-out. Finish with the full benchmark table and the physical connection counts in the pooling trials.

## Interpretation limits

The client and the single ASGI worker share a Python event loop. Both PostgreSQL processes share the same host CPU, memory and storage. Reported latency includes scheduling, JSON work, network stack, connection management and SQL execution. The ranges show the minimum and maximum across three paired repetitions on this host. An individual SQL plan demonstrates an access path. A causal explanation for an end-to-end change also needs agreement between repeated HTTP timings and database evidence.

The fixture, request mix and concurrency are fixed for this study. Saturation capacity, multi-machine replica scaling, failover time and the production SIS-1 load target require separate experiments. The cost of replication reported here includes a standby on the same hardware, with its own PostgreSQL buffers and asynchronous replay. The sampled lag is the primary's most recent feedback in WAL bytes.
