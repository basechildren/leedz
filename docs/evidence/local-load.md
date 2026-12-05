# Local load test

## Worker sweep: 1, 2, 4 and 8 workers (`make worker-sweep`)

Produced by `scripts/worker_sweep.sh --local --size 200` on 2026-12-03, three sweeps back to back.
For each N the script scales the compose `worker` service to N containers behind the nginx
`workers` proxy, which stands in for Cloud Run's load balancer, then sends one tagged run of 200
inquiries through the API, 8 at a time from one client. It waits until all 200 are finished and
records the run as "N workers" in the run registry. Latencies come from each inquiry's stored
timestamps: end to end is accepted → completed, and queue is published → claimed by a worker.
Every run finished 200/200 with no failures. The same sweep can be started from the console
(Load test, **Sweep 1 · 2 · 4 · 8**; [form](screens/load-test-workers.png)), and **Compare runs**
shows it side by side ([screenshot](screens/load-test-compare.png), a 50-inquiry sweep started from
the console).

| sweep | workers | per second | p50 ms | p95 ms | p99 ms | queue p50 ms |
|---|---|---|---|---|---|---|
| 1 | 1 | 109.6 | 763 | 1081 | 1095 | 604 |
| 1 | 2 | 19.8 | 483 | 753 | 4071 | 392 |
| 1 | 4 | 19.7 | 271 | 2050 | 2072 | 205 |
| 1 | 8 | 18.4 | 150 | 323 | 4095 | 53 |
| 2 | 1 | 97.1 | 591 | 880 | 893 | 475 |
| 2 | 2 | 173.2 | 482 | 636 | 640 | 401 |
| 2 | 4 | 96.4 | 259 | 315 | 2061 | 161 |
| 2 | 8 | 24.5 | 278 | 2065 | 2144 | 182 |
| 3 | 1 | 106.0 | 840 | 1195 | 1204 | 723 |
| 3 | 2 | 93.1 | 283 | 376 | 2095 | 205 |
| 3 | 4 | 91.5 | 240 | 2074 | 2092 | 180 |
| 3 | 8 | 18.4 | 179 | 2079 | 6098 | 76 |

What it shows:

- **More workers cut the queue wait and the median.** Median queue wait fell from 475–723 ms
  with one worker to 53–182 ms with eight. Median end-to-end latency fell from 591–840 ms to
  150–278 ms. A worker spends about 20 ms on an inquiry, so one worker keeps up with the arrival
  rate, but inquiries wait in line behind each other.
- **Throughput here is set by the client and the emulator, not by the workers.** One client
  sending 8 at a time caps the arrival rate at about 100 a second. A run's throughput is
  completions divided by the time from first accept to last completion, so a single straggler
  stretches it. Stragglers come from the Pub/Sub emulator, which re-pushes a message after about
  2 seconds when a push lands on a worker that is still starting or busy. The p99 of about 2,000
  and 4,000 ms is that same 2-second step, and it appears more often with 8 workers. That
  explains throughput drops such as 18 per second; the worker tier was not overloaded.
- To measure capacity rather than latency, the client would have to send faster than the
  workers can process (`load_run.py` with more inquiries in flight, or several clients). In the
  cloud, Pub/Sub push and Cloud Run scaling replace the emulator and nginx; run the cloud sweep
  with `uv run leadpulse load sweep --cloud`.

Produced by `make bench` (scripts/bench_stack.py) on 2026-12-01 23:41 MST.

Setup: the docker compose stack (API, nginx, `worker` × N, Pub/Sub and Firestore
emulators, fake-gcs-server, Redis cache, Mailpit SMTP, fake extraction backend).
Each run sends 100 unique inquiries from 10 client
threads, alternating Aspen Court and Pine Court and four question mixes, then
waits until all are terminal. Latency is accepted → completed from the stored
timestamps.
Host: Darwin arm64, Python 3.15.2.

## Summary (median of the repeats)

| cache | workers | runs | completed | retried | median_throughput_per_s | median_p50_ms | median_p95_ms | worst_max_ms |
|---|---|---|---|---|---|---|---|---|
| redis | 1 | 3 | 300 | 0 | 44.97 | 586.0 | 2132.1 | 6086.4 |
| redis | 4 | 3 | 300 | 0 | 45.69 | 278.5 | 2057.6 | 11376.5 |
| off | 1 | 3 | 300 | 0 | 48.19 | 680.1 | 1074.9 | 2090.2 |
| off | 4 | 3 | 300 | 0 | 47.12 | 303.4 | 2071.8 | 2100.1 |

## Every run

| repeat | cache | workers | inquiries | completed | failed | retried | submit_seconds | total_seconds | throughput_per_s | p50_ms | p95_ms | max_ms |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | redis | 1 | 100 | 100 | 0 | 0 | 0.49 | 6.13 | 16.3 | 719.3 | 2132.1 | 6086.4 |
| 2 | redis | 1 | 100 | 100 | 0 | 0 | 0.29 | 2.07 | 48.28 | 586.0 | 897.8 | 2048.7 |
| 3 | redis | 1 | 100 | 100 | 0 | 0 | 0.36 | 2.22 | 44.97 | 446.2 | 2165.7 | 2176.2 |
| 1 | redis | 4 | 100 | 100 | 0 | 0 | 0.53 | 2.19 | 45.69 | 935.8 | 980.8 | 2092.6 |
| 2 | redis | 4 | 100 | 100 | 0 | 0 | 0.37 | 2.1 | 47.59 | 265.6 | 2057.6 | 2069.6 |
| 3 | redis | 4 | 100 | 100 | 0 | 0 | 0.43 | 11.44 | 8.74 | 278.5 | 2142.1 | 11376.5 |
| 1 | off | 1 | 100 | 100 | 0 | 0 | 0.29 | 2.07 | 48.19 | 664.2 | 1032.3 | 2059.4 |
| 2 | off | 1 | 100 | 100 | 0 | 0 | 0.28 | 2.11 | 47.42 | 680.1 | 2077.1 | 2090.2 |
| 3 | off | 1 | 100 | 100 | 0 | 0 | 0.29 | 1.35 | 74.24 | 747.8 | 1074.9 | 1098.6 |
| 1 | off | 4 | 100 | 100 | 0 | 0 | 0.32 | 2.15 | 46.51 | 623.6 | 2071.8 | 2100.1 |
| 2 | off | 4 | 100 | 100 | 0 | 0 | 0.37 | 2.08 | 48.01 | 228.0 | 301.2 | 2053.9 |
| 3 | off | 4 | 100 | 100 | 0 | 0 | 0.3 | 2.12 | 47.12 | 303.4 | 2076.7 | 2094.2 |

`cache=redis` is the normal setting: each worker builds its BM25 index once and
Redis holds search results, so an inquiry costs a few milliseconds of CPU.
`cache=off` rebuilds the index from the PDF for every search, a CPU-heavy
worst case that shows how the worker tier scales when it is the bottleneck.

Caveats: every container shares one laptop, and both emulators are single
processes, so these numbers show relative scaling of the worker tier, not cloud
performance. Each local worker serves pushes concurrently (Cloud Run's worker is
limited to one request per instance).

## Reading the numbers (written after the run above)

- Every run completed all 100 inquiries with no retries and no failures.
- Throughput sits near 45–48 inquiries/s for both 1 and 4 workers. The Pub/Sub emulator
  delivers pushes in rounds about 2 s apart (visible as the ~2.1 s p95/max values and in the
  nginx access log, where the burst arrives in two one-second clusters), so the emulator, not
  the worker tier, is the ceiling. The two slow outliers (6.1 s and 11.4 s) are single messages
  whose push was retried by the emulator.
- Four workers roughly halve the median latency (586 → 279 ms with Redis, 680 → 303 ms with
  the cache off), because pushes that arrive in the same round are processed in parallel.
- Real Cloud Run plus Pub/Sub has no 2 s delivery rounds, so throughput there is expected to
  be limited by `worker_limit` and per-request time instead; these local numbers are for
  comparing configurations, not for predicting cloud capacity.
