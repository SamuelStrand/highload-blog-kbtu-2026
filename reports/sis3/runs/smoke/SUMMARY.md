# Database workload measurements

Each latency and throughput value is the median of the per-trial statistic. Latency uses successful responses. The RPS of an operation in a mixture is its successes divided by the duration of the whole batch.

| Experiment | Side | Operation | p95 ms | p99 ms | Successful RPS | Errors / requests |
|---|---|---|---:|---:|---:|---:|
| indexes | before | all | 15.41 | 18.54 | 282.04 | 0 / 40 |
| indexes | before | list_comments | 16.13 | 19.40 | 141.02 | 0 / 20 |
| indexes | before | list_posts | 14.36 | 14.44 | 141.02 | 0 / 20 |
| indexes | after | all | 17.55 | 20.49 | 279.06 | 0 / 40 |
| indexes | after | list_comments | 18.86 | 21.07 | 139.53 | 0 / 20 |
| indexes | after | list_posts | 15.07 | 15.10 | 139.53 | 0 / 20 |
| partitions | before | all | 15.05 | 15.44 | 297.55 | 0 / 40 |
| partitions | before | get_post | 14.25 | 14.89 | 148.78 | 0 / 20 |
| partitions | before | list_posts | 15.20 | 15.53 | 148.78 | 0 / 20 |
| partitions | after | all | 14.26 | 15.82 | 302.56 | 0 / 40 |
| partitions | after | get_post | 14.20 | 14.20 | 151.28 | 0 / 20 |
| partitions | after | list_posts | 14.58 | 16.27 | 151.28 | 0 / 20 |
| pooling | before | all | 40.92 | 46.07 | 117.22 | 0 / 40 |
| pooling | before | get_post | 40.92 | 46.07 | 117.22 | 0 / 40 |
| pooling | after | all | 48.49 | 49.77 | 244.86 | 0 / 40 |
| pooling | after | get_post | 48.49 | 49.77 | 244.86 | 0 / 40 |
| replica | before | all | 28.81 | 43.44 | 256.07 | 0 / 40 |
| replica | before | create_post | 42.53 | 44.55 | 25.61 | 0 / 4 |
| replica | before | get_post | 16.02 | 16.11 | 76.82 | 0 / 12 |
| replica | before | list_comments | 17.04 | 18.78 | 76.82 | 0 / 12 |
| replica | before | list_posts | 26.93 | 38.11 | 76.82 | 0 / 12 |
| replica | after | all | 27.66 | 46.50 | 242.40 | 0 / 40 |
| replica | after | create_post | 44.21 | 46.68 | 24.24 | 0 / 4 |
| replica | after | get_post | 17.08 | 17.80 | 72.72 | 0 / 12 |
| replica | after | list_comments | 18.65 | 18.95 | 72.72 | 0 / 12 |
| replica | after | list_posts | 29.24 | 42.06 | 72.72 | 0 / 12 |
| overall | before | all | 26.22 | 28.36 | 261.13 | 0 / 40 |
| overall | before | create_post | 28.48 | 28.53 | 26.11 | 0 / 4 |
| overall | before | get_post | 16.11 | 16.23 | 78.34 | 0 / 12 |
| overall | before | list_comments | 16.36 | 16.91 | 78.34 | 0 / 12 |
| overall | before | list_posts | 15.08 | 15.10 | 78.34 | 0 / 12 |
| overall | after | all | 22.32 | 39.82 | 238.16 | 0 / 40 |
| overall | after | create_post | 39.53 | 42.06 | 23.82 | 0 / 4 |
| overall | after | get_post | 26.91 | 33.65 | 71.45 | 0 / 12 |
| overall | after | list_comments | 17.33 | 17.62 | 71.45 | 0 / 12 |
| overall | after | list_posts | 16.12 | 16.15 | 71.45 | 0 / 12 |
