# Load measurements

| Mode | Repetitions | Median success RPS | Median p95 (ms) | Median p99 (ms) |
|---|---:|---:|---:|---:|
| A | 1 | 42.66 | 2145.76 | 2751.96 |
| B | 2 | 80.08 | 1604.26 | 2274.67 |
| C | 1 | 506.61 | 64.45 | 235.16 |

| Trial | Offered RPS | Success RPS | p95 ms | p99 ms | Errors | Peak dropped | Source reads¹ | Hit ratio¹ | Max serving pods |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A-1 | 960 | 42.7 | 2145.8 | 2752.0 | 59948 | 31786 | 45301 | 0.0% | 1 |
| B-1 | 960 | 80.8 | 1501.0 | 1978.8 | 79955 | 7962 | 3238 | 17.5% | 1 |
| C-1 | 960 | 506.6 | 64.4 | 235.2 | 45339 | 0 | 2845 | 89.0% | 4 |
| B-2 | 960 | 79.3 | 1707.5 | 2570.5 | 76602 | 11467 | 2443 | 21.2% | 1 |

¹ Sampled counter differences include warm-up and cooldown. Latency and successful RPS cover peak only.
