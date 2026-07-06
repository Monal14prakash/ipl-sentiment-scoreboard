# 🏏 IPL Pulse — Real-Time Sentiment Scoreboard

A Big Data Technologies (BDT) project that streams IPL tweets through **Apache
Spark Structured Streaming**, scores each tweet's sentiment with **VADER**,
persists results to a Parquet-based "HDFS" store, runs **Spark SQL** analytics,
and serves everything to a live **React** dashboard.

```
 IPL tweet CSVs                                      React dashboard (Vite, :5173)
       │                                                        ▲
       ▼                                                        │ HTTP (poll every few s)
 tweet_producer.py ──TCP socket:9999──►  spark_pipeline.py      │
 (streams tweets)                        (PySpark + VADER UDF)   │
                                              │                  │
                    ┌─────────────────────────┼──────────────┐  │
                    ▼                          ▼              ▼  │
        data/hdfs (Parquet store)   data/analytics (Spark   data/output
        "HDFS" persistence           SQL result JSON)        (latest.json)
                                              │                  │
                                              └──────►  api_server.py (Flask :5000)
                                                        serves REST API ────────────┘
```

> **No paid APIs required.** The tweets come from local CSV files (the Kaggle
> "IPL Tweets" datasets), not the live X/Twitter API.

---

## What's real vs simulated

In **live mode** the dashboard is essentially fully data-driven. Every panel is
computed from the real tweets via Spark/VADER, **except** the match scoreline —
a cricket score genuinely can't be derived from tweet text, so it is synthetic
but kept *consistent with the real data* (top-2 teams by real volume, and the
team with better real fan sentiment is favoured to win).

| Panel | Source |
|---|---|
| Sentiment Gauge / Fan Mood | ✅ Real — VADER over Spark |
| Team Comparison / Team Battle | ✅ Real — per-team sentiment |
| Live Tweet Stream | ✅ Real — actual tweets + VADER label |
| Sentiment Momentum | ✅ Real — sentiment across time buckets |
| Trending Topics | ✅ Real — team tweet volumes |
| Emotion Heatmap | ✅ Real — keyword emotion detection on tweet text |
| Explainable AI (SHAP-style) | ✅ Real — VADER per-word lexicon impacts |
| Historical Analytics | ✅ Real — Spark SQL over the Parquet store |
| Live Match scoreline | ⚙️ Synthetic but sentiment-consistent |

---

## Prerequisites

| Tool | Version used | Notes |
|---|---|---|
| Python | 3.10 | 3.10.x recommended for PySpark 3.5 |
| Node.js | 18+ (built on 22) | for the React frontend |
| Java JDK | **17** | required by PySpark (live mode only) |
| winutils | Hadoop 3.3.x | **Windows only** — needed for Spark to write Parquet |

> You can run a **mock demo without Java/Spark at all** (see below). Java +
> winutils are only needed for the real streaming pipeline.

---

## 1. Get the dataset

Download the IPL tweet CSVs (Kaggle "IPL 2020/2021/2022 Tweets") and place them in
the `Data/` folder:

```
Data/IPL_2020_tweets.csv
Data/IPL_2021_tweets.csv
Data/IPL_2022_tweets.csv
```

Each CSV needs at least `text` and `hashtags` columns. (Files elsewhere? set
`TWEET_DATA_DIR`.) See [Data/README.md](Data/README.md).

## 2. Install dependencies

```bash
# Backend (Python)
pip install -r requirements.txt

# Frontend (Node)
cd frontend
npm install
cd ..
```

## 3. Java + winutils (live mode only)

**Windows**
```powershell
# JDK 17 (sets JAVA_HOME automatically)
winget install EclipseAdoptium.Temurin.17.JDK
```
Then get `winutils.exe` **and** `hadoop.dll` for Hadoop 3.3.x (e.g. from the
community repo `cdarlint/winutils`, folder `hadoop-3.3.6/bin`) and drop them into
a project-local folder:
```
hadoop/bin/winutils.exe
hadoop/bin/hadoop.dll
```
`spark_pipeline.py` auto-detects both `JAVA_HOME` (installed JDK 17) and this
`hadoop/` folder — no manual env vars needed. A full Hadoop/HDFS cluster is
**not** required; the pipeline simulates HDFS on the local filesystem via Parquet.

**Linux / macOS**
```bash
sudo apt install openjdk-17-jdk      # Debian/Ubuntu
brew install openjdk@17              # macOS
```
No winutils needed on Linux/macOS.

---

## Running

### Option A — Mock demo (fast, no Java/Spark)

```bash
python api_server.py                 # MOCK_MODE defaults to true → :5000
cd frontend && npm run dev           # dashboard on :5173
```
Open http://localhost:5173. All panels render with simulated data — great for a
quick UI demo.

### Option B — Full real pipeline (4 terminals)

```bash
# Terminal 1 — stream the dataset over a socket
python tweet_producer.py

# Terminal 2 — Spark: VADER sentiment → Parquet "HDFS" → Spark SQL analytics
python spark_pipeline.py

# Terminal 3 — API in LIVE mode (serves real Spark output)
#   Windows PowerShell:
$env:MOCK_MODE="false"; python api_server.py
#   Linux/macOS:
MOCK_MODE=false python api_server.py

# Terminal 4 — frontend
cd frontend && npm run dev
```

Give it ~40–60 s (one 30 s streaming window + the first analytics cycle) for the
first real numbers. Until then the API falls back to mock so nothing looks broken.
The dashboard auto-refreshes and the tweet totals climb as more data streams in.

---

## Configuration (environment variables)

| Variable | Default | Component | Purpose |
|---|---|---|---|
| `MOCK_MODE` | `true` | api_server | `false` = serve real Spark output |
| `TEAM1` / `TEAM2` | `CSK` / `MI` | api_server | teams for mock generators |
| `TWEET_DATA_DIR` | `./Data` | tweet_producer | folder holding the CSVs |
| `MAX_TWEETS` | `5000` | tweet_producer | cap tweets streamed (`0` = all) |
| `TWEET_DELAY` | `0.1` | tweet_producer | seconds between tweets |
| `READ_CAP` | `80000` | tweet_producer | max rows read per CSV |
| `ANALYTICS_INTERVAL` | `30` | spark_pipeline | seconds between analytics refreshes |
| `MIN_TEAM_TWEETS` | `10` | spark_pipeline | min tweets to rank most +/- team |

---

## Project structure

```
├── tweet_producer.py     # streams Data/*.csv over TCP socket 9999
├── spark_pipeline.py     # PySpark streaming + VADER + Parquet "HDFS" + Spark SQL
├── api_server.py         # Flask REST API (mock or live)
├── mock_data.py          # simulated data + real VADER explanation helper
├── demo_spark_sql.py     # standalone Spark SQL demo (for evaluators)
├── requirements.txt      # pinned Python deps
├── Data/                 # place IPL CSVs here (git-ignored)
├── data/                 # generated at runtime: hdfs/ analytics/ output/ (git-ignored)
└── frontend/             # React + Vite dashboard
    └── src/
        ├── App.tsx
        ├── hooks/useApi.ts
        └── components/Dashboard/*   # all the panels
```

---

## Troubleshooting

- **`java.net.ConnectException: Connection refused`** — start `tweet_producer.py`
  **before** `spark_pipeline.py`; the producer must be listening first.
- **`HADOOP_HOME and hadoop.home.dir are unset` / Parquet write fails (Windows)** —
  missing winutils; add `hadoop/bin/winutils.exe` + `hadoop.dll` (see step 3).
- **`Java gateway process exited` / `JAVA_HOME` not set** — install JDK 17 and
  restart the terminal so `JAVA_HOME` is picked up.
- **Dashboard shows "Start the API server"** — the Flask API on :5000 isn't
  running, or CORS/host mismatch. Confirm `python api_server.py` is up.
- **API reachable from browser but not from a script** — on Windows use
  `127.0.0.1:5000` (not `localhost`, which may resolve to IPv6).

---

## Tech stack

Python · Apache Spark (PySpark 3.5) Structured Streaming · VADER · Parquet · Spark
SQL · Flask · React · TypeScript · Vite · Recharts · Framer Motion
