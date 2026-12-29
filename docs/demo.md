# The demo: the whole platform on your computer

One command starts the platform on your computer. A few small steps then show what it does. This page says what
you need, what to type, what to say and where to look.

There are two sizes:

| Command | What runs |
|---|---|
| `make demo` | the two source databases with invented data, the lake (MinIO), Airflow, and one run of the nightly pipeline: bronze, silver, gold |
| `make demo-full` | the same, plus change data capture (Debezium, Kafka, the applier), Prometheus and Grafana |

`make demo-down` removes it. The demo has a kind cluster of its own (`data-stack-demo`) and a kubeconfig of its own
in `.demo/`. It neither reads nor changes your current `kubectl` context, and it does not touch other clusters.

## What you need

- Linux, or Windows with WSL2. It was not tried on macOS: the check of the free memory reads `/proc`.
- Docker, [uv](https://docs.astral.sh/uv/), `make`, `curl`, `sha256sum`, and Python 3.11 or newer with PyYAML.
  The scripts download kind, Helm and `kubectl` themselves, in the versions of the repository.
- Internet, to download images and packages. `make demo-full` also needs `quay.io`.
- Free memory and disk:

| | `make demo` | `make demo-full` |
|---|---|---|
| Memory that the containers reserve, at the busiest moment | about 5.5 GiB | about 9.4 GiB |
| Memory that they may use at most | about 11 GiB | about 17 GiB |
| Free memory the command asks for | 7 GiB | 11 GiB |
| Free disk the command asks for | 40 GiB | 50 GiB |

The first two lines are the sum of the requests and limits in the charts (`values-local.yaml`); nobody has measured
the real use yet: the demo ran in CI, with 4 CPUs, and never on a laptop. The other two are what `make demo` checks before it creates anything. When there is less it
stops and says so; `DEMO_SKIP_CHECKS=1 make demo` tries anyway.

## Start it before people arrive

```bash
make demo          # or: make demo-full
```

Start well before the presentation. The first time it builds all images, and the Rust ones take the longest. The
only times measured so far are from a CI runner with 4 CPUs, not from a laptop:

| Part | Seconds |
|---|---|
| Create the cluster | 40 to 50 |
| Build the two Rust images, without a cache | about 740 |
| Install the databases and the lake | 47 to 67 |
| Install Airflow | 63 to 84 |
| One run of the pipeline | 226 |
| Install CDC (`make demo-full`) | 142 |

If it stops, read the last line, solve that and **run the same command again**. It continues where it stopped, and it
changes nothing when everything runs already. `make demo-full` after `make demo` adds what is missing.

When it is ready, open the web pages in a second terminal and leave it open:

```bash
make demo-ui       # Ctrl-C closes them
```

| Page | Address | User | Password |
|---|---|---|---|
| Airflow | <http://localhost:8080> | `admin` | `admin`, only on this local cluster |
| Grafana (full) | <http://localhost:3001> | `admin` | a new one for each demo; `make demo-ui` prints it |

If another program has one of the ports: `DEMO_AIRFLOW_PORT=8081 DEMO_GRAFANA_PORT=3002 make demo-ui`.

## The script

Each command prints one thing and ends with a line "Look at".

### 1. Where the data is born

```bash
make demo-source
```

*Say:* "This is a shop. Orders are in PostgreSQL, parcels are in MySQL. The two know nothing of each other. People
ask questions that need both."
*Look at:* one order with its items, and the parcels of the other database.

### 2. The nightly pipeline

Show Airflow, the DAG `commerce__lake_daily`, tab *Graph*.

*Say:* "Every night the platform copies the tables as they are: bronze. It cleans and checks them: silver. Then it
calculates the numbers that people use: gold. Airflow only decides what runs when. The work runs in containers of
its own, on three engines: DuckDB, Spark and Rust. The pipeline is one YAML file."
*Look at:* the order of the tasks, and that all are green.

### 3. The result

```bash
make demo-gold
```

*Say:* "Sales per day, best products, deliveries on time. What counts as a sale or a refund is written in one page,
and these tables follow it." The page is [business-rules.md](business-rules.md).
*Look at:* the day with only a refund: it is negative, because a refund counts on the day it was paid back.

### 4. A mistake in the source

```bash
make demo-break-row
```

*Say:* "Now something goes wrong in the shop: a coupon is larger than the order. The database accepts it, because
the sum is still correct. The total is negative, and it would make our sales wrong."
*Look at:* `grand_total`, before and after.

```bash
make demo-run
```

*Say:* "We do not wait for the night." The run takes a few minutes. Show it in Airflow meanwhile.

```bash
make demo-quarantine
make demo-quality
```

*Say:* "The order is not in silver, so it is not in the numbers either. It is not lost: it is in the quarantine, with
the reason. And for every run we keep what each rule found."
*Look at:* `_rejection_reason`, then the line of the new run with one violated check. `make demo-gold` shows the
sales without that order.

You can break three orders, one per `make demo-break-row`. A fourth is refused: with more than 1% bad orders the
pipeline would stop on purpose, because then something larger is wrong.

### 5. Without waiting for the night (full)

```bash
make demo-change-order
```

*Say:* "Some tables cannot wait for the night. Here somebody adds a coupon to an order. Nobody starts a job: the
platform reads the change from the log of the database."
*Look at:* the seconds between the commit in PostgreSQL and the lake.

### 6. How we know that it works (full)

Show Grafana, *Dashboards*, folder *Data stack*.

*Say:* "One dashboard for the pipelines, one for the changes. Alerts watch the same numbers."
*Look at:* *Pipelines*: the last runs. *CDC*: how far behind the connectors and the applier are. A new demo has
little history, so set the time range to the last 15 or 30 minutes.

## What is not shown yet

- **Charts for business users.** The demo shows the gold tables in the terminal. There is a
  [dashboard on them](../analytics/README.md#dashboards), but the demo does not install Trino and Metabase, which it needs.
- **An alert that reaches a person.** The alerts exist, but they are not sent to anybody.
- **AWS.** The demo is local. The databases and the shop are simulated.

## Clean up

```bash
make demo-down
```

It deletes the cluster with all its data, the images that the demo added to Docker, and its files in `.demo/`. It
keeps the build cache of Docker, the tools in `k8s/.bin`, and images that existed before. An image that already had
the tag `dev` was built again with the code of now, and stays.

## When something goes wrong

| What you see | What to do |
|---|---|
| `there is a kind cluster data-stack-demo that this demo did not create` | `DEMO_CLUSTER=another-name make demo` |
| `the cluster ... does not answer` after the computer restarted | wait a minute and try again; if it stays so, `make demo-down` and `make demo` |
| pods stop with `too many open files` | `sudo sysctl fs.inotify.max_user_instances=512` |
| a task in Airflow is yellow (`up for retry`) | wait: the demo lets Airflow try it again |
| something else | `KUBECONFIG=.demo/kubeconfig k8s/.bin/kubectl get pods -A` shows what runs |

## How it is tested

The scripts are in [e2e/demo/](../e2e/demo/demo.sh). CI runs them on kind: the [batch test](../e2e/README.md) starts the
demo and goes through steps 1 to 4, and the [CDC test](../e2e/cdc/README.md) runs step 5 and installs Prometheus and
Grafana. Not covered there: both halves together on one computer, the check of free memory and disk, and `make demo-ui`
against a real cluster.
