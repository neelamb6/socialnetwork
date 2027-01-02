# Makefile - every command in one place.   Run `make` or `make help` to list them.
#
# Paths default to the server layout next to this repo:
#   <repo>/../artifacts/volleyball/{inputs,outputs}
# Override on the command line, e.g.  make detect MIN_RALLY=20

SHELL      := /bin/bash
REPO       := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
ROOT       ?= $(abspath $(REPO)/../artifacts/volleyball)
INPUTS     ?= $(ROOT)/inputs
OUTPUTS    ?= $(ROOT)/outputs
LOGS       := $(OUTPUTS)/logs
PY         ?= $(shell command -v python3)
# flock (Linux) stops two detector/plays runs overlapping; macOS has none, so run without it
FLOCK      := $(shell command -v flock)
LOCKDIR    ?= /tmp
LOCK_WAIT  := $(if $(FLOCK),$(FLOCK) -w 7200 $(LOCKDIR)/$(if $(filter /tmp,$(LOCKDIR)),volley_,)detect.lock,)
LOCK_SKIP  := $(if $(FLOCK),$(FLOCK) -n $(LOCKDIR)/$(if $(filter /tmp,$(LOCKDIR)),volley_,)detect.lock,)
# where ig_config.env / yt_config.env / tokens live (Docker: /config)
CONF       ?= $(or $(CONFIG_DIR),$(REPO))
IG         := $(PY) $(REPO)/ig_reels.py
YT         := $(PY) $(REPO)/yt_posts.py
MIN_RALLY  ?= 15
N          ?= 2
VIDEO      ?=

export OUTPUTS_DIR := $(OUTPUTS)
export INPUT_DIR   := $(INPUTS)
export OUTPUTS_ROOT:= $(OUTPUTS)

.DEFAULT_GOAL := help
.PHONY: help setup setup-pose check status queue logs \
        detect detect-force detect-one detect-list \
        ig-status ig-preview ig-freeze-preview ig-freeze-post ig-reel ig-stories ig-stories-again \
        ig-carousel-preview ig-carousel ig-animated anim anim-status ig-token ig-token-check ig-link-test ig-resume \
        plays plays-list plays-force plays-group plays-regroup plays-queue ig-play-preview ig-play \
        yt-auth yt-auth-ssh yt-auth-link yt-auth-code yt-token-check yt-status yt-short-preview yt-short yt-video \
        cron-show cron-install cron-remove update day day-story day-story-preview day-story-scheduled day-status upload-server \
        docker-build docker-up docker-down docker-restart docker-logs docker-ps docker-check

help: ## list all commands
	@awk 'BEGIN{FS=":.*## "} /^##@/{printf "\n\033[1m%s\033[0m\n",substr($$0,5)} /^[a-zA-Z_-]+:.*## /{printf "  make %-20s %s\n",$$1,$$2}' $(MAKEFILE_LIST)
	@echo; echo "  Paths: inputs=$(INPUTS)"; echo "         outputs=$(OUTPUTS)"

##@ Setup
setup: ## install ffmpeg, cloudflared, python packages (Ubuntu)
	sudo apt install -y ffmpeg python3-pip git
	command -v cloudflared >/dev/null || { curl -L -o /tmp/cloudflared.deb https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb && sudo dpkg -i /tmp/cloudflared.deb; }
	$(PY) -m pip install --user numpy pillow
	mkdir -p $(INPUTS) $(OUTPUTS)/inprogress $(OUTPUTS)/posted $(OUTPUTS)/animated/inprogress $(LOGS)

setup-pose: ## install pose + ball detectors for carousels and plays (ultralytics, big download)
	$(PY) -m pip install --user ultralytics

check: ## check tools, folders and config files
	@for t in ffmpeg cloudflared $(PY); do printf "%-14s" "$$(basename $$t)"; command -v $$t >/dev/null && echo ok || echo MISSING; done
	@$(PY) -c "import numpy" 2>/dev/null && echo "numpy         ok" || echo "numpy         MISSING"
	@$(PY) -c "import PIL"   2>/dev/null && echo "pillow        ok" || echo "pillow        MISSING"
	@$(PY) -c "import ultralytics" 2>/dev/null && echo "ultralytics   ok" || echo "ultralytics   missing (only for carousels)"
	@$(PY) $(REPO)/brain.py --check 2>/dev/null || echo "freeze cards  MISSING (python3 -m pip install matplotlib)"
	@for f in ig_config.env yt_config.env client_secret.json yt_token.json; do printf "%-20s" $$f; [ -f $(CONF)/$$f ] && echo found || echo missing; done
	@for d in $(INPUTS) $(OUTPUTS)/inprogress $(OUTPUTS)/posted; do printf "%-6s %s\n" "$$( [ -d $$d ] && echo ok || echo MISSING)" $$d; done

update: ## git pull the latest scripts
	cd $(REPO) && git pull

##@ Overview
status: ig-status yt-status ## Instagram + YouTube status

queue: ## list clips waiting in inprogress
	@ls -1tr $(OUTPUTS)/inprogress | grep -i '_rally_' || echo "(empty)"
	@echo "$$(ls $(OUTPUTS)/inprogress | grep -ci '_rally_') clip(s) waiting, $$(ls $(OUTPUTS)/posted 2>/dev/null | grep -ci '_rally_.*mp4$$') posted"

logs: ## follow all logs live (Ctrl-C to stop)
	@mkdir -p $(LOGS); touch $(LOGS)/{ig_reels,ig_status,detector,youtube}.log; tail -n 20 -F $(LOGS)/*.log

##@ Rally detector  (inputs -> outputs/inprogress)
detect: ## cut rallies from new videos (MIN_RALLY=15)
	@mkdir -p $(LOGS)
	$(LOCK_SKIP) /bin/bash $(REPO)/run_volley_highlights.sh --min-rally $(MIN_RALLY)

detect-force: ## re-process every video, even ones already done
	FORCE=1 $(LOCK_SKIP) /bin/bash $(REPO)/run_volley_highlights.sh --min-rally $(MIN_RALLY)

detect-list: ## only list rallies of VIDEO=... (no cutting)
	@[ -n "$(VIDEO)" ] || { echo "usage: make detect-list VIDEO=/path/IMG_1234.MOV"; exit 1; }
	$(PY) $(REPO)/volley_highlights.py "$(VIDEO)" --min-rally $(MIN_RALLY) --no-cut

##@ Best plays  (inputs -> outputs/plays/inprogress, smash / block / dive / saved-dig clips)
plays: ## find best plays in new input videos and cut short clips
	$(LOCK_WAIT) $(PY) $(REPO)/best_plays.py

plays-list: ## only list the best plays it would cut (VIDEO=name optional)
	$(PY) $(REPO)/best_plays.py $(VIDEO) --list

plays-force: ## re-scan videos already scanned
	$(PY) $(REPO)/best_plays.py $(VIDEO) --force

plays-group: ## sort play clips into per-player folders (outputs/plays/players/)
	$(PY) $(REPO)/play_groups.py

plays-regroup: ## forget the auto player folders and sort again (renamed folders are kept)
	$(PY) $(REPO)/play_groups.py --redo

plays-queue: ## list play clips waiting to be posted
	@ls -1tr $(OUTPUTS)/plays/inprogress 2>/dev/null | grep mp4 || echo "(empty)"

##@ Instagram
ig-status: ## queue, posts today, token check
	$(IG) status

ig-preview: ## build N Reels (cover+caption) without posting (N=2)
	$(IG) preview $(N)

ig-freeze-preview: ## pick and build today's freeze Reels (the 2 best plays), no posting
	$(IG) preview-freeze

ig-freeze-post: ## post the best freeze Reel that is waiting, ahead of the queue (2 a day at most)
	$(IG) post-freeze

ig-reel: ## post the next rally as a Reel, then move it to posted
	$(IG) post-next

ig-stories: ## post highlight Stories for the next rally
	$(IG) post-status

ig-stories-again: ## post the Stories again for the same rally
	$(IG) post-status --again

ig-carousel-preview: ## pick best dive/smash photos (check .ig_work/_carousel)
	$(IG) preview-carousel

ig-carousel: ## post the photo carousel
	$(IG) post-carousel

ig-animated: ## post next video from outputs/animated/inprogress
	$(IG) post-animated

anim: ## make an animated video from a best play (free Wan 2.2 model, needs HF_TOKEN)
	$(PY) $(REPO)/animate.py make

anim-status: ## animated videos: token, plays to use, made today, waiting
	$(PY) $(REPO)/animate.py status

ig-play-preview: ## build the next best-play Story (no posting)
	$(IG) preview-play

ig-play: ## post the next best play as a Story (N=2 for two)
	$(IG) post-play $(if $(filter command line,$(origin N)),$(N),1)

ig-token: ## paste a new Instagram token: made long-lived / Page token, saved, posting resumed
	@read -rp "Paste the new Instagram access token: " T && printf '%s\n' "$$T" | $(IG) set-token -

ig-token-check: ## token expiry (renews Instagram Login tokens)
	$(IG) check-token

ig-link-test: ## check Instagram can download files from this server (Cloudflare link + backup)
	$(IG) link-test

ig-resume: ## clear the pause after fixing a token/blocked error
	rm -f $(OUTPUTS)/.ig_work/.paused $(OUTPUTS)/.ig_work/.backoff && echo "Instagram posting resumed"

##@ Game day (daily.py)
day: ## run the game-day steps now: best plays, all Stories, YouTube video, rallies, delete finished inputs
	$(PY) $(REPO)/daily.py process
day-story: ## post all game-day Stories that are waiting (9 at most per game day)
	$(PY) $(REPO)/daily.py post-story --now
day-story-preview: ## list the game-day Stories and build the first one, without posting
	$(PY) $(REPO)/daily.py preview-story
day-story-scheduled: ## (cron) post game-day Stories that are ready but not up yet
	$(PY) $(REPO)/daily.py post-story
day-status: ## each input video: rallies / plays / YouTube done?  today's Stories
	$(PY) $(REPO)/daily.py status
upload-server: ## phone upload page on http://<server-ip>:8088 (needs UPLOAD_PASSWORD)
	$(PY) $(REPO)/upload_server.py

##@ YouTube
yt-auth: ## sign in to Google (needs a browser on this machine)
	$(YT) auth

yt-auth-ssh: ## sign in from a server: first run  ssh -L 8765:127.0.0.1:8765 <server>
	YT_AUTH_PORT=8765 $(YT) auth

yt-status: ## YouTube sign-in, queue, last uploads, recent log
	$(YT) status

yt-auth-link: ## sign in from any browser: prints a link, then  make yt-auth-code URL='<address>'
	$(YT) auth-link

yt-auth-code:
	$(YT) auth-code "$(URL)"

yt-token-check: ## warn in errors.log if the Google sign-in is expired or about to expire
	$(YT) check-token

yt-short-preview: ## make the vertical Short for the next clip (no upload)
	$(YT) preview-short

yt-short: ## upload the next rally clip as a Short
	$(YT) post-short

yt-video: ## upload the next full video from inputs
	$(YT) post-video

##@ Schedule (cron)
cron-show: ## show current crontab
	@crontab -l 2>/dev/null || echo "(no crontab)"

cron-install: ## install crontab.server (replaces old volleyball lines, keeps other jobs)
	@mkdir -p $(LOGS)
	@( crontab -l 2>/dev/null | sed '/# >>> volleyball >>>/,/# <<< volleyball <<</d' | grep -vE 'ig_reels\.py|yt_posts\.py|run_volley_highlights\.sh|daily\.py|upload_server\.py'; \
	   echo "# >>> volleyball >>>"; sed -e 's|@REPO@|$(REPO)|g' -e 's|@LOGS@|$(LOGS)|g' -e 's|@PY@|$(PY)|g' -e 's|@MIN_RALLY@|$(MIN_RALLY)|g' $(REPO)/crontab.server $(if $(FLOCK),,| sed -E 's#/usr/bin/flock -[nw] ([0-9]+ )?/tmp/volley_detect\.lock ##'); \
	   echo "# <<< volleyball <<<" ) | crontab -
	@echo "Installed. Server time now: $$(date)"; crontab -l | sed -n '/# >>> volleyball/,/# <<< volleyball/p'

cron-remove: ## remove only the volleyball cron entries
	@crontab -l 2>/dev/null | sed '/# >>> volleyball >>>/,/# <<< volleyball <<</d' | crontab - && echo "Removed volleyball cron entries"

##@ Docker  (instead of cron: everything runs in containers, see DOCKER.md)
docker-build: ## build the image (POSE=0 for a small image without play detection)
	docker compose build

docker-up: ## start scheduler + upload page (removes the old host cron lines first)
	@crontab -l 2>/dev/null | grep -q '>>> volleyball >>>' && { echo "Removing old host cron jobs so nothing posts twice"; $(MAKE) --no-print-directory cron-remove; } || true
	docker compose up -d --build scheduler link upload
	@docker compose ps

docker-down: ## stop the containers
	docker compose down

docker-restart: ## restart after editing docker/crontab or config files
	docker compose up -d --build --force-recreate scheduler link upload

docker-logs: ## follow scheduler + upload output (Ctrl-C to stop)
	docker compose logs -f --tail 100 scheduler link upload

docker-ps: ## are the containers running?
	docker compose ps

docker-check: ## tools, folders and config files as the container sees them
	./dock make check
