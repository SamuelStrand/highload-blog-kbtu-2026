# Load measurements

| Trial | Offered RPS | Success RPS | p95 ms | p99 ms | Errors | Peak dropped | Source reads¹ | Hit ratio¹ | Max serving pods |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A-1 | 40 | 40.1 | 12.5 | 21.3 | 0 | 0 | 456 | 0.0% | 1 |
| B-1 | 40 | 40.0 | 13.6 | 60.2 | 0 | 0 | 117 | 74.3% | 1 |
| C-1 | 40 | 40.1 | 10.8 | 17.2 | 0 | 0 | 115 | 74.8% | 2 |

¹ Sampled counter differences include warm-up and cooldown. Latency and successful RPS cover peak only.
