# Dataset folder

Place the IPL tweet CSV files here (they are **git-ignored** because they are large, ~510 MB total):

```
Data/
├── IPL_2020_tweets.csv
├── IPL_2021_tweets.csv
└── IPL_2022_tweets.csv
```

Each CSV must contain at least the `text` and `hashtags` columns (the Kaggle
"IPL Tweets" datasets already do).

If your files live somewhere else, point the producer at them with an env var:

```powershell
$env:TWEET_DATA_DIR = "D:\path\to\your\csvs"
```

See the main [README](../README.md) for full run instructions.
