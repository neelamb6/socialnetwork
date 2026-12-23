# Run everything in Docker

One image does all the work: it cuts rallies and best plays, posts Reels, Stories and carousels to Instagram, posts YouTube videos and Shorts, and runs the phone upload page.
The image holds only the code and tools. Your videos and your secrets stay on the server and are mounted into the containers.

| Container | What it does |
|---|---|
| `scheduler` | Runs everything in `docker/crontab` (it replaces the host crontab) |
| `upload` | Phone upload and download page on `http://<server-ip>:8088` |
| `cli` | Runs one command when you ask for it: `./dock make ig-status` |

## Schedule (docker/crontab, America/Phoenix time)

| When | What |
|---|---|
| Every 30 min | Game day, in this order: best plays cut, all game-day Stories posted at once, full video to YouTube, rallies cut for Reels/Shorts, video deleted from `inputs/` |
| :10 and :40, 7:10-22:40 | Game-day Stories that are ready but not up yet (finished at night, or a post failed): all at once. At most 9 per game day |
| 2 h before each Reel, 6:00-19:30 | Reel Story: the best play of the Reel that is about to post (no smash, block, dive or dig = no Story) |
| 10 a day, 8:00-21:30 | Instagram Reels (30 in 3 days) |
| 10 a day, 8:15-21:45 | YouTube Shorts (30 in 3 days) |
| 19:05 every day | Photo carousel of dives and smashes, posted only once every 3 days |

## Server setup (once)

```bash
# 1. Install Docker (Ubuntu)
sudo apt install -y docker.io docker-compose-v2 docker-buildx
sudo usermod -aG docker $USER      # then log out and back in

# 2. Get the code (your secrets stay in this folder, git ignores them)
cd /home/samba/Documents/tools/socialnetwork && git pull

# 3. Paths and your user id
cp docker.env.example .env
id -u; id -g                       # put these in PUID / PGID in .env if they are not 1000

# 4. Build and start. This also removes the old host cron jobs so nothing posts twice.
make docker-up
```

The first build takes about 10 minutes and downloads around 2 GB, most of it the pose detector.
To build a small image without play detection, set `POSE=0` in `.env`. That image has no best plays, play Stories or carousel.

## Phone page: upload, controls, logs

Open `http://<server-ip>:8088` on your phone. With no `UPLOAD_PASSWORD` in `ig_config.env`, the page is open to devices on your home network only. Add `UPLOAD_PASSWORD=...` to require a password.

| Tab | What you can do |
|---|---|
| Upload | Send game videos to `inputs/`, see each one's status, download one or all |
| Controls | Run any step by hand and watch its output live |
| Schedule | Today's progress (Reels, Reel Stories, game-day Stories, Shorts vs limits, carousel due date, pauses) and every scheduled job with its times and next run |
| Logs | The last lines of daily, Instagram, YouTube and cron logs |

Controls buttons:

- Check (safe): Instagram status, YouTube status, game-day status, tools and config.
- Preview (posts nothing): next Reel with its cover, the game-day Stories, the photo carousel, next YouTube Short. The built video or photos play right on the page. You can remove carousel photos you don't like before posting.
- Process: run game day now, cut rallies only, cut best plays only.
- Post now (asks first): a Reel, a Story (skips the 90-minute wait), the carousel (ignores the every-3-days rule), a Short, a full YouTube video.
- Fix: resume Instagram after a pause.

The buttons use the same locks as the schedule (`locks.py`). A posting button waits its turn and shows what it is waiting for; "Cut" buttons say so when the game-day run is already doing the work. Locks end with their job, so a restart is never needed to clear one.
Manual Reels and Shorts count toward the 10-a-day limits.

## Everyday commands (run from the repo folder)

```bash
make docker-ps                 # are the containers running?
make docker-logs               # live output (Ctrl-C to stop)
./dock make status             # Instagram + YouTube queues
./dock make day-status         # each input video: rallies / plays / YouTube done?
./dock make ig-reel            # post one Reel now
./dock make day-story          # post the next of today's best-play Stories now
./dock make ig-carousel        # post the carousel now
./dock make yt-short           # post one Short now
./dock make day                # run the game-day steps now
./dock make ig-resume          # clear a pause after an Instagram error
./dock shell                   # a shell inside the image
tail -f ../artifacts/volleyball/outputs/logs/*.log
```

After changing `docker/crontab` or the code, or after `git pull`, run `make docker-restart`.
After changing `ig_config.env` or `yt_config.env`, you do not need to restart, because each job reads them fresh.

## YouTube sign-in

Your existing `yt_token.json` is used as it is. If you ever need to sign in again:

```bash
# on your laptop
ssh -L 8765:127.0.0.1:8765 samba@<server>
# on the server, in the repo folder
./dock yt-auth                 # open the printed link on your laptop
```

## Local run on the Mac (Docker Desktop)

```bash
cd /Users/samba/Documents/scripts          # wherever the repo is
cp docker.env.example .env                 # set ARTIFACTS=/Users/samba/Documents/artifacts and CONFIG=<this folder>
docker compose build
./dock make detect                         # one-off commands, same as on the server
docker compose up -d scheduler upload      # or the full schedule on the Mac
```

Run the scheduler on only one machine at a time. Otherwise both machines post.

## Notes

- Times follow `TZ` in `.env` (default America/Phoenix), even if the server clock is set to UTC.
- Inside the containers, paths are always `/app/artifacts/volleyball/...`. An `OUTPUTS_DIR` line in `ig_config.env` is ignored there.
- The pose detector runs on the CPU, so the GTX 950M is not needed and no NVIDIA driver is required.
- To go back to the host cron: `make docker-down && make cron-install`.

## Animated videos (free)

`animate.py` takes the best smash, block, dive or dig from `outputs/plays`, uses the frame just before
the contact, and has the free Wan 2.2 model on Hugging Face animate it (about 3.5 s, smoothed to 30 fps
at 720p). The clip and a caption go to `outputs/animated/inprogress`. Not scheduled yet: make and post
by hand (`./dock make anim`, check the clip, then `./dock make ig-animated`).

1. Make a free account at huggingface.co, then a token at https://huggingface.co/settings/tokens
   (type "Read").
2. Add it to `ig_config.env`: `HF_TOKEN=hf_...`
3. Rebuild once (the image needs `gradio_client`): `docker compose up -d --build`
4. Try it: `./dock make anim-status`, then `./dock make anim` (or Controls > Make an animated video).

A free account has about 5 GPU minutes a day, which is about one clip. When it runs out, the run stops;
try again later. Each play is animated only once. Your own videos also work:
drop any `.mp4` (and a `.txt` caption) into `outputs/animated/inprogress`.

## Instagram token expired?

Posting pauses with "the Instagram token expired". Get a new token from Meta (Graph API Explorer, or your
app's Instagram API setup page), then:

```bash
./dock make ig-token          # paste the token when asked
```

It is turned into the longest-lasting token Meta allows and saved in `ig_config.env`. Posting resumes
by itself. With `FB_APP_ID` and `FB_APP_SECRET` in `ig_config.env` (Meta app > App settings > Basic), a
short token becomes a 60-day one, and with Facebook Login it becomes a Page token that does not expire.
Every morning at 6:45 `check-token` renews Instagram Login tokens and warns 10 days before expiry
(Schedule tab, ig_reels.log).
