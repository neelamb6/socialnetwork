# socialnetwork - volleyball highlights to Instagram and YouTube

Turns long phone recordings of volleyball games into rally clips, then posts them
to Instagram (Reels, Stories, carousels) and YouTube (videos and Shorts).
Everything runs locally with Python 3 and ffmpeg. No AI service is needed.

## Folders
```
volleyball/
  inputs/                 full game videos
  outputs/inprogress/     rally clips waiting to be posted
  outputs/posted/         clips already posted as Instagram Reels
  outputs/animated/       AI-animated videos (inprogress -> posted)
```

## Scripts
| File | What it does |
|---|---|
| `volley_highlights.py` | Tracks the ball and cuts long rallies (20 s+, starting with the serve) into `<video>_rally_XX.mp4` |
| `run_volley_highlights.sh` | Runs the detector on every video in `inputs/` and writes clips to `outputs/inprogress/` |
| `ig_reels.py` | Instagram poster: Reels, highlight Stories, photo carousels, animated Reels, daily schedule |
| `yt_posts.py` | YouTube poster: full videos from `inputs/`, Shorts from rally clips, daily schedule |
| `ig_titles.tar.gz` | Title graphics, unpacked automatically on first run |

## Install
```
brew install ffmpeg                    # Ubuntu: sudo apt install ffmpeg
python3 -m pip install --user numpy pillow
python3 -m pip install --user ultralytics   # only for post-carousel (pose detection)
```

## Instagram (`ig_reels.py`)
```
cp ig_config.example.env ig_config.env   # fill IG_USER_ID and IG_ACCESS_TOKEN
python3 ig_reels.py status
python3 ig_reels.py preview 2            # build covers/captions without posting
python3 ig_reels.py post-next            # post next rally as a Reel, then move it to posted/
python3 ig_reels.py post-status          # highlight Stories for the next rally
python3 ig_reels.py preview-carousel     # best dive/smash photos from the next clips
python3 ig_reels.py post-carousel
python3 ig_reels.py post-animated        # next video in outputs/animated/inprogress
python3 ig_reels.py install-schedule     # 5 Reels a day (macOS launchd)
```
Clips are posted untouched (original quality and colors). Covers are 9:16 with the
title and action inside the center 3:4 area so they look right on the profile grid.

## YouTube (`yt_posts.py`)
One-time setup in Google Cloud: create a project, enable YouTube Data API v3,
configure the Google Auth platform (External, add yourself as test user, then
Publish app), create a Desktop app OAuth client and save the JSON as
`client_secret.json` next to the script.
```
cp yt_config.example.env yt_config.env
python3 yt_posts.py auth            # browser sign-in, saves yt_token.json
python3 yt_posts.py preview-short
python3 yt_posts.py post-short      # next rally clip -> vertical 1080x1920 Short
python3 yt_posts.py post-video      # next full video from inputs/ (uploaded untouched)
python3 yt_posts.py status
python3 yt_posts.py install-schedule
```
Nothing is moved by the YouTube script; uploads are tracked in `outputs/.yt_work/history.json`.

## Secrets
`ig_config.env`, `yt_config.env`, `client_secret.json` and `yt_token.json` are git-ignored.
Never commit them.
