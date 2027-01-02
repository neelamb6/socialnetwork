# socialnetwork - volleyball highlights to Instagram and YouTube

> Docker: run everything as containers instead of cron. See [DOCKER.md](DOCKER.md) (`make docker-up`).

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
| `animate.py` | Animated videos from best plays with the free Wan 2.2 model (Hugging Face), by hand for now |
| `ig_reels.py` | Instagram poster: Reels, highlight Stories, photo carousels, animated Reels, daily schedule |
| `yt_posts.py` | YouTube poster: full videos from `inputs/`, Shorts from rally clips, daily schedule |
| `best_plays.py` | Finds the best single plays (smash, block, dive, saved dig) in full input videos and cuts 5-6 s clips into `outputs/plays/inprogress/` |
| `play_groups.py` | Sorts the play clips of the same person (player recognition, per game day) into `outputs/plays/players/<folder>/` |
| `ig_titles.tar.gz` | Title graphics, unpacked automatically on first run |

## Quick start with make
```
make            # list every command
make setup      # Ubuntu: ffmpeg, cloudflared, numpy, pillow, folders
make check      # what is installed / missing
make detect     # inputs -> rally clips   (make detect MIN_RALLY=20)
make detect DETECT_JOBS=3   # process 3 videos at the same time (default 2, 1 = one by one)
make status     # Instagram + YouTube queues
make ig-reel    # post next Reel          make ig-stories / ig-carousel / ig-animated
make yt-short   # next Short              make yt-video
make cron-install   # install the schedule in crontab.server
make logs       # watch all logs
```
Edit the times in `crontab.server`, then run `make cron-install` again. It replaces
the old volleyball cron lines (including hand-written ones) and keeps your other jobs.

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
python3 ig_reels.py post-status          # Reel Story: best play of the next Reel without a Story (none = no Story)
python3 ig_reels.py preview-carousel     # best dive/smash photos from the next clips
python3 ig_reels.py post-carousel
python3 ig_reels.py post-animated        # next video in outputs/animated/inprogress
python3 ig_reels.py install-schedule     # 10 Reels a day (macOS launchd)
```
Clips are posted untouched (original quality and colors). Covers are 9:16 with the
title and action inside the center 3:4 area so they look right on the profile grid.

### Freeze at the best play (`brain.py`)
The two Reels a day with the best smash, block or dive (`REEL_FREEZE_PER_DAY=2`) pause about 4 s just before the play
while a small card near the player flashes symbols, graphs, formulas or a game plan (random mix), then the play
happens. All other Reels stay untouched. `plan-freeze` compares the day's rallies at 4:20 and 15:05.
`make ig-freeze-preview` picks and builds them without posting, `make ig-freeze-post` posts the
best one now (both are also buttons on the phone page, Controls tab). Off: `REEL_FREEZE=0`.

## Best plays as Stories (`best_plays.py` + `ig_reels.py post-play`)
```
python3 -m pip install --user ultralytics   # once: free body-pose model
make plays            # scan new inputs -> outputs/plays/inprogress/<video>_play_03_smash.mp4 (+ .jpg)
make plays-list       # only print what it found
make plays-group      # sort clips into per-player folders (plays/players/)
make ig-play-preview  # build the next Story without posting
make ig-play          # post the next play as a Story, then move it to plays/posted
```
How plays are found: a fast motion scan of the whole video picks the busiest moments, then the
pose model checks each one. Only four kinds are kept:
- smash: hitting arm above the head at the net, and the ball leaves the hand fast
- block: both hands up at the net, and a fast ball actually hits the hands (a jump with no
  ball contact, or a jump set, is not a block)
- dive: body laid out with the hips down on the sand
- dig: very low stance with arms together

"At the net" means 2+ players behind the hitter, so serves (back line, nobody behind) and people
next to the camera are never picked; standing sets/free balls are ignored. Dives and digs only
count if a teammate plays the ball next (ball saved). For smashes and blocks a second free model
(YOLO11 `sports ball`, `yolo11s.pt`, ~19 MB, downloads once next to the script) follows the ball
for 0.8 s around the hit: a smash needs a jump and a ball that clearly leaves the hand fast, a block needs
a fast ball touching the hands (`PLAY_NEED_CONTACT=0` turns this off). Standing swings, tips and hits where
the ball was not clearly seen are dropped. The best 6 per video are kept (`PLAYS_PER_VIDEO`), ranked by
jump, reach and ball speed. Delete any clip (and its .jpg/.json) you
don't like before it posts.
Plays of the same person are also sorted into `outputs/plays/players/<day>_player_01/` (hard
links, no extra space, posting is unchanged), each with a `who.jpg` crop of the player. A small person
re-identification model (`people.py`, runs on the CPU) compares body, hair and clothes, so one person stays in one
folder across games and changing light. Per game day only: people change clothes, and faces are too small.
- Rename a folder to the person's name (`Sam`) and later plays that day keep going there.
- Same person in two folders, or a wrong one? Move the clips; the tool learns from the folder.
- `make plays-group` runs it by hand (it also runs after `make plays`); `PLAY_GROUPS=0` turns it off;
  `PLAYER_MATCH=0.18` (higher = fewer, bigger folders), `PLAYERS_MAX=18` (people playing on one day: with more folders
  than that, look-alikes are joined).

Each Story is a square, native-resolution crop on the player with a label (SMASH!, FULL LAYOUT,
BIG DIG...) and a slow-motion replay of the moment (`PLAY_REPLAY=0` to turn that off).
Clips are upright (1080x1920) and follow the player through the play, with the ball in the picture at the hit (when they are too far apart: a wider
view with blurred bars); the landscape original is kept in `outputs/plays/.wide/`.
`PLAY_SHAPE=landscape` saves the whole picture instead.

Settings in `ig_config.env`: `PLAYS_PER_VIDEO=6`, `PLAY_MIN_SCORE=2.0`, `PLAY_PRE=3.0`, `PLAY_POST=2.5`,
`PLAY_NEED_SAVE=1` (0 = keep dives/digs even when the ball wasn't saved).
When 2+ new videos are waiting, they are scanned at the same time: up to 4, fewer when the
server has under 8 CPU threads or under 6 GB of free memory (`PLAY_WORKERS=4` forces 4, 1 = one by one).
About 15-25 min per hour of video on a laptop CPU (the ball check adds ~10-15 s per smash/block).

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

## Running on the Ubuntu server
Layout used on the server (paths are found automatically from where the scripts live):
```
/home/samba/Documents/tools/socialnetwork/            <- this repo
/home/samba/Documents/tools/artifacts/volleyball/inputs
/home/samba/Documents/tools/artifacts/volleyball/outputs
```
The scripts look for `../artifacts/volleyball` next to the repo folder. To use other
folders, set `INPUT_DIR` / `OUTPUTS_ROOT` for the shell script, or `OUTPUTS_DIR` in
`ig_config.env` / `yt_config.env`.

Setup:
```
sudo apt install -y ffmpeg python3-pip git
python3 -m pip install --user numpy pillow
# cloudflared (Instagram needs a temporary public link to fetch each video)
curl -L -o /tmp/cloudflared.deb https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb
sudo dpkg -i /tmp/cloudflared.deb

cd /home/samba/Documents/tools/socialnetwork
./run_volley_highlights.sh               # inputs -> outputs/inprogress rally clips
python3 ig_reels.py install-schedule     # adds cron lines (crontab -l to check)
python3 yt_posts.py install-schedule
```

Instagram downloads every file from a public link. Without setup that is a free Cloudflare link, then litterbox.
New Cloudflare links can take 10+ minutes to start working, so in Docker the `link` container keeps one open all the
time (`docker compose logs link`). To not depend on those: make a free Cloudinary account, put
`CLOUDINARY_URL=cloudinary://<api_key>:<api_secret>@<cloud_name>` in `ig_config.env`, check with `./dock make ig-link-test`.
Files are deleted there after each post.

`install-schedule` uses cron on Linux and launchd on macOS; times are server local time
(`timedatectl` shows it). `remove-schedule` takes the lines out again.

YouTube sign-in on a server with no browser: from your laptop run
`ssh -L 8765:127.0.0.1:8765 samba@<server>`, then on the server run
`YT_AUTH_PORT=8765 python3 yt_posts.py auth` and open the printed link on your laptop.
Or sign in on the Mac and copy `yt_token.json` + `client_secret.json` to the server.

To also run the rally detector daily, add a cron line, e.g.
`0 2 * * * /home/samba/Documents/tools/socialnetwork/run_volley_highlights.sh >> /home/samba/Documents/tools/artifacts/volleyball/outputs/logs/detector.log 2>&1`

## Secrets
`ig_config.env`, `yt_config.env`, `client_secret.json` and `yt_token.json` are git-ignored.
Never commit them.

## Game day (daily.py)

1. Upload the day's videos to `inputs/` (phone: the upload page, `http://<server-ip>:8088`).
2. Every 30 minutes `daily.py process` picks up finished uploads (any video in `inputs/` is that day's game) and
   does, in this order: best plays, all game-day Stories, full video to YouTube, rallies. Then it deletes the video
   from `inputs/`. The index is `outputs/.daily/index.json`; `make day-status` shows it and what is running now.
3. Game-day Stories go up together, right after the plays of every uploaded video are cut, at any hour
   (`DAY_STORY_HOURS=7-23` would hold them overnight). Videos that arrive during the cutting are included.
   One per player (`play_groups.py`), never more than `DAY_STORY_MAX=9` per game day: folders that look like
   the same person are joined first, then the best leftover plays share the last Story.
   Reel Stories are separate: 2 hours before each Reel, a Story of that Reel's best play (`ig_reels.py post-status`).
4. Reels 10 a day, YouTube Shorts 10 a day, a photo carousel every 3 days (see `crontab.server`).

Upload page: set `UPLOAD_PASSWORD=...` in `ig_config.env`, then `make cron-install` (starts it at boot and
restarts it if it stops) or run `make upload-server`. From the phone: same Wi-Fi, open `http://<server-ip>:8088`.
