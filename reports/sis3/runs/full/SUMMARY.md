# Database workload measurements

Each latency and throughput value is the median of the per-trial statistic. Latency uses successful responses. The RPS of an operation in a mixture is its successes divided by the duration of the whole batch.

| Experiment | Side | Operation | p95 ms | p99 ms | Successful RPS | Errors / requests |
|---|---|---|---:|---:|---:|---:|
| indexes | before | all | 208.05 | 248.62 | 138.35 | 0 / 12000 |
| indexes | before | list_comments | 223.79 | 256.27 | 69.17 | 0 / 6000 |
| indexes | before | list_posts | 164.85 | 231.83 | 69.17 | 0 / 6000 |
| indexes | after | all | 84.83 | 106.39 | 268.94 | 0 / 12000 |
| indexes | after | list_comments | 84.17 | 106.93 | 134.47 | 0 / 6000 |
| indexes | after | list_posts | 85.18 | 105.57 | 134.47 | 0 / 6000 |
| partitions | before | all | 285.23 | 368.77 | 174.47 | 0 / 12000 |
| partitions | before | get_post | 287.31 | 374.46 | 87.23 | 0 / 6000 |
| partitions | before | list_posts | 284.13 | 365.14 | 87.23 | 0 / 6000 |
| partitions | after | all | 92.06 | 120.30 | 280.40 | 0 / 12000 |
| partitions | after | get_post | 91.41 | 125.46 | 140.20 | 0 / 6000 |
| partitions | after | list_posts | 92.19 | 109.09 | 140.20 | 0 / 6000 |
| pooling | before | all | 481.78 | 571.32 | 55.50 | 0 / 6000 |
| pooling | before | get_post | 481.78 | 571.32 | 55.50 | 0 / 6000 |
| pooling | after | all | 239.75 | 297.64 | 178.23 | 0 / 6000 |
| pooling | after | get_post | 239.75 | 297.64 | 178.23 | 0 / 6000 |
| replica | before | all | 361.47 | 452.75 | 84.23 | 0 / 30000 |
| replica | before | create_post | 456.42 | 526.00 | 8.42 | 0 / 3000 |
| replica | before | get_post | 339.77 | 412.55 | 25.27 | 0 / 9000 |
| replica | before | list_comments | 347.74 | 416.64 | 25.27 | 0 / 9000 |
| replica | before | list_posts | 338.83 | 413.52 | 25.27 | 0 / 9000 |
| replica | after | all | 335.02 | 407.21 | 105.87 | 0 / 30000 |
| replica | after | create_post | 417.90 | 511.16 | 10.59 | 0 / 3000 |
| replica | after | get_post | 314.99 | 378.50 | 31.76 | 0 / 9000 |
| replica | after | list_comments | 316.47 | 391.58 | 31.76 | 0 / 9000 |
| replica | after | list_posts | 318.51 | 376.93 | 31.76 | 0 / 9000 |
| overall | before | all | 296.13 | 350.78 | 111.50 | 0 / 30000 |
| overall | before | create_post | 374.03 | 436.42 | 11.15 | 0 / 3000 |
| overall | before | get_post | 274.57 | 322.89 | 33.45 | 0 / 9000 |
| overall | before | list_comments | 280.73 | 330.13 | 33.45 | 0 / 9000 |
| overall | before | list_posts | 284.00 | 331.49 | 33.45 | 0 / 9000 |
| overall | after | all | 293.08 | 360.97 | 115.58 | 0 / 30000 |
| overall | after | create_post | 367.03 | 450.81 | 11.56 | 0 / 3000 |
| overall | after | get_post | 281.06 | 334.09 | 34.67 | 0 / 9000 |
| overall | after | list_comments | 283.02 | 343.55 | 34.67 | 0 / 9000 |
| overall | after | list_posts | 279.40 | 334.69 | 34.67 | 0 / 9000 |
