# yt-autopilot

A faceless YouTube channel that runs itself. Three times a week GitHub Actions
picks the next niche in rotation, finds the videos that most out-performed their own
channel in it, checks what people are searching for there, writes an explainer
script about the strongest theme, narrates it, cuts it against Creative Commons
imagery, and uploads one long-form video plus two or three Shorts that link
back to it.

No servers, no paid APIs, nothing to run on your own machine after setup.

## How a run works

```
pick today's niche  ->  outlier research + search demand  ->  script (12 scenes)
                                                      |
                              narration + CC image per scene
                                                      |
                 intro card + scenes + outro card, burned captions
                                                      |
            upload long-form  ->  thumbnail  ->  cut Shorts from flagged scenes
                                                      |
                                   commit state/published.json
```

That last commit matters for two reasons: it is the dedupe list that stops the
channel covering the same theme twice, and it keeps the repo active. **GitHub
silently disables scheduled workflows on repos with 60 days of no commits.**

## The Google gate: use Personal mode

An OAuth app left in *Testing* has refresh tokens that **expire after 7 days**.
The pipeline works beautifully for a week, then fails with `invalid_grant`.

The obvious fix — publishing the app to *In production* — is a trap for a
personal project. `Publish app` stays greyed out until the Branding page has
an application home page, a privacy policy URL on the same root domain, and
an authorized domain. None of those are marked required and Branding reports
no error, so it silently blocks you.

**Use [Personal mode](https://console.cloud.google.com/auth/overview/personal)
instead.** It is built for exactly this case — one person automating their own
account — and sets up the project and the OAuth client in a single step:

- no 7-day token expiry
- no OAuth verification, and no "unverified app" warning screen
- no publishing status, so nothing to publish and nothing to grey out
- no home page or privacy policy

Only the Google Account that creates the app can authorize it; anything else
gets `client_user_mismatch` or "this client is restricted to personal use
only". It is a **one-time, irreversible** choice, and an existing External
app cannot be converted — Personal mode needs its own project.

### Personal mode does not work with a Brand Account

A YouTube **Brand Account is a separate Google identity**, even when your
own account manages it. Personal mode allows only the creating account, so
selecting a Brand Account at the picker is rejected. Brand Accounts cannot
own Cloud projects either, so there is no way to create the app "as" one.

Check which you have at
[youtube.com/account_advanced](https://www.youtube.com/account_advanced):
an offer to *"Move channel to a Brand Account"* means it is a personal
channel and Personal mode is fine. Otherwise use External mode, published
to production, as below.

### External mode: unblocking "Publish app"

`Publish app` stays greyed out until Branding has an application home page,
a privacy policy on the same root domain, and a matching authorized domain.
`docs/` in this repo contains both pages for that purpose. Enable GitHub
Pages (Settings -> Pages -> Deploy from branch -> `main` -> `/docs`) and
fill Branding in with:

| Field | Value |
|---|---|
| Application home page | `https://<user>.github.io/<repo>/` |
| Privacy policy URL | `https://<user>.github.io/<repo>/privacy.html` |
| Authorized domain | `<user>.github.io` (**not** bare `github.io`) |

Leave Terms of service empty.

Two errors this field throws:

- `must not be empty` &mdash; a leftover blank row; delete it.
- `must be a top private domain` &mdash; you entered bare `github.io`, which
  is a public suffix shared by every GitHub Pages site, so Google will not
  accept it. Use your own `<user>.github.io`.

Google may additionally require the authorized domain to be verified in
[Search Console](https://search.google.com/search-console), via the HTML
file method (DNS is impossible on `github.io`). That file must sit at the
**domain root**, which a project-pages repo serving under
`/<repo>/` cannot provide. If you hit that, host these two pages from a
user-site repo named exactly `<user>.github.io` instead, where the root is
yours.

Publishing an unverified app still shows the "Google hasn't verified this
app" screen at sign-in; click Advanced -> Go to ... (unsafe). Verification
is only needed past 100 users.

**No billing account is needed anywhere in this setup.** The YouTube Data API
has no billing meter and no card requirement, and the Gemini key comes from AI
Studio, which also needs no card. If Google Cloud is asking for a credit card,
you are looking either at the dismissible "$300 free trial" banner or at
Vertex AI instead of AI Studio.

### Console deep links

The console renamed "OAuth consent screen" to "Google Auth Platform", so most
guides describe menus that no longer exist. Go straight to the page:

| Page | URL |
|---|---|
| Personal mode setup | `console.cloud.google.com/auth/overview/personal` |
| Overview / Get started | `console.cloud.google.com/auth/overview` |
| Clients | `console.cloud.google.com/auth/clients` |
| Audience | `console.cloud.google.com/auth/audience` |
| Branding | `console.cloud.google.com/auth/branding` |
| Data Access (scopes) | `console.cloud.google.com/auth/scopes` |

### If you already minted a token

**Publishing is not retroactive.** A refresh token inherits the publishing
status from the moment it was created, so a token minted while the app was in
Testing still dies after 7 days. Re-run `setup.py` after changing modes.

### The audit no longer gates public uploads

Until recently, video uploaded by an unaudited project was force-locked to
private. **Google reversed that on 2 November 2026** ([revision
history](https://developers.google.com/youtube/data/revision_history)) —
uploads now honour the privacy status you ask for, and default to public if
you do not set one. Most guides still online describe the old behaviour.

The audit is still how you raise quota above the default, which this pipeline
is nowhere near needing.

### Quota

Since June 2026 the free allowance is three separate budgets, and a run fits
inside all of them with room to spare:

| Budget | Daily limit | Used per run |
|---|---|---|
| `videos.insert` | 100 | ~4 (one long-form + ~3 Shorts) |
| `search.list` | 100 | **0** — research deliberately avoids it |
| everything else | 10,000 units | ~70-80 (`thumbnails.set` alone is 50) |

## Setup

### 1. Collect three things (browser only)

| What | Where |
|---|---|
| Gemini API key | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) |
| YouTube Data API v3 key | Cloud console -> enable the API -> Credentials -> API key |
| `client_secret.json` | Same project -> Credentials -> OAuth client ID -> **Desktop app** |

There is no stock-footage key to collect — the footage provider that
actually works, Wikimedia Commons, needs a contact URL in `config.yaml`
instead of a key. See "Real footage, free" below.

Create the OAuth client through
[Personal mode](https://console.cloud.google.com/auth/overview/personal) —
application type **Desktop app** — rather than the normal Credentials flow.
See "The Google gate" above for why. These are the scopes it needs:

```
https://www.googleapis.com/auth/youtube.upload
https://www.googleapis.com/auth/youtube.readonly
```

`readonly` is not needed to upload. It exists so setup can tell you which
channel you just authorised, instead of you finding out after a 30-minute
render.

Save `client_secret.json` into this folder; it is gitignored.

### Which channel does it publish to?

Whichever account you pick in the browser during `setup.py`. There is no
channel ID in any config file — the refresh token *is* the binding. Setup
prints the channel name and asks you to confirm before it stores anything.

If your channel is a **Brand Account** it appears in the account picker
separately from your personal Google account. Pick the Brand Account, or the
videos go somewhere you did not intend.

To move the channel later, revoke the app at
[myaccount.google.com/permissions](https://myaccount.google.com/permissions)
and re-run `python setup.py`.

One run uses roughly 20-30 YouTube Data API units (the free daily quota is
10,000) and ~12 Openverse searches. Research deliberately avoids `search.list`,
which costs 100 units a call; everything it does costs 1.

### 2. Run setup

```bash
python setup.py
```

It installs its own dependencies, validates each key against the live API
before accepting it, opens the browser for the YouTube authorisation, encrypts
all six secrets into the GitHub repo, and offers to start the first run. Safe
to re-run.

The only thing it cannot do for you is set the consent screen to production —
see "The Google gate" above. Do that first.

### 3. Watch the first run

15-35 minutes, almost all of it ffmpeg on 2 cores. Where the video lands
is `upload.privacy`.

**Start on `private`.** Nothing reviews a video between render and
publish — no human, no check in the pipeline — so on `public` a bad run
is live the moment it finishes. Watch one end to end first, then flip it.

This repo runs `public` as of 7 December 2026. If you change anything
that affects what gets said or shown — the script prompt, a niche
`angle`, the footage providers — put it back to `private` or `unlisted`
for a run and look at the result before letting it publish again.

## The schedule

**Seven Shorts and one long video a week.** `animate.yml` makes one
animated Short Sunday to Thursday, firing at 17:30 UTC and landing near
21:00 UTC once the Kaggle render is done; `publish.yml` adds one
single-topic regular Short on Monday and Friday at 20:20 UTC; and
`weekly.yml` makes the weekly long anime video (below) on Friday and
Saturday, in the GPU time the two skipped animated Shorts would use. The animated Shorts had a median of ~400
views against ~30-150 for the regular ones in the first weeks. One a day,
not more, so the free GPU budget goes into quality per video.
`python src/stats.py` (or the `stats` workflow) reruns the numbers.

Every video tells **one story about one subject**: an animated Short is
one anime character's story (that character in every clip, drawn in their
canonical design), one film or one game, over `animate.clips` (4) clips;
a regular Short is one topic (`video.mode: shorts`, `script.shorts: 1`).
Mixes were tried in December 2026 -- several items per video, the anime
reel, two-character "versus" fights -- and are switched off: regular
mixes drew ~48 median views, the reel 11 and versus 80, and the
multi-character anime videos did not hold together as stories.

### The weekly long video

One 10-12 minute, 16:9 **character deep dive** a week (`src/weekly.py`,
`weekly` in config.yaml): one character's story from one series, walked
through in order with the analysis at each turning point -- what the
anime essay channels near the top of median views do, and not a recap,
which keeps it clear of YouTube's "inauthentic content" rule. The series
rotates through the anime list. 8-15 minutes is where anime analysis
videos sit and where engagement peaks
([OverseerOS](https://www.overseeros.com/blog/youtube-video-length-study),
[faceless.my](https://faceless.my/niches/faceless-anime-channel/)), and
past 8 minutes allows mid-roll ads.

Its ~12 animated clips take ~7 hours on Kaggle, longer than a GitHub job
may run, so it is two jobs: **Friday** (`weekly.py start`) writes the
22-scene script, fetches the official pictures and starts the Kaggle
kernel (`edge-case-weekly`, image-to-video at 1024x576) without waiting,
leaving the plan in `weekly/pending.json`; **Saturday** (`weekly.py
finish`) collects the clips, narrates, and builds each scene from its
clip plus official screenshots and manga panels with camera motion
(~7 s a shot), joined with transitions, captions, chapters, a CC0 music
bed and a cover from the series' own art. A clip that failed or is late
is replaced by pictures; nothing else waits on Kaggle.

### How many

The published numbers converge more than the timing ones:

| Source | Finding |
| --- | --- |
| [flowshorts](https://flowshorts.app/blog/how-many-shorts-per-day) | 3–5/week is the sustainable baseline; >70% of the fastest-growing channels sit there |
| [SocialPilot](https://www.socialpilot.co/insights/best-time-to-post-on-youtube) (301K videos) | 3–5 Shorts/week alongside long-form |
| [Conbersa](https://www.conbersa.ai/learn/youtube-shorts-upload-strategy) | under 3/week struggles for momentum; over 10/week quality drops; 10+/day can trip spam detection |
| Hootsuite 2025 | 3–4 good Shorts/week beat daily mediocre ones |

So the floor that matters is **3 a week** — that is the "dead account" line,
not zero. Nine sits just under the "over 10/week quality drops" line,
and one animated Short a day is chosen for quality over volume.

### Which day, and when

This is where the evidence gets weak, and it is worth saying so plainly.

- [SocialPilot](https://www.socialpilot.co/insights/best-time-to-post-on-youtube) (301K videos): best Friday, Saturday, Thursday; **Friday 4–7pm** strongest; worst 3–7am and Sunday evening.
- [PostEverywhere](https://posteverywhere.ai/blog/best-time-to-schedule-youtube-shorts) (6,500+ Shorts): Monday 10am–1pm, **Friday 4–7pm**, Sunday 8–11am. Friday 5pm +42%. But **Thursday −11%, and no day is more than 11% from average.**
- YouTube's own Shorts product lead, Todd Sherman: time of day is *"not a factor to optimize for, with the exception of someone focused on news."*

Two large studies put Thursday in opposite places. That is the useful
finding: most of the day-of-week signal is noise, or is really a signal
about which creators happen to post on which day. What both agree on is
Friday late afternoon, and that Sunday evening is bad.

So: **Friday for the one real agreement, Monday for PostEverywhere's other
peak, Wednesday to keep the gaps even** (48/48/72 hours — the channel is
never quiet two days running). Thursday is skipped precisely because the
studies disagree about it.

20:20 UTC fires the job so the upload lands near **21:00 UTC** once GitHub's
5–30 minutes of runner queue and the 15–20 minute render are absorbed. That
is 4pm US Eastern and 10pm Central Europe — the Friday 4–7pm window, and the
widest US/EU overlap. It is 2:30am IST, which does not matter: nobody
watches a faceless English Shorts channel from the owner's timezone.

### If you raise `script.shorts` in `shorts` mode

A Short is shown first to a small test audience and expands only if that
audience watches it; that test runs over roughly the next few hours. Two
Shorts uploaded in the same minute are put in front of the same handful of
people and made to split them. `upload.stagger_hours: 3` publishes the first
immediately and schedules each one after it three hours later, via
`status.publishAt` — which YouTube honours only on a private video, and then
flips public itself.

### What this is not

The effect sizes above are ±11–40% on view counts, measured observationally,
with no control for what the creators posting at those times were actually
posting. Do not read the cron as tuned. The lever that is genuinely
supported by all of this is **showing up on the same days every week**, and
the schedule's real job is to be one the pipeline can hold indefinitely.

## The animated Shorts

The regular Shorts are stills with a pan over them. Every day
`.github/workflows/animate.yml` makes one where things actually move:
`YT_MODE=animated`, four generated clips -- four different items -- in one
~20 second vertical video, flagged to YouTube as synthetic media. Its topic
rotates through `animate.niches` and never moves the regular rotation.

One of those niches is `format: reel` -- an **anime reel**: six original
anime-style clips, each a different look, cut on the beat of a CC0 track
from `animate.reel.tracks`, with no narration and no captions.
`src/beats.py` finds the tempo and the first downbeat, and each clip is held
for a whole number of beats (16, 8, 4 or 2 -- whichever fits the clip), so
every cut lands on a beat. No real anime footage and no commercial music:
either gets a Content ID claim on the first upload.

Every clip prompt ends with `animate.kaggle.quality`, uses Wan's own negative
prompt, and runs 40 steps -- the free GPU is the budget, so quality is
bought with time rather than money.

**Azure cannot do this at any price.** Its only video model is deprecated and
cannot be deployed, GPU quota is zero in every modern family, and every other
video entry in the catalogue bills through Azure Marketplace, which a Visual
Studio credit excludes. So this needs an account somewhere else, and
`animate.provider` picks which:

| | `kaggle` | `replicate` |
| --- | --- | --- |
| Cost | free — 30 GPU-hours/week for a phone number, no card | billed per second to a card |
| Speed | 40–90 min (queue + ~10GB of weights per run) | a minute or two per clip |
| Quality | whatever an open model fits on a 15 GiB T4 | current hosted models |
| Secret | `KAGGLE_API_TOKEN` | `REPLICATE_API_TOKEN` |

### Kaggle setup

1. Phone-verify at [kaggle.com/settings](https://www.kaggle.com/settings).
   Without it a notebook gets no GPU **and no internet**, so the kernel boots
   and then cannot reach Hugging Face. No card is involved.
2. [kaggle.com/settings/api](https://www.kaggle.com/settings/api) →
   **Generate New Token** → set the `KGAT_` string as the `KAGGLE_API_TOKEN`
   repo secret. Not `KAGGLE_USERNAME`/`KAGGLE_KEY` — those are the older
   `kaggle.json` credential format and a `KGAT_` token does not go in them.
3. Put your Kaggle account name in `animate.kaggle.owner`. That one is public,
   so it lives in config rather than in a secret.

### How the batch works

A Replicate call is per-clip. A Kaggle kernel is a whole machine that boots,
installs diffusers and pulls ten gigabytes of weights before it generates
anything — so asking it for one clip at a time would pay that setup three
times. `src/kaggle_clips.py` therefore generates everything in one run:

```
stage kaggle_kernel/generate.py + kernel-metadata.json  (prompts baked in)
        -> kaggle kernels push
        -> poll `kernels status` every 30s
        -> kaggle kernels output  ->  clip00.mp4 clip01.mp4 ... report.json
```

Outputs are fetched **even when the kernel reports `error`**: the kernel
writes each clip as it finishes, so a run that died on the last prompt still
has the earlier ones and the GPU time is already spent. A missing clip falls
back to a generated still for that scene, exactly like a failed footage fetch.

`kaggle_kernel/generate.py` runs unchanged pasted into the Kaggle editor,
which is the right way to debug it — a batch kernel only reports "error",
while the editor shows the traceback.

### Two things that will bite

**fp16, not bf16.** A T4 is sm_75 and has no bfloat16 tensor cores, so the
kernel picks precision from the compute capability (`major >= 8` for bf16)
-- `torch.cuda.is_bf16_supported()` returns True on a T4 and is wrong. The
kernel also measures mean luma and *deliberately writes no file* below a
threshold — a missing clip becomes a still, while a black one would have gone
out as a black Short. Diffusers returns frames as floats in 0-1, so the luma
check scales them to 0-255 first; forgetting that made every clip look
"black" for four runs.

**Precision on a T4 is the whole problem.** bf16 looks like the obvious choice
— every Wan model is trained in it — and it does not work here: the
memory-efficient SDPA kernel does not exist for bf16 on sm_75, so attention
falls back to the math backend, materialises the full N×N matrix, asks for
6 GiB in one allocation and OOMs. fp16 gets the efficient kernel and fits.
That is not a compromise either: ComfyUI ranks Wan output fp16 > bf16 > fp8.

But fp16 needs the VAE in fp32 or the decode returns black — and **the cast
has to happen before `enable_model_cpu_offload()`.** Those hooks own each
module's device and dtype once installed, so casting afterwards is exactly
what diffusers means by *"casting directly with `to()` can lead to
inconsistent results"*. Getting that order wrong cost two full runs of
black output.

**Resolution is a GPU-hours decision.** Measured at 40 steps:

| Size | Per step | Per clip | Peak VRAM |
| --- | --- | --- | --- |
| 480×832 | 13.7 s | ~16 min | 10.9 GiB |
| 576×1024 (reels) | 22.3 s | ~24 min | 11.7 GiB |
| **704×1280** (native, in use) | 47.5 s | ~47 min | 12.9 GiB |

Native is the sharpest and is used for every 4-clip video (~3.3 hours a
run). The 6-clip reel would take ~5 hours at that size and risk GitHub's
6-hour job limit, so its niche sets `kaggle: {width: 576, height: 1024}`.
A week is ~22 of Kaggle's 30 GPU hours, leaving room for a retry. Frame
interpolation to smooth the 16fps motion was tried and rejected: ffmpeg's
`minterpolate` tears fast action into blocks.

**Bigger is faster here.** Measured on a free T4 at 480×832, 81 frames,
30 steps:

| Model | Per step | Per clip |
| --- | --- | --- |
| `Wan2.2-TI2V-5B` | 15.1 s | 7m44s |
| `Wan2.1-T2V-1.3B` | 64.5 s | 32m15s |

The model four times larger is four times quicker, which is backwards until
you look at the VAEs: 2.2 TI2V compresses 16× spatially where 2.1 compresses
8×, so the same clip is a quarter of the tokens and attention dominates
everything else. Parameter count is not what costs on this card.

`animate.kaggle.model_id` takes any diffusers text-to-video checkpoint and the
pipeline class comes from the model's own `model_index.json`, so swapping
costs one config line. Fallback is `THUDM/CogVideoX-2b`, fp16-native but
landscape-only at 720×480 — a Short would be letterboxed.

**Black output is diagnosed, not guessed at.** A `callback_on_step_end`
watches the latents every step and records the first one that goes
non-finite. If the latents stayed finite all the way through, the transformer
is innocent and the decoder produced the black; if they broke at step N, the
VAE never got the chance. One bit, and it is printed next to the luma figure
rather than inferred from a model's reputation.

**The standalone defaults are a smoke test, not the real settings** —
256×448, 1 second, 6 steps, about a minute. Whether output is *black* is a
precision question and does not depend on resolution or step count, so there
is no reason to spend eight minutes learning it. Get a non-black clip at
these settings first, then raise the numbers to judge how it actually looks.

## Why images, not stock video

Stock *video* was the least reliable part of this pipeline, and each failure
cost a whole day's upload:

- **Pexels** paused new API key issuance on 1 October 2026 with no reopening
  date. Existing keys still work; new installs cannot get one at all.
- **Pixabay** rate-limits shared outgoing IP ranges as well as keys, which is
  exactly what a CI runner is — a 429 can arrive with the key's own quota
  untouched.

So scenes are built from stills instead. [Openverse](https://openverse.org)
indexes several hundred million Creative Commons images, needs **no API key,
no signup and no secret**, and allows 20 requests/minute and 200/day
anonymously against the dozen one run makes.

`render.still_clip` gives each still a slow pan-and-zoom, alternating
direction per scene so a dozen of them do not read as a slideshow. The source
is upscaled 2x first: `zoompan` resamples once per output frame, and a source
already at the target size makes the drifting crop window step visibly.

Only `cc0`, `pdm` and `by` licences are requested. `by-sa` is excluded
because its share-alike terms would attach to the finished video, and `nc`
because the channel may be monetised. Every image is credited in the video
description automatically.

## How topics are chosen

Raw view counts tell you which channels are big, not which topics work. A
video with 400k views on a channel that normally does 2M is a flop; one with
80k on a channel that normally does 10k is a signal worth copying.

So `src/research.py` never ranks by views. For each channel it reads the last
`research.last_n` uploads, takes the median, and keeps only the videos that
beat that median by `research.multiple` (default 3x). The script model is then
asked to favour a high multiple over a high raw view count.

Two details that matter:

- **Shorts and long-form are scored separately.** A channel posting both has a
  bimodal view distribution — a Short routinely pulls many times a long-form
  upload on the same channel. One pooled median would mark every Short an
  outlier and every long-form a flop, so each video is only compared with
  uploads of its own format.
- **Thin and tiny channels are ignored.** `min_bucket` (5 uploads) stops a
  median being computed from noise, and `min_baseline` (1000 views) stops a
  channel whose median is a handful of views from making everything a 50x
  outlier by ratio alone.

**Which channels get measured.** Set `channels` on a niche to a list of
`@handles` you rate. Leave it empty and the channels currently trending in
that niche's category are measured instead — that works out of the box, but a
hand-picked list of 8-15 channels per niche gives markedly better topics.
This is the single highest-value thing to tune.

If nothing clears the bar on a given day, the run falls back to plain trending
titles rather than losing the day. You will see `falling back to trending
titles` in the log; if that happens often, lower `research.multiple` to 2.

Preview what the research step would produce, without rendering or
uploading. This reads the `research:` block, not a niche — to try a niche,
temporarily copy its `category_id` and `channels` into `research:`:

```bash
export YOUTUBE_API_KEY=...
python src/research.py
```

## Niches: one per run, in rotation

The raw trending chart is mostly music videos, trailers and sports clips — a
narrated explainer cannot compete with those, so a run never reads the whole
chart. It reads one niche.

`niches:` in `config.yaml` is the rotation. Each entry names a category to
research and file under, optionally the channels to measure, the search
seeds to mine, what the strand is allowed to be about, and how its
pictures should look:

```yaml
- name: gaming
  category_id: "20"
  channels: []
  searches: ["best ps5 games", "how to beat", "gaming tips"]
  angle: >-
    video games -- how a game works, why a design decision was made,
    a studio's history, a mechanic players argue about, or the story
    behind a specific game. Not film, not comics, not general tech.
  image_style: >-
    vivid game-art illustration, neon rim lighting, deep shadows,
    high contrast, no text, no words, no watermark, no logos
```

The rotation is currently anime, gaming, movies, bollywood, gaming-tech.

### Anime: one series at a time, drawn like the episode

The anime strands (`anime`, and `anime-reel` in `animate.niches`) share a
`shows` priority list and work through it in order, one series per video
-- regular and animated together, so a series never runs twice in a row.
Every 5th video is a free pick of a popular series outside the list. The
series' highest-rated MyAnimeList episodes are looked up for each video.

`characters: true` puts the real characters in the clips: named, with
their canonical design and the series' own locations spelled out, in the
series' official TV art style, identically in every clip. A reel is one
series' best moments, one clip per top-rated episode, cut to a CC0 track.

`official_images: true` (with the `wikis` map of series to Fandom
subdomain) uses the characters' real pictures. The script names the
character in each scene; `src/official_images.py` pulls that character's
anime screenshots and manga panels from the series' Fandom wiki. In
animated videos each screenshot is the first frame of a Kaggle
image-to-video clip, so the character keeps their real face and moves.
Regular Shorts show the pictures with camera motion. A clip that fails
falls back to its picture with camera motion. A series with no wiki, or a
character with no pictures, falls back to text-only clips. The images
belong to the series' rights holders and are credited in the description.
Test one with `kaggle-smoke` (`character: One Piece|Roronoa Zoro`).

Narrated animated videos also get a quiet CC0 music bed (`music_bed`) and
animated transitions between clips (`transitions`) that never move a cut.
YouTube's Audio Library cannot be used: it has no API, and its licence
does not cover re-hosting tracks in a public repo.

### Hindi strands: `language` and `voice`

`language: hi` makes a strand Hindi: narration in spoken Hindi
(Devanagari) read by the niche's `voice` (an Azure `hi-IN` neural voice),
captions in Noto Sans Devanagari, and title, thumbnail text and
description in Hinglish -- Roman-script Hindi, which is how Indian viewers
search. Only `bollywood` uses it: a channel that mixes languages
everywhere confuses both subscribers and recommendations, so Hindi goes
where the audience is Hindi-speaking. There is no Piper fallback for a
Hindi strand; if the Azure voice fails the run stops rather than posting
Hindi read in an English voice. Compare it with `python src/stats.py`
before widening it.

### Film strands: `region` and `timely`

`movies` (Hollywood, especially Marvel, DC and Batman) and `bollywood` are two
strands, not one, because they need different charts. A Bollywood trailer
that is huge in India barely shows up on the US chart. `region: IN` overrides
`research.region` for both the trending chart and the search suggestions, so
each strand hears its own audience.

`timely: true` replaces the default *"still watchable in a year"* rule, which
would forbid a trailer breakdown outright, with a rule about facts. The script
model's knowledge stops at its training date, so on a film newer than that it
will confidently invent a release date, a cast list or a box-office figure.
On a timely strand it may only state what the research titles make plain, or
what was settled long before the film (an actor's earlier roles, how the
comics went). Anything else has to be framed as what a trailer suggests, or
left out.

Imagery stays generated, and that is about copyright as much as quality.
Trailer footage and posters belong to the studios, and Content ID matches them
within minutes. The narration can say "Batman". The picture cannot be Batman,
and the image-prompt rules already forbid naming a copyrighted character or a
real actor.

### `angle` is what stops a run drifting off its own niche

Choosing the category is not enough, and the first two real runs proved
it. The `gaming` slot produced *"Why Iron Man's Hands Are Also His
Steering Wheel"*; the `anime` slot produced one about Star Wars fighters.
Neither is a defect in the research step — it picked the right chart both
times.

The problem was that the niche **stopped** at the research step. The
script model was handed a list of outlier titles and told to favour the
highest multiple, and was never told what channel it was writing for. A
category's trending chart is full of videos that are not about that
category, so the highest multiple is regularly off-subject.

`angle` is passed into the prompt along with an explicit instruction that
a weaker topic that fits beats a stronger one that does not. Omit it and
the strand still gets the stay-on-subject rule, just without a definition
of the subject — which is weaker, so write one.

`image_style` overrides `azure.openai.image_style` for that strand only,
so the niches are visually distinguishable. The **thumbnail** style stays
global on purpose: a thumbnail has to be bold and legible at
postage-stamp size whatever it is about.

Rotation is by **videos published, not by weekday**, so a skipped or failed
run does not drop a niche from the cycle. With six niches each comes round
roughly weekly. The niche is written into `state/published.json` so you can
see later which ones actually performed.

The honest trade-off: a mixed channel builds a weaker recommendation signal
than a single-topic one, because YouTube learns an audience per channel.
Six niches is about the limit before the channel reads as uncategorisable.
If one niche clearly out-performs after a month, cut the others.

`upload.category_id` overrides where videos are *filed* if you want every
upload under one category regardless of which niche produced it. Leave it
empty and the niche's own category is used.

### What people search for, not just what they watch

Trending says what is being watched. YouTube's autocomplete says what is
being *looked for*, which is where the unmet demand is. Before writing,
`src/demand.py` asks the autocomplete endpoint for each of the niche's
`searches` seeds and hands the suggestions to the script model, which is
told to answer one directly in the title and the opening scene.

Two limits worth knowing: there are no volume numbers, only "popular enough
to be suggested", and the endpoint is undocumented and rate-limits under
heavy use. One run makes one request per seed, so 2-4 seeds per niche. A
failing seed is skipped rather than raising — demand is a bonus signal,
never a reason to lose the day's video.

## Azure: better script, voice and pictures

The free stack has three weak points, and they are the three things a
viewer notices first: Gemini Flash writes flatly and its free tier returns
503 under load, Piper sounds like a local TTS model, and Openverse contains
no gaming or anime b-roll, only "person holding controller".

Azure replaces all three. **Nothing is required** — leave the deployment
names empty in `config.yaml` and the pipeline runs exactly as before.

| Piece | Service | Per video | 30 videos |
|---|---|---|---|
| Script | Azure OpenAI chat deployment | ~$0.05 | ~$1.50 |
| Narration | Azure Speech neural voice | ~$0.08 | ~$2.50 |
| Imagery | Azure OpenAI image deployment | ~$0.50 | ~$15 |

### Use first-party services only

Microsoft Foundry also hosts Claude and other partner models, and they are
tempting. **Do not use them on a Visual Studio credit subscription.** They
bill through Azure Marketplace, which the monthly credit explicitly
excludes — and if you touch an excluded service while the spending limit
is on, Microsoft suspends the subscription for the rest of the billing
period. Azure OpenAI and Azure Speech are first-party and draw the credit
normally.

### Setup

Create two resources in the portal — an **Azure OpenAI** (or Microsoft
Foundry) resource and a **Speech** resource — then deploy a chat model and
an image model, noting the *deployment names* you chose.

Put the names in `config.yaml` under `azure:`, and the secrets in GitHub:

```bash
gh secret set AZURE_OPENAI_ENDPOINT   # https://<resource>.openai.azure.com
gh secret set AZURE_OPENAI_KEY
gh secret set AZURE_SPEECH_KEY
```

`gh secret set` prompts for the value and encrypts it client-side, so the
key never lands in a file or a shell history entry.

### Fallback behaviour differs by piece, deliberately

- **Narration falls back for the whole run.** Azure returns 24kHz and
  Piper 22.05kHz, and the concat demuxer stream-copies — a run that
  switched engines halfway would produce audio that turns to noise at that
  point. If any scene fails, every scene is re-narrated with Piper.
- **Imagery falls back per scene.** Azure's content filter rejects
  individual prompts — combat, weapons, named characters, which is routine
  for a gaming channel. One rejection should cost one stock photo, not the
  whole video's look.
- **The script falls back to the Gemini chain**, which still has its own
  model-to-model retry underneath.

### Throughput is the limit, not money

A 1536x1024 medium image is ~343 output tokens: about **one US cent**. The
binding constraint is the per-minute request quota, which starts at 2 on a
new subscription — so 12 scenes at 3 images each adds roughly 18 minutes of
pacing to a run. `images.generate` paces calls to `image_rpm` rather than
absorbing 429s, because a refused request still costs wall-clock time and
an exhausted retry drops that scene to a stock photo, visibly breaking the
look mid-video. Raise the quota in the portal and raise `image_rpm` to
match.

Spending the whole monthly credit is a trap on a Visual Studio
subscription: exhaust it on the 20th and everything stops until the 1st,
taking the channel's uploads — and the commit that keeps the
scheduled workflow alive — with it.

### The style prefix is not decoration

`azure.openai.image_style` is prepended to every scene prompt. Without it,
twelve independently generated images have twelve different looks and the
video reads as a collage. It also carries the negatives — no text, no
watermark, no logos — because image models like to write captions into
pictures.

Generated imagery adds `Imagery in this video is AI-generated.` to the
description and produces no attribution block, since no third party holds
rights in it.

## Real footage, free

The honest trade-off: **generated images are on-topic but static; stock
footage moves but is generic.** Nothing free is both. So each shot tries
stock footage first and falls back to a generated still, and most videos
end up a mix.

Three providers are wired up. Only one of them is actually usable today:

| Provider | Key | Status as of December 2026 |
|---|---|---|
| **Wikimedia Commons** | none | works, and is what runs |
| Pexels | `PEXELS_API_KEY` | new key issuance paused since 1 Oct 2026 |
| Pixabay | `PIXABAY_API_KEY` | rate-limits whole regions, not just keys |

The keyed two stay in the code because they cost nothing when their keys
are absent and their libraries are better matched to modern topics if a
key ever arrives:

```bash
gh secret set PEXELS_API_KEY      # pexels.com/api  - 200 req/hour
gh secret set PIXABAY_API_KEY     # pixabay.com/api - ~100 req/min
```

### Commons needs a contact URL, not a key

Wikimedia's [User-Agent policy](https://foundation.wikimedia.org/wiki/Policy:User-Agent_policy)
requires automated clients to say who runs them. This is not advisory:

```
User-Agent: yt-autopilot/1.0                        -> 429 on every download
User-Agent: yt-autopilot/1.0 (+https://github.com/…) -> 200, file downloads
```

So set `footage.contact` in `config.yaml` to a public URL you are happy to
publish — the project's own repository is the usual choice. **That string
is sent to Wikimedia on every request**, so do not put a personal email in
it unless you want it in their logs.

Left empty, the run says so and skips Commons rather than making requests
that are certain to be refused — every shot becomes a generated still.
Set `video.footage: false` to turn footage off outright.

### What Commons actually gives you

It is an archive, not a stock library, and that shapes everything about
how its clips have to be handled. On the first real run it filled **31 of
36 shots**, but the clips it returns are old, small and mostly 4:3.

**Licence.** Only public domain, CC0 and plain CC BY are accepted. BY-SA
is deliberately excluded — cutting a share-alike clip into a video
arguably makes the whole video a derivative that must also be BY-SA,
which does not sit well with a monetised channel. NC likewise. Every clip
used is credited in the description.

**Resolution.** Commons metadata says nothing about whether a clip looks
good; only its pixel count does. A clip is rejected if filling the frame
would mean enlarging it more than `MAX_UPSCALE` (2x), which keeps 720p
and 960x720 and drops 640x480. A rejected clip is not a lost shot — the
scene falls back to a generated still, and a crisp still beats a mushy
moving one.

**Shape.** Candidates are then ranked by how far they must be enlarged
and how far their shape is from 16:9, because Commons ranks by text
relevance and knows about neither. A 1080p 16:9 clip wins over a 720p 4:3
one even when the 4:3 was listed first.

### Why footage is fitted, not cropped

Scaling a clip to cover the frame and cropping the overflow is the
obvious approach, and it was the original one. It is wrong for an
archive. Measured against the real filter chain:

| Source | Shape | Frame discarded by cover-crop |
|---|---|---|
| 1920×1080 | 16:9 | 0% |
| 1280×960, 640×480 | 4:3 | **25% of the height** |
| 1080×1080 | 1:1 | **44% of the height** |

With a test pattern that has a border and corner markers, cover-crop
removed the markers *and* the source's own edges entirely — subjects were
being cut out of frame. So `video_clip` fits the whole frame inside the
target instead and fills the gap with a blurred, darkened copy of the
same frame rather than black bars. A true 16:9 source fits exactly and
never shows the background, so this costs nothing in the common case.

**Media sites are often blocked on corporate networks**, which makes local
testing misleading. On one tested office network Pixabay, Coverr and
Videvo return 503 outright, and `commons.wikimedia.org` worked for a few
hours and then began failing TLS verification entirely:

```
SSLError: certificate verify failed: self-signed certificate in certificate chain
```

That is a TLS-inspecting proxy, not a problem with the code or the
contact URL — the same requests succeeded on the same machine earlier the
same day. **It does not affect the pipeline**, because only the Actions
runner calls these APIs. It does mean a local `python src/main.py` can
silently produce an all-stills video while CI produces a mixed one.

The failure is handled rather than fatal: `fetch_clip` catches
`requests.RequestException`, of which `SSLError` is one, logs the
provider and falls through to a generated still.

Why not generated video? Azure's only video model, `sora-2`, is deprecated
and cannot be deployed, and every other catalog entry is `MaaS` — Azure
Marketplace billing, which a Visual Studio credit excludes. Hosted open
models (Wan 2.2 on fal, ~$0.04/sec) are far cheaper than Sora but still
need a payment card and come to roughly $2-3 a video. Running the weights
yourself needs a GPU: Actions runners have none, and this subscription has
zero quota in every modern GPU family.

## Thumbnails

YouTube's auto-picked frame is weak, and on a mixed-niche channel the
thumbnail is doing most of the work of saying what the video is.

With Azure configured, the picture is **generated for the job** from a
`thumbnail_visual` the script model returns: one clear subject, close,
simple background, space along the bottom for text. A scene still is
composed for a 1920px frame, not a 320px tile in a crowded feed, and
`azure.openai.thumbnail_style` is bolder and simpler than the scene style
for the same reason. It costs about a paisa. Without Azure — or if the
generation fails — it falls back to scene 0's still.

It is then cropped to 1280x720, darkened with a scrim across the bottom,
and captioned with a `thumbnail_text` the model returns alongside the
title: 2-4 words meant to sharpen the title's promise rather than repeat
it. If the model omits the field, the first four words of the title are
used.

Two details:

- **Font size is computed, not fixed.** `drawtext` does no wrapping and
  silently runs text off the frame, so the text is wrapped to 13 characters
  a line (3 lines maximum, overflow truncated) and the size is derived from
  the longest line.
- **It needs a phone-verified channel.** `thumbnails.set` returns 403 on an
  unverified one. It is covered by the `youtube.upload` scope you already
  hold, so no re-authorisation is needed.

Both failure paths — ffmpeg refusing the filter, Google refusing the upload
— are caught and logged as `[thumb] skipped:`. By then the video is live;
losing the thumbnail must not look like a failed run.

**Shorts get no thumbnail.** The Shorts feed renders its own frame.

## Branding cards

`branding:` puts a title card at the front of the long-form video and a
`Like · Subscribe · Share` card at the end. Clear `channel_name` to turn
them off.

Three things this has to get right, all handled in `src/main.py`:

- **Captions are offset by the intro length.** Scene timings start at
  `intro_seconds`, or every subtitle would run two and a half seconds early
  and the first one would appear over the title card.
- **Matching silence is prepended and appended.** The concat demuxer
  stream-copies, so the silent wav is written with the *exact* parameters of
  Piper's output (`voice.silence` copies them from scene 0). A mismatched
  sample rate would corrupt the whole narration track, not just the card.
- **A card that fails to render is skipped, not fatal.** `drawtext` needs a
  font fontconfig can resolve, which is the one part of the pipeline that
  varies by machine. By then the scenes are already rendered; losing the
  decoration must not lose the video.

**Shorts get no cards.** A Short lives or dies on its first second, so
spending 2.5 of a 30-second clip on a title card throws the video away.

Card text goes through ffmpeg's `textfile=` rather than `text=`, because
`drawtext` treats `:`, `\` and `'` as syntax and a channel name is free text.

## Gemini model ids expire

Google retires model ids on a schedule, and a retired one fails in a way
that looks like a bad API key. `gemini-2.5-flash` stopped accepting new
users on **1 December 2026**; existing callers were rerouted, new keys were
refused outright.

The id lives in `config.yaml` as `script.model`, and `setup.py` reads it
from there rather than hardcoding its own copy, so there is one place to
change.

Free-tier text models as of December 2026:

| Model | Notes |
|---|---|
| `gemini-3.8-flash` | **default** — best free writing quality |
| `gemini-3.6-flash` | `gemini-3.5-flash` routes here |
| `gemini-3.5-flash-lite` | what Google suggests replacing 2.5-flash with |
| `gemini-3.1-flash-lite` | cheapest |

Google suggests 3.5-flash-lite as the 2.5-flash replacement, but Lite models
write noticeably worse and script quality is already the weakest part of
this pipeline. One script a day is nowhere near any rate limit, so there is
no reason not to use the better free model.

If a run fails with "no longer available to new users", set `script.model`
to a current id and re-run — the key is fine.

### Capacity errors

Free-tier models also return "this model is currently experiencing high
demand" under load. That is Google running out of capacity *after*
authenticating you, so the key is proven good — `setup.py` accepts it and
says so rather than blocking setup on someone else's traffic.

At run time `script_gen` retries the same model at 0/5/15/40 seconds, then
works down `script.fallback_models`. Only genuine errors — bad key, retired
model id, malformed request — fail immediately, since retrying those just
wastes four minutes before failing anyway.

## Tuning

Everything lives in `config.yaml`.

- **Which channels to mine** — `channels` on each niche. The highest-value
  knob; see "How topics are chosen".
- **What the channel covers** — the `niches` list. Add, remove or reorder;
  see "Niches: one per run, in rotation".
- **How strict an outlier is** — `research.multiple`. 3x is selective; drop to
  2 if runs keep falling back to trending.
- **Intro and outro cards** — `branding`. Clear `channel_name` to drop them.
- **Video length** — `script.scenes`. Each scene is ~25s, so 12 scenes ≈ 5 min.
- **How much the picture moves** — `render.ZOOM` (0.30) and `render.MOTIONS`,
  four motions cycled across clips so neighbours never move alike.
- **How often the picture changes** — `video.images_per_scene`. 1 holds one
  still for a whole scene; 3 cuts every ~8s, which is what holds attention.
  Limited by `azure.openai.image_rpm`, not by cost.
- **Number of Shorts** — `script.shorts`.
- **Azure on/off** — `azure.openai.*_deployment` and `azure.speech.voice`.
  Empty means that piece stays on the free stack.
- **Look of the imagery** — `azure.openai.image_style`.
- **Voice** — `azure.speech.voice` when on Azure, otherwise `voice.name`,
  any ID from
  [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices).
  `en_US-ryan-high` is a deeper male voice; `*-high` models are slower to
  render but noticeably better.
- **Pace** — `voice.length_scale`. Above 1.0 is slower.

### Better scripts for ~4 cents a month

Piper's voice and Gemini Flash's writing are the two things that make a free
pipeline sound like a free pipeline. The writing is the cheaper one to fix:
Claude Haiku 5.5 is $0.10/$0.50 per million tokens, and one script is about 2K
in / 2K out — roughly **$0.0012 per video**. Swap the body of
`script_gen.generate()` for an `anthropic.Anthropic()` call; the prompt and the
JSON shape it returns stay exactly the same.

## Running setup from a Mac

Setup is the only part that has to run on your own machine; the pipeline
itself runs on GitHub's Ubuntu runners. **Use a virtual environment** —
Homebrew and system Python both refuse package installs under PEP 668, and
`setup.py` needs to install three packages:

```bash
git clone git@github.com:<owner>/<repo>.git && cd <repo>
python3 -m venv .venv && source .venv/bin/activate
python setup.py
```

You do **not** need ffmpeg or Piper locally for this — only to render.
`setup.py` opens a browser for the Google sign-in and listens on a random
localhost port for the redirect, which works the same on macOS.

## Testing locally

Optional, and only if you want to watch a render. Needs ffmpeg on PATH:

```bash
brew install ffmpeg                       # macOS
# Windows: https://www.gyan.dev/ffmpeg/builds/
# Linux:   sudo apt install ffmpeg fonts-dejavu-core

pip install -r requirements.txt
export GEMINI_API_KEY=... YOUTUBE_API_KEY=...

python src/research.py   # topic picking only: seconds, no render, no upload
python src/main.py       # the whole pipeline
```

On macOS the burned-in captions fall back to a substitute font, because
`render.py` asks for **DejaVu Sans** and macOS does not ship it. The CI
runner installs `fonts-dejavu-core`, so what you see locally is not quite
what Actions produces. For a faithful local preview:
`brew install --cask font-dejavu`.

Start with `src/research.py`. It needs only `YOUTUBE_API_KEY`, costs a handful
of quota units, and is the fastest way to tell whether your channel list and
`multiple` are set sensibly.

To render without publishing, comment out the two `yt.upload` calls in
`src/main.py` and read the result from `build/`.

## Known limits

- **Footage coverage is patchy, so most shots are still moving photographs.**
  Commons is an archive, not a stock library, and a generic query can return
  nothing usable. Where it does return a clip that is real video; everywhere
  else the Ken Burns move carries the shot, measured at 12.5-14.7 average
  luma change per second against 3.7 before it was fixed. Generated video would
  close the gap and costs orders of magnitude more than this pipeline does
  in total — see "Why not generated video" above.
- **Captions are approximate.** Piper gives one wav per scene, so cue timing is
  apportioned by character count rather than force-aligned. It reads naturally
  but drifts slightly within a long scene. A real fix is `faster-whisper` on the
  rendered audio, at the cost of a few minutes per run.
- **Imagery repeats** on the free stack. Openverse is large but the dedupe
  set only spans one video. Generated imagery does not have this problem.
- **Nothing checks the facts.** The script is whatever the model wrote. On the
  explainer niches that is a real risk — skim `build/long.srt` on the first few
  runs before you flip privacy to public. The `mystery` niche is the one to
  watch hardest: unsolved-case content is exactly where a model will state a
  rumour as fact.
- **Thumbnails are a photo plus text.** No faces, no arrows, no cut-outs —
  the things that actually drive click-through on a competitive niche. It
  beats an auto-picked frame and nothing more.
