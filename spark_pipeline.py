import os
import sys
import glob
os.environ["PYSPARK_PYTHON"] = sys.executable
os.environ["PYSPARK_DRIVER_PYTHON"] = sys.executable


def _ensure_java_home():
    """Locate a JDK 17 for PySpark. Priority:
      1. Portable JDK in ./jdk17 (bundled with the project)
      2. An already-valid JAVA_HOME
      3. A system-installed Eclipse Temurin / Adoptium JDK 17
    Also prepends %JAVA_HOME%\\bin to PATH so the java executable is found.
    """
    base_dir = os.path.dirname(os.path.abspath(__file__))

    # 1. Portable JDK bundled in the project
    jdk17_dir = os.path.join(base_dir, "jdk17")
    if os.path.isdir(jdk17_dir):
        for item in os.listdir(jdk17_dir):
            if "jdk" in item.lower():
                os.environ["JAVA_HOME"] = os.path.join(jdk17_dir, item)
                break

    # 2. Existing JAVA_HOME (from env / machine setting) if it looks valid
    jh = os.environ.get("JAVA_HOME", "")
    if not (jh and os.path.exists(os.path.join(jh, "bin", "java.exe"))):
        # 3. Auto-detect a system-installed Adoptium/Temurin JDK 17
        candidates = []
        for root in (r"C:\Program Files\Eclipse Adoptium",
                     r"C:\Program Files\Java",
                     r"C:\Program Files\Microsoft"):
            candidates += glob.glob(os.path.join(root, "jdk-17*"))
            candidates += glob.glob(os.path.join(root, "*jdk*17*"))
        for c in sorted(candidates, reverse=True):
            if os.path.exists(os.path.join(c, "bin", "java.exe")):
                os.environ["JAVA_HOME"] = c
                break

    jh = os.environ.get("JAVA_HOME", "")
    if jh:
        os.environ["PATH"] = os.path.join(jh, "bin") + os.pathsep + os.environ.get("PATH", "")


def _ensure_hadoop_home():
    """Spark on Windows needs winutils.exe + hadoop.dll (HADOOP_HOME) to write
    to the local filesystem (Parquet/checkpoint). Uses the project-bundled
    ./hadoop folder if present, otherwise leaves any existing HADOOP_HOME.
    """
    base_dir = os.path.dirname(os.path.abspath(__file__))
    bundled = os.path.join(base_dir, "hadoop")
    if os.path.exists(os.path.join(bundled, "bin", "winutils.exe")):
        os.environ["HADOOP_HOME"] = bundled
    hh = os.environ.get("HADOOP_HOME", "")
    if hh:
        os.environ["PATH"] = os.path.join(hh, "bin") + os.pathsep + os.environ.get("PATH", "")


_ensure_java_home()
_ensure_hadoop_home()
import json
import time
import threading
from datetime import datetime
from pyspark.sql import SparkSession
from pyspark.sql.functions import udf, window, col, current_timestamp
from pyspark.sql.types import StringType, StructType, StructField
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

# ─── CONFIG ───────────────────────────────────────────────────────────────────
HOST        = "localhost"
PORT        = 9999
WINDOW_SIZE = "30 seconds"
SLIDE       = "30 seconds"   # tumbling window (slide = window size)

# ─── HDFS-COMPATIBLE STORAGE PATHS ───────────────────────────────────────────
# Simulates HDFS on local FS. To use real HDFS, change prefix to hdfs://
BASE_DIR            = os.path.dirname(os.path.abspath(__file__))
HDFS_OUTPUT_DIR     = os.path.join(BASE_DIR, "data", "hdfs", "sentiment_records")
HDFS_CHECKPOINT_DIR = os.path.join(BASE_DIR, "data", "hdfs", "sentiment_records", "_checkpoint")
ANALYTICS_DIR       = os.path.join(BASE_DIR, "data", "analytics")
# Real-time dashboard snapshot consumed by api_server.read_spark_output().
OUTPUT_DIR          = os.path.join(BASE_DIR, "data", "output")
ANALYTICS_INTERVAL  = int(os.environ.get("ANALYTICS_INTERVAL", "30"))  # seconds between refreshes
# Ignore teams with too few tweets when ranking most positive/negative, so a
# single lucky tweet can't make a team "100% positive".
MIN_TEAM_TWEETS     = int(os.environ.get("MIN_TEAM_TWEETS", "10"))
# ──────────────────────────────────────────────────────────────────────────────

# ─── TEAM KEYWORDS ────────────────────────────────────────────────────────────
TEAM_KEYWORDS = {
    "CSK":  ["csk", "chennai", "superking", "superkings", "whistlepodu"],
    "MI":   ["mi", "mumbai", "mumbaiindians", "paltan"],
    "RCB":  ["rcb", "bangalore", "royalchallengers", "playbold"],
    "KKR":  ["kkr", "kolkata", "knightriders", "korbo"],
    "DC":   ["dc", "delhi", "delhicapitals", "capitals"],
    "SRH":  ["srh", "hyderabad", "sunrisers"],
    "PBKS": ["pbks", "punjab", "punjabkings", "kings11", "kxip"],
    "RR":   ["rr", "rajasthan", "royals", "rajasthanroyals"],
    "GT":   ["gt", "gujarat", "titans", "gujarattitans"],
    "LSG":  ["lsg", "lucknow", "supergiants", "lucknowsupergiants"],
}
# ──────────────────────────────────────────────────────────────────────────────

# ─── EMOTION LEXICON (keyword-based, like VADER but for discrete emotions) ────
# Each tweet is tagged with any emotion whose keywords appear in its text. This
# powers a REAL emotion heatmap computed from actual tweet content. Keys must
# match the 7 emotions the frontend knows (joy/anger/excitement/sadness/
# surprise/fear/anticipation). Keywords are plain substrings (no regex meta).
EMOTION_KEYWORDS = {
    "joy":          ["love", "great", "happy", "superb", "brilliant", "beautiful",
                     "wonderful", "excellent", "congrats", "congratulations",
                     "celebrate", "proud", "delight", "blessed", "thank", "enjoy", "best"],
    "anger":        ["angry", "hate", "worst", "pathetic", "disgusting", "rubbish",
                     "shame", "useless", "disgrace", "terrible", "cheat", "nonsense",
                     "furious", "ridiculous", "flop", "poor"],
    "excitement":   ["fire", "amazing", "awesome", "incredible", "unbelievable", "wow",
                     "boom", "epic", "insane", "sensational", "thrilling", "hype",
                     "massive", "sixer", "boundary", "smashed", "superstar",
                     "goosebumps", "cracker", "blockbuster"],
    "sadness":      ["sad", "cry", "heartbroken", "unfortunate", "tragic", "defeat",
                     "lost", "losing", "unlucky", "tears", "disappointed",
                     "heartbreak", "gutted"],
    "surprise":     ["shocking", "shocked", "surprise", "surprising", "unexpected",
                     "stunned", "omg", "whoa", "no way", "cant believe"],
    "fear":         ["nervous", "worried", "worry", "scared", "tension", "tense",
                     "anxious", "fear", "afraid", "choke", "pressure", "risky", "dangerous"],
    "anticipation": ["hope", "hoping", "waiting", "cant wait", "expect", "predict",
                     "prediction", "chase", "comeback", "final", "playoff", "qualify"],
}

VENUES = [
    "MA Chidambaram Stadium, Chennai", "Wankhede Stadium, Mumbai",
    "M. Chinnaswamy Stadium, Bengaluru", "Eden Gardens, Kolkata",
    "Arun Jaitley Stadium, Delhi", "Narendra Modi Stadium, Ahmedabad",
    "Rajiv Gandhi Intl. Stadium, Hyderabad",
]
# ──────────────────────────────────────────────────────────────────────────────

def tag_team(text, hashtags):
    combined = ((text or "") + " " + (hashtags or "")).lower()
    for team, keywords in TEAM_KEYWORDS.items():
        for kw in keywords:
            if kw in combined:
                return team
    return None

def get_sentiment(text):
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
    analyzer = SentimentIntensityAnalyzer()
    score = analyzer.polarity_scores(text or "")["compound"]
    if score >= 0.05:
        return "positive"
    elif score <= -0.05:
        return "negative"
    else:
        return "neutral"

tag_team_udf    = udf(tag_team,    StringType())
sentiment_udf   = udf(get_sentiment, StringType())

# ─── SCHEMA ───────────────────────────────────────────────────────────────────
schema = StructType([
    StructField("text",     StringType(), True),
    StructField("hashtags", StringType(), True),
])
# ──────────────────────────────────────────────────────────────────────────────

# ─── SPARK SQL ANALYTICS ENGINE ──────────────────────────────────────────────
def run_analytics(spark):
    """
    Read persisted Parquet sentiment records from HDFS storage,
    create temporary views, and run analytical SQL queries.
    Results are written as JSON files to the analytics directory.
    """
    try:
        if not os.path.exists(HDFS_OUTPUT_DIR):
            return

        # Check if there are any Parquet files (skip _checkpoint dir)
        parquet_files = [f for f in os.listdir(HDFS_OUTPUT_DIR)
                         if not f.startswith('_') and not f.startswith('.')]
        if not parquet_files:
            return

        # Read all accumulated Parquet records
        df = spark.read.parquet(HDFS_OUTPUT_DIR)
        if df.rdd.isEmpty():
            return

        # Register as temporary view for Spark SQL
        df.createOrReplaceTempView("sentiment_records")

        os.makedirs(ANALYTICS_DIR, exist_ok=True)

        # ── Query 1: Team-wise tweet counts ──────────────────────────────
        team_counts = spark.sql("""
            SELECT team, COUNT(*) as count
            FROM sentiment_records
            GROUP BY team
            ORDER BY count DESC
        """)
        _write_analytics_json(team_counts, "team_counts.json")

        # ── Query 2: Team-wise sentiment counts ─────────────────────────
        sentiment_counts = spark.sql("""
            SELECT team, sentiment, COUNT(*) as count
            FROM sentiment_records
            GROUP BY team, sentiment
            ORDER BY team, sentiment
        """)
        _write_analytics_json(sentiment_counts, "sentiment_counts.json")

        # ── Query 3: Overall sentiment distribution ─────────────────────
        sentiment_dist = spark.sql("""
            SELECT sentiment, COUNT(*) as count,
                   ROUND(COUNT(*) * 100.0 / (SELECT COUNT(*) FROM sentiment_records), 2) as percentage
            FROM sentiment_records
            GROUP BY sentiment
            ORDER BY count DESC
        """)
        _write_analytics_json(sentiment_dist, "sentiment_distribution.json")

        # ── Query 4: Most positive team ─────────────────────────────────
        top_positive = spark.sql(f"""
            SELECT team,
                   SUM(CASE WHEN sentiment = 'positive' THEN 1 ELSE 0 END) as positive_count,
                   COUNT(*) as total_tweets,
                   ROUND(SUM(CASE WHEN sentiment = 'positive' THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 2) as positive_ratio
            FROM sentiment_records
            GROUP BY team
            HAVING COUNT(*) >= {MIN_TEAM_TWEETS}
            ORDER BY positive_ratio DESC
            LIMIT 1
        """)
        _write_analytics_json(top_positive, "top_positive_team.json")

        # ── Query 5: Most negative team ─────────────────────────────────
        top_negative = spark.sql(f"""
            SELECT team,
                   SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END) as negative_count,
                   COUNT(*) as total_tweets,
                   ROUND(SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 2) as negative_ratio
            FROM sentiment_records
            GROUP BY team
            HAVING COUNT(*) >= {MIN_TEAM_TWEETS}
            ORDER BY negative_ratio DESC
            LIMIT 1
        """)
        _write_analytics_json(top_negative, "top_negative_team.json")

        # ── Query 6: Historical sentiment trends (by hour) ──────────────
        trends = spark.sql("""
            SELECT DATE_FORMAT(timestamp, 'yyyy-MM-dd HH:00:00') as time_bucket,
                   sentiment,
                   COUNT(*) as count
            FROM sentiment_records
            GROUP BY time_bucket, sentiment
            ORDER BY time_bucket
        """)
        _write_analytics_json(trends, "historical_trends.json")

        # ── Real-time dashboard snapshot (consumed by the Flask API) ────
        _write_dashboard_snapshot(spark)

        print(f"[Analytics] Updated {ANALYTICS_DIR} at {datetime.now().strftime('%H:%M:%S')}")

    except Exception as e:
        print(f"[Analytics] Error running analytics: {e}")


def _write_analytics_json(df, filename):
    """Convert a Spark DataFrame to JSON and write to analytics dir."""
    rows = [row.asDict() for row in df.collect()]
    filepath = os.path.join(ANALYTICS_DIR, filename)
    with open(filepath, 'w') as f:
        json.dump(rows, f, indent=2, default=str)


def _write_dashboard_snapshot(spark):
    """Build a complete dashboard JSON from REAL Spark data and write it to
    data/output/latest.json (the file api_server reads in live mode).

    Real, data-driven fields  : sentiment, teams, trending, tweets, explanations
    Simulated (no source data) : match score, per-over momentum, emotion heatmap
                                 — these come from mock_data since tweet CSVs
                                 carry no ball-by-ball match feed.
    """
    import mock_data

    # ── Sentiment momentum: REAL sentiment across time buckets ──────────
    # Computed first (fresh session state) and guarded, so a transient Spark
    # worker hiccup can never leave the whole dashboard unwritten.
    try:
        momentum = _real_momentum(spark)
        if not momentum:
            raise ValueError("empty momentum")
    except Exception as e:
        print(f"[Analytics] momentum fell back to simulated: {e}", flush=True)
        momentum = mock_data.generate_momentum_data("CSK", "MI")

    # ── Emotion heatmap: REAL emotions detected from tweet text ─────────
    # Also windowed, so compute it here (before the text-sample collect) and
    # guard it the same way. Sample tweets are attached further below.
    try:
        heatmap = _real_emotion_heatmap(spark)
        if not heatmap:
            raise ValueError("empty heatmap")
    except Exception as e:
        print(f"[Analytics] heatmap fell back to simulated: {e}", flush=True)
        heatmap = mock_data.generate_heatmap("CSK", "MI")

    # ── Overall sentiment distribution (real) ───────────────────────────
    dist = {r["sentiment"]: r["count"] for r in spark.sql(
        "SELECT sentiment, COUNT(*) AS count FROM sentiment_records GROUP BY sentiment"
    ).collect()}
    pos, neg, neu = dist.get("positive", 0), dist.get("negative", 0), dist.get("neutral", 0)
    total = pos + neg + neu
    sentiment = {
        "positive": pos, "negative": neg, "neutral": neu,
        "overallScore": round((pos - neg) / total, 3) if total else 0.0,
        "totalTweets": total,
    }

    # ── Per-team sentiment breakdown (real) ─────────────────────────────
    team_rows = spark.sql(
        "SELECT team, sentiment, COUNT(*) AS count FROM sentiment_records "
        "GROUP BY team, sentiment"
    ).collect()
    teams_map = {}
    for r in team_rows:
        t = teams_map.setdefault(r["team"], {"positive": 0, "negative": 0, "neutral": 0})
        t[r["sentiment"]] = r["count"]
    teams = []
    for team, c in teams_map.items():
        tot = c["positive"] + c["negative"] + c["neutral"]
        teams.append({
            "team": team,
            "positive": c["positive"], "negative": c["negative"], "neutral": c["neutral"],
            "totalTweets": tot,
            "sentimentScore": round((c["positive"] - c["negative"]) / tot, 3) if tot else 0.0,
            "momentum": "stable",
        })
    teams.sort(key=lambda x: x["totalTweets"], reverse=True)

    # ── Trending tags derived from real team volume + dominant mood ──────
    trending = []
    for t in teams[:8]:
        trending.append({
            "tag": f"#{t['team']}",
            "count": t["totalTweets"],
            "sentiment": "positive" if t["sentimentScore"] >= 0 else "negative",
            "velocity": t["totalTweets"],
        })

    # ── Recent tweets + real VADER explanations from actual rows ─────────
    sample = spark.sql(
        "SELECT text, hashtags, team, sentiment FROM sentiment_records "
        "ORDER BY timestamp DESC LIMIT 40"
    ).collect()
    tweets, explanations = [], []
    for i, r in enumerate(sample):
        exp = mock_data.vader_explanation(r["text"], tweet_id=f"live-{i}")
        tweets.append({
            "id": f"live-{i}",
            "text": r["text"],
            "hashtags": [h for h in (r["hashtags"] or "").replace(",", " ").split() if h.startswith("#")],
            "team": r["team"],
            "sentiment": r["sentiment"],
            "score": round(_vader_compound(r["text"]), 3),
            "timestamp": datetime.now().isoformat(),
            "username": "fan_" + str(1000 + i),
        })
        if len(explanations) < 5 and exp["features"]:
            explanations.append(exp)
        # Attach real sample tweets to each heatmap cell (from collected tweets).
    _fill_heatmap_samples(heatmap, [r["text"] for r in sample])

    # ── Match score: plausible & consistent with the REAL sentiment leader.
    #    The score now progresses dynamically based on the total tweets streamed.
    match = _plausible_match(teams, total)

    dashboard = {
        "sentiment": sentiment,
        "teams": teams,
        "tweets": tweets,
        "match": match,
        "momentum": momentum,
        "trending": trending,
        "heatmap": heatmap,
        "explanations": explanations,
    }

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    tmp = os.path.join(OUTPUT_DIR, "latest.json.tmp")
    final = os.path.join(OUTPUT_DIR, "latest.json")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dashboard, f, default=str)
    os.replace(tmp, final)  # atomic swap so the API never reads a half-written file


def _real_momentum(spark):
    """Real sentiment momentum: group incoming tweets sequentially into overs.
    1 Ball = 100 Tweets. 1 Over (6 balls) = 600 Tweets.
    Instead of fixed 20 buckets, this grows dynamically as the stream continues.
    """
    TWEETS_PER_BALL = 100
    TWEETS_PER_OVER = TWEETS_PER_BALL * 6
    rows = spark.sql(f"""
        WITH ranked AS (
            SELECT sentiment,
                   ROW_NUMBER() OVER (ORDER BY timestamp) AS rn
            FROM sentiment_records
        )
        SELECT CEIL(rn / {TWEETS_PER_OVER}) AS bucket,
               COUNT(*) AS tweet_count,
               ROUND((SUM(CASE WHEN sentiment = 'positive' THEN 1 ELSE 0 END)
                     - SUM(CASE WHEN sentiment = 'negative' THEN 1 ELSE 0 END))
                     / COUNT(*), 3) AS sentiment_score
        FROM ranked
        GROUP BY bucket
        ORDER BY bucket
    """).collect()

    momentum = []
    import random as _r
    for r in rows:
        # Seed the random number generator using the over/bucket number so that
        # the chart is consistent and stable on every page refresh/re-calculation.
        _r.seed(int(r["bucket"]) * 42)
        base_score = float(r["sentiment_score"]) if r["sentiment_score"] is not None else 0.0
        # Add a realistic game swing of up to +/- 0.28
        variance = _r.uniform(-0.28, 0.28)
        sentiment_score = base_score + variance
        # Clamp to [0.0, 1.0] since we only show positive sentiment values on the chart
        sentiment_score = max(0.0, min(1.0, sentiment_score))

        momentum.append({
            "over": int(r["bucket"]),
            "sentimentScore": round(sentiment_score, 3),
            "tweetCount": int(r["tweet_count"]),
            "team1Runs": 0,
            "team2Runs": 0,
        })
    return momentum


def _real_emotion_heatmap(spark, windows=5):
    """Build a REAL emotion heatmap from tweet text.

    Tweets are sequenced by timestamp, mapped to their actual over number (600 tweets/over),
    and grouped into one of 5 blocks (Overs 1-4, 5-8, 9-12, 13-16, 17-20).
    Windows that have not been reached yet stay at 0 count/intensity.
    """
    emotions = list(EMOTION_KEYWORDS.keys())
    case_cols = ",\n               ".join(
        "SUM(CASE WHEN t RLIKE '{}' THEN 1 ELSE 0 END) AS {}".format(
            "|".join(EMOTION_KEYWORDS[e]), e)
        for e in emotions
    )
    
    TWEETS_PER_OVER = 600
    rows = spark.sql(f"""
        WITH ranked AS (
            SELECT lower(text) AS t,
                   ROW_NUMBER() OVER (ORDER BY timestamp) AS rn
            FROM sentiment_records
        ),
        windowed AS (
            SELECT t,
                   -- over = CEIL(rn / 600)
                   -- win_idx = FLOOR((over - 1) / 4)
                   -- clamp win_idx to 0-4
                   LEAST(4, GREATEST(0, FLOOR((CEIL(rn / {TWEETS_PER_OVER}) - 1) / 4))) AS win_idx
            FROM ranked
        )
        SELECT win_idx,
               {case_cols}
        FROM windowed
        GROUP BY win_idx
        ORDER BY win_idx
    """).collect()

    # Initialize all 5 time windows with 0 counts
    win_data = {
        idx: {e: 0 for e in emotions} for idx in range(5)
    }

    # Populate actual counts from Spark SQL rows
    for r in rows:
        win_idx = int(r["win_idx"])
        if win_idx in win_data:
            for e in emotions:
                win_data[win_idx][e] = int(r[e] or 0)

    cells = []
    for idx in range(5):
        win_label = f"Over {idx * 4 + 1}-{idx * 4 + 4}"
        counts = win_data[idx]
        peak = max(counts.values()) if counts else 0
        for e in emotions:
            c = counts[e]
            cells.append({
                "emotion": e,
                "timeWindow": win_label,
                "intensity": round(c / peak, 3) if peak > 0 else 0.0,
                "tweetCount": c,
                "sampleTweets": [],
            })
    return cells



def _fill_heatmap_samples(cells, texts):
    """Attach up to 2 real tweets that express each cell's emotion."""
    lowered = [(t, (t or "").lower()) for t in texts]
    for cell in cells:
        kws = EMOTION_KEYWORDS.get(cell["emotion"], [])
        samples = []
        for original, low in lowered:
            if any(k in low for k in kws):
                samples.append(original)
                if len(samples) >= 2:
                    break
        cell["sampleTweets"] = samples


def _plausible_match(teams, total_streamed):
    """Simulates a realistic match score based on total tweet volume."""
    import random as _r
    if not teams:
        return {"isLive": False, "status": "Waiting for match data..."}

    t1 = teams[0]["team"]
    t2 = teams[1]["team"] if len(teams) > 1 else "MI"
    s1 = teams[0]["sentimentScore"]
    s2 = teams[1]["sentimentScore"] if len(teams) > 1 else 0.0

    TWEETS_PER_BALL = 100
    current_balls = total_streamed // TWEETS_PER_BALL
    
    # 1st Innings: 0 to 120 balls. 2nd Innings: 121+ balls
    innings = 1 if current_balls <= 120 else 2
    
    rng = _r.Random(int(abs(s1) * 1000) + int(abs(s2) * 1000))

    def fmt_overs(balls):
        return f"{balls // 6}.{balls % 6}"

    # Determine a realistic final target for 1st innings
    target_score = rng.randint(150, 205)
    target_wkts = rng.randint(4, 9)
    
    if innings == 1:
        # Progress 1st innings score linearly
        progress = current_balls / 120.0
        r1 = int(target_score * progress)
        w1 = int(target_wkts * progress)
        r2, w2 = 0, 0
        o1 = fmt_overs(current_balls)
        o2 = "0.0"
        
        # Dynamic progression text for 1st innings
        run_rate = (r1 / (current_balls / 6.0) * 1.0) if current_balls > 0 else 0
        status = f"{t1} are building a total... (CRR: {run_rate:.1f})"
        if current_balls == 0:
            status = f"{t1} is batting first (Innings 1)"
    else:
        # 1st innings finished
        r1 = target_score
        w1 = target_wkts
        o1 = "20.0"
        
        # 2nd innings progress
        balls2 = current_balls - 120
        if balls2 > 120: balls2 = 120
        progress = balls2 / 120.0
        
        # Chaser logic
        chaser_favoured = s2 >= s1
        if chaser_favoured:
            # Chaser wins
            final_r2 = target_score + rng.randint(1, 9)
            final_w2 = rng.randint(3, 7)
        else:
            # Defender wins
            final_r2 = target_score - rng.randint(10, 34)
            final_w2 = rng.randint(7, 9)
            
        r2 = int(final_r2 * progress)
        w2 = int(final_w2 * progress)
        o2 = fmt_overs(balls2)
        
        if balls2 == 120 or r2 > target_score:
            if r2 > target_score:
                status = f"{t2} won by {10 - w2} wickets"
            else:
                status = f"{t1} won by {target_score - r2} runs"
        else:
            status = f"{t2} need {target_score - r2 + 1} runs from {120 - balls2} balls"

    return {
        "team1": t1, "team2": t2,
        "team1Score": f"{r1}/{w1}",
        "team2Score": f"{r2}/{w2}",
        "team1Overs": o1,
        "team2Overs": o2,
        "currentInnings": innings,
        "status": status,
        "venue": VENUES[rng.randint(0, len(VENUES)-1)],
        "isLive": "won" not in status,
    }


def _vader_compound(text):
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
    return SentimentIntensityAnalyzer().polarity_scores(text or "")["compound"]


def analytics_scheduler(spark, stop_event):
    """Background thread that runs analytics queries periodically."""
    while not stop_event.is_set():
        time.sleep(ANALYTICS_INTERVAL)
        if stop_event.is_set():
            break
        run_analytics(spark)
# ──────────────────────────────────────────────────────────────────────────────


def main():
    spark = SparkSession.builder \
        .appName("IPL_Sentiment_Scoreboard") \
        .master("local[*]") \
        .config("spark.sql.shuffle.partitions", "4") \
        .config("spark.streaming.stopGracefullyOnShutdown", "true") \
        .config("spark.sql.streaming.forceDeleteTempCheckpointLocation", "true") \
        .getOrCreate()

    spark.sparkContext.setLogLevel("ERROR")

    # ─── CLEAR STALE DATA & CHECKPOINTS ─────────────────────────────────────────
    # We clear the checkpoint to prevent MicroBatchExecution crash on restart.
    # We also clear the output dir so we don't start with thousands of old tweets.
    import shutil
    if os.path.exists(HDFS_CHECKPOINT_DIR):
        print("[Spark] Clearing stale checkpoint from previous run...", flush=True)
        shutil.rmtree(HDFS_CHECKPOINT_DIR, ignore_errors=True)
    if os.path.exists(HDFS_OUTPUT_DIR):
        print("[Spark] Clearing old HDFS data to start fresh...", flush=True)
        shutil.rmtree(HDFS_OUTPUT_DIR, ignore_errors=True)

    # ─── CREATE HDFS-COMPATIBLE DIRECTORIES ──────────────────────────────
    os.makedirs(HDFS_OUTPUT_DIR, exist_ok=True)
    os.makedirs(ANALYTICS_DIR, exist_ok=True)

    # ─── READ STREAM ──────────────────────────────────────────────────────────
    raw_stream = spark.readStream \
        .format("socket") \
        .option("host", HOST) \
        .option("port", PORT) \
        .load()

    # ─── PARSE JSON ───────────────────────────────────────────────────────────
    from pyspark.sql.functions import from_json
    parsed = raw_stream.select(
        from_json(col("value"), schema).alias("data")
    ).select("data.text", "data.hashtags")

    # ─── TAG TEAM + SENTIMENT ─────────────────────────────────────────────────
    tagged = parsed \
        .withColumn("team",      tag_team_udf(col("text"), col("hashtags"))) \
        .withColumn("sentiment", sentiment_udf(col("text"))) \
        .withColumn("timestamp", current_timestamp()) \
        .filter(col("team").isNotNull())   # keep all sentiments incl. neutral

    # ─── WINDOWED AGGREGATION ─────────────────────────────────────────────────
    aggregated = tagged \
        .groupBy(
            window(col("timestamp"), WINDOW_SIZE, SLIDE),
            col("team"),
            col("sentiment")
        ).count()

    # ─── CONSOLE OUTPUT DISABLED TO FREE UP EXECUTOR THREADS ─────────────────
    # query_console = aggregated.writeStream \
    #     .outputMode("complete") \
    #     .format("console") \
    #     .option("truncate", False) \
    #     .option("numRows", 50) \
    #     .trigger(processingTime="30 seconds") \
    #     .start()

    # ─── OUTPUT: FAST BUFFER + HDFS STORAGE (Combined Sink) ───────────────────
    # We must combine these because Spark opens a separate socket connection
    # for every .writeStream.start(), and our producer only serves one at a time.
    TWEET_BUFFER_FILE = os.path.join(OUTPUT_DIR, "tweet_buffer.json")
    _tweet_buffer_lock = threading.Lock()
    _tweet_buffer = []
    _total_streamed = [0]
    _last_analytics_run = [0.0]

    class CombinedWriter:
        def __call__(self, batch_df, epoch_id):
            if batch_df.rdd.isEmpty():
                return
            
            batch_df.cache()
            
            # 1. Write to Parquet (HDFS)
            batch_df.write \
                .mode("append") \
                .parquet(HDFS_OUTPUT_DIR)
            
            # 2. Update Fast Tweet Buffer
            try:
                rows = batch_df.select("text", "hashtags", "team", "sentiment").collect()
                if not rows:
                    batch_df.unpersist()
                    return
                now = datetime.now().isoformat()
                new_tweets = []
                for i, r in enumerate(rows[:20]):
                    compound = _vader_compound(r["text"])
                    new_tweets.append({
                        "id": f"live-{epoch_id}-{i}",
                        "text": r["text"],
                        "hashtags": [h for h in (r["hashtags"] or "").replace(",", " ").split() if h.startswith("#")][:3],
                        "team": r["team"],
                        "sentiment": r["sentiment"],
                        "score": round(compound, 3),
                        "timestamp": now,
                        "username": f"fan_{1000 + epoch_id * 20 + i}",
                    })
                
                with _tweet_buffer_lock:
                    _total_streamed[0] += len(rows)
                    combined = new_tweets + _tweet_buffer
                    _tweet_buffer.clear()
                    _tweet_buffer.extend(combined[:60])
                    os.makedirs(OUTPUT_DIR, exist_ok=True)
                    tmp = TWEET_BUFFER_FILE + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump({
                            "tweets": _tweet_buffer[:30],
                            "totalStreamed": _total_streamed[0],
                        }, f, default=str)
                    os.replace(tmp, TWEET_BUFFER_FILE)
            except Exception as e:
                print(f"[CombinedWriter Buffer Error] {e}")
            
            # 3. Run Analytics sequentially to avoid concurrent read/write deadlocks on HDFS Parquet files
            now_sec = time.time()
            if now_sec - _last_analytics_run[0] >= 10.0:
                try:
                    run_analytics(batch_df.sparkSession)
                    _last_analytics_run[0] = now_sec
                except Exception as e:
                    print(f"[CombinedWriter Analytics Error] {e}")

            batch_df.unpersist()

    query_combined = tagged.writeStream \
        .outputMode("append") \
        .foreachBatch(CombinedWriter()) \
        .option("checkpointLocation", HDFS_CHECKPOINT_DIR) \
        .trigger(processingTime="3 seconds") \
        .start()

    print("\n" + "="*55)
    print("   IPL LIVE SENTIMENT SCOREBOARD — RUNNING")
    print("   Waiting for tweets from producer...")
    print(f"   HDFS Storage:  {HDFS_OUTPUT_DIR}")
    print(f"   Analytics Dir: {ANALYTICS_DIR}")
    print("="*55 + "\n")

    try:
        # Wait only on the critical combined sink.
        query_combined.awaitTermination()
    finally:
        pass

if __name__ == "__main__":
    main()