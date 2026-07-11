import socket
import time
import pandas as pd
import json
import os

# ─── CONFIG ───────────────────────────────────────────────────────────────────
# Dataset location. Defaults to the local "Data" folder next to this script.
# Override with the TWEET_DATA_DIR environment variable if your CSVs live
# elsewhere, e.g.  set TWEET_DATA_DIR=D:\some\path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("TWEET_DATA_DIR", os.path.join(BASE_DIR, "Data"))
FILES    = [
    "IPL_2020_tweets.csv",
    "IPL_2021_tweets.csv",
    "IPL_2022_tweets.csv",
]
HOST     = "localhost"
PORT     = 9999
DELAY    = float(os.environ.get("TWEET_DELAY", "0.1"))   # seconds between tweets (lower = faster stream)
# Cap total tweets streamed so a demo run finishes quickly instead of pushing
# ~1M rows. Set MAX_TWEETS=0 to stream the entire dataset.
MAX_TWEETS = int(os.environ.get("MAX_TWEETS", "0"))
# Max rows read per CSV. A row cap keeps loading fast; the full 500 MB doesn't
# need to be parsed just to stream a demo sample. Set READ_CAP=0 for all rows.
READ_CAP = int(os.environ.get("READ_CAP", "80000"))
# ──────────────────────────────────────────────────────────────────────────────

def _read_one(path):
    """Read a tweet CSV robustly.

    The fast 'c' engine can hit "Buffer overflow / malformed input" on these
    scraped tweet files (embedded newlines inside quoted text), so we fall back
    to the slower but tolerant 'python' engine when that happens.
    """
    nrows = READ_CAP if READ_CAP > 0 else None
    common = dict(usecols=["text", "hashtags"], on_bad_lines='skip',
                  dtype=str, nrows=nrows)
    try:
        return pd.read_csv(path, engine='c', **common)
    except Exception as e:
        print(f"  [c-engine failed on {os.path.basename(path)}: {e}; "
              f"retrying with python engine]", flush=True)
        return pd.read_csv(path, engine='python', **common)


def load_tweets():
    dfs = []
    for f in FILES:
        path = os.path.join(DATA_DIR, f)
        if not os.path.exists(path):
            print(f"[skip] {path} not found", flush=True)
            continue
        try:
            df = _read_one(path)
        except Exception as e:
            print(f"[skip] failed to read {f}: {e}", flush=True)
            continue
        dfs.append(df)
        print(f"Loaded {f} — {len(df)} rows", flush=True)
    if not dfs:
        raise FileNotFoundError(
            f"No tweet CSVs found in {DATA_DIR}. "
            f"Place IPL_20XX_tweets.csv there or set TWEET_DATA_DIR."
        )
    combined = pd.concat(dfs, ignore_index=True)
    combined = combined.dropna(subset=["text"])
    combined["text"]     = combined["text"].astype(str).str.strip()
    combined["hashtags"] = combined["hashtags"].fillna("").astype(str).str.strip()
    combined = combined[combined["text"] != ""]
    # Shuffle so a capped run samples across all three seasons, then limit.
    combined = combined.sample(frac=1, random_state=42).reset_index(drop=True)
    if MAX_TWEETS > 0:
        combined = combined.head(MAX_TWEETS)
    print(f"\nTotal tweets to stream: {len(combined)}\n", flush=True)
    return combined

def stream_tweets(conn, tweets):
    """Stream tweets to a connected Spark socket continuously."""
    print("Streaming tweets...\n", flush=True)
    sent = 0
    cycle = 1
    
    while True:
        # Shuffle tweets for each cycle so it feels random over long periods
        shuffled = tweets.sample(frac=1, random_state=cycle).reset_index(drop=True)
        for _, row in shuffled.iterrows():
            payload = json.dumps({
                "text":     row["text"],
                "hashtags": row["hashtags"]
            }) + "\n"
            try:
                conn.sendall(payload.encode("utf-8"))
                sent += 1
                if sent % 500 == 0:
                    print(f"  ...streamed {sent} tweets", flush=True)
                time.sleep(DELAY)
            except (BrokenPipeError, ConnectionResetError,
                    ConnectionAbortedError, OSError):
                print(f"Client disconnected after {sent} tweets.", flush=True)
                return False
                
        print(f"\n[Producer] Reached end of dataset. Looping dataset (cycle {cycle})...", flush=True)
        cycle += 1


def main():
    # Bind ONCE and keep the server socket alive permanently so Spark can
    # reconnect after a crash without getting "Connection refused".
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((HOST, PORT))
    server.listen(5)
    print(f"Producer listening on {HOST}:{PORT} ...", flush=True)

    tweets = load_tweets()

    while True:
        print("\nWaiting for Spark to connect...", flush=True)
        try:
            conn, addr = server.accept()
        except KeyboardInterrupt:
            print("\nProducer stopped by user.", flush=True)
            break

        print(f"Spark connected from {addr}", flush=True)
        stream_tweets(conn, tweets)
        conn.close()

if __name__ == "__main__":
    main()