"""Turn trending titles into a narrated video script.

Uses Gemini's free tier. To switch to Claude Haiku 5.5 (~4 cents/month at one
video a day), replace the generate() body with an anthropic.Anthropic() call --
the prompt and the returned JSON shape stay identical.
"""

import json
import re
import time

from google import genai

PROMPT = """You write scripts for a faceless YouTube channel.
{niche}
Each video below recently beat its OWN channel's typical view count. The
multiple is how far above that channel's own median it landed, so a high
multiple means the TOPIC pulled -- not that the channel is large:

{candidates}

These are phrases people are actively typing into YouTube search right
now. They say what viewers want explained, which is not the same as what
they happen to be watching:

{searched}

These are topics this channel has ALREADY covered -- do not repeat them:
{covered}

{focus}

Use the search phrases only to judge what viewers already want to
understand about that theme, and answer that curiosity inside the script.
Do NOT reuse a search phrase as your topic or title -- those phrases are
broad, already saturated, and the resulting video competes with every
large channel in the niche.

{evergreen}

{format_rules}

{visuals}

Each scene also needs a "chapter": 2 to 5 words naming what that scene
covers, for the chapter list in the description. Write it as a signpost a
viewer can skip to, not as a teaser -- "How the cooling fails", not "You
won't believe this". No numbering.

"thumbnail_text" is 2 to 4 words, 24 characters or fewer in total, set in
huge type over a photo. It must sharpen the title's promise rather than
repeat its wording, and read at a glance on a phone. Open a curiosity gap
the video closes -- the question it answers or the stakes ("WHO WALKS
AWAY?", "IT WAS A TRAP") -- never a summary. No punctuation except a
question mark.

"thumbnail_visual" describes the picture behind that text: ONE clear
subject, close, dramatic, against a simple uncluttered background, with
empty space along the bottom where the text will sit. It must read at the
size of a postage stamp. Describe only what is in frame -- no style words,
no camera jargon.

The title is the only thing most people will ever see of this video.
Under 70 characters, concrete, and about this specific subject -- a
title that could sit on any video in the genre is a wasted one.

{recent}

Vary the shape. A channel whose titles all open the same way stops
registering as new in a subscriptions feed, however good each one is.
A question is one shape among several: a flat statement of something
surprising, a specific number, a comparison, a thing that went wrong,
or the mechanism named outright all work. Do not force a question.

Return ONLY this JSON, no markdown fence:

{{
  "title": "clickable title, under 70 characters",
  "thumbnail_text": "2 to 4 words",
  "thumbnail_visual": "one sentence describing the thumbnail picture",
  "description": "2-3 sentence YouTube description",
  "tags": ["15 to 20 lowercase tags, specific before generic"],
  "topic": "short slug naming the theme, for the dedupe list",
  "episode_keys": ["only if a top-episode list was given"],
  "scenes": [
    {{"narration": "...", "visual_query": "...", "chapter": "...",
     "title": "only in Shorts mode", "character": "only for anime series",
     "short_worthy": false}}
  ]
}}"""


def _candidate_line(c):
    """One research result as a prompt bullet."""
    if c.get("multiple"):
        return (f'- "{c["title"]}" -- {c["multiple"]}x {c["channel"]}\'s normal '
                f'({c["views"]:,} views)')
    # Trending fallback: no per-channel baseline was available.
    return f'- "{c["title"]}" ({c["channel"]}, {c["views"]:,} views)'


# Substrings that mark a failure as worth retrying. The SDK wraps several
# different exception types around these, and the free tier sees them often
# enough that an unattended run must ride them out rather than lose the day.
TRANSIENT = (
    "503", "500", "429", "unavailable", "resource_exhausted", "internal",
    "overloaded", "high demand", "try again", "timeout", "deadline",
)

# Waits before each attempt on one model. Capacity spikes on a popular free
# model routinely last a minute or two.
RETRY_WAITS = (0, 5, 15, 40)


def _is_transient(exc):
    text = f"{type(exc).__name__} {exc}".lower()
    return any(marker in text for marker in TRANSIENT)


def _ask(client, model, prompt):
    """One model, retried through transient failures."""
    for wait in RETRY_WAITS:
        if wait:
            time.sleep(wait)
        try:
            resp = client.models.generate_content(
                model=model,
                contents=prompt,
                config={"response_mime_type": "application/json"},
            )
        except Exception as exc:
            if not _is_transient(exc):
                raise                      # bad key, bad model id, bad request
            print(f"[script] {model} unavailable ({str(exc)[:90]}), retrying")
            continue

        data = _parse(resp.text)
        if not data.get("scenes"):
            # Valid call, unusable output. Another attempt may well work.
            print(f"[script] {model} returned no scenes, retrying")
            continue
        return data

    raise RuntimeError(f"{model} failed every attempt")


# Hindi for strands whose audience is Hindi-speaking. Narration goes to a
# Hindi neural voice, which reads Devanagari; titles and on-screen text
# are Hinglish because that is how Indian viewers type their searches.
HINDI = """
LANGUAGE: this video is in HINDI, for an Indian audience.
- Every "narration" is natural spoken Hindi in Devanagari script, the way
  a popular Hindi YouTuber talks -- conversational, not formal or
  textbook Hindi. Common English words (film, trailer, box office) and
  every name stay as people say them, written in Devanagari.
- "title", "thumbnail_text" and "description" are in Hinglish: Hindi
  written in Roman letters, mixed with English the way Indian viewers
  search, e.g. "Is Film Ka Ending Sabko Confuse Kar Gaya".
- "tags" mix Hinglish and English.
- "visual_query" and "chapter" stay in English.
- Word counts below apply to the Hindi narration.
"""


def niche_block(niche):
    """The channel framing, or nothing when no niche is configured.

    Without this the model was told only to favour the highest multiple,
    and a trending chart for one category is full of videos that are not
    about that category -- a film trailer out-performs on the gaming
    chart, and the gaming slot produced a film explainer. The research
    step already picks the right chart; this is what stops the model
    wandering off it.
    """
    if not niche or not niche.get("name") or niche["name"] == "default":
        return ""

    label = niche["name"].replace("-", " ").upper()
    language = HINDI if niche.get("language") == "hi" else ""
    if niche.get("shows"):
        if niche.get("show"):
            language += (f"\nSERIES: this video is about {niche['show']} and nothing "
                         f"else -- one character or story from {niche['show']} only. "
                         f"Base it on one of {niche['show']}'s most famous, "
                         f"highest-rated and best-loved episodes or moments -- the "
                         f"ones fans rank at the very top. Use the candidates below "
                         f"for what is trending, but stay inside this series.\n")
        else:
            language += ("\nSERIES: pick a popular anime that is NOT one of these, "
                         "which have their own turns: " + ", ".join(niche["shows"]) + ".\n")
    angle = (niche.get("angle") or "").strip().rstrip(".")
    subject = f" It must be about {angle}." if angle else ""

    return language + f"""
This video is for the channel's {label} strand.{subject}

Some candidates below will not be about that: a trending chart mixes
everything together. Ignore any that are off-subject, however high their
multiple. A weaker topic that fits beats a stronger one that does not,
because every video has to earn the same audience.

If nothing in the list fits, write about the closest subject that does
rather than following the list off-topic.
"""


# How to write "visual_query" depends entirely on what will answer it.
# A stock archive is searched by keyword and holds only things someone
# filmed, so the query has to be a plain, common object. An image model
# is prompted, not searched, and will draw anything -- so asking it for
# "measuring tape" wastes it. The same instruction cannot serve both.
SEARCHED_VISUALS = """Each scene needs a "visual_query": two or three common English words for a
stock-footage search (e.g. "server room", "city traffic night"). Use literal
physical subjects, never abstractions like "innovation" or "the future"."""

ILLUSTRATED_VISUALS = """Each scene needs a "visual_query": a short description of one picture
illustrating that scene, which an illustrator will draw from. Eight to
fifteen words. Describe a concrete scene with a subject doing something
-- "a lone swordsman bracing against a wall of blue light", not "sword".

Draw on the subject of the video itself rather than retreating to
everyday objects: the scene should be recognisable to someone who knows
the topic. Do not name a real person, a studio, or a copyrighted
character -- describe the figure instead. No style words, no camera
jargon, no text or logos in the picture."""


def episodes_block(episodes, count=1):
    """The best-rated episodes, as THE topic list for this run.

    The scores themselves are not shown to the model. Jikan's episode
    score is on a different scale from the show score, and a model given
    "4.9" will happily say "4.9 out of 10" on screen. The ranking is what
    matters, so that is all it gets.
    """
    if not episodes:
        return ""
    pick = ("Make this video about ONE of these episodes, preferring the "
            "higher ones:\nwhy fans rate it above every other episode of "
            "its show -- what it does,\nwhat it pays off, why it landed."
            if count <= 1 else
            # All from one series (a reel of that series' best moments).
            f"Use {count} of these episodes, one iconic moment from each "
            "per scene,\npreferring the higher ones -- the moments fans "
            "remember them for."
            if len({e["anime"] for e in episodes}) == 1 else
            f"Make this video a mix of {count} of these episodes, one per "
            "scene, preferring\nthe higher ones and never two from the same "
            "show: why fans rate each one\nabove the rest of its show.")
    lines = "\n".join(
        f'- [{e["key"]}] {e["anime"]} -- episode {e["episode"]}'
        + (f' "{e["title"]}"' if e["title"] else "")
        for e in episodes)
    return f"""
These are the highest-rated episodes of the most popular anime, according
to MyAnimeList users, best first:

{lines}

{pick} Treat the trending list above as
context on what anime viewers are watching, not as the topic.

Only describe what is widely known and discussed about the episode. If
you are unsure of a plot detail, talk about its reception and why it
matters instead. Do not give away its biggest twist or ending outright
-- build toward why it is worth watching. Do not quote a rating number.

Put the chosen episodes' keys, exactly as shown in brackets, in
"episode_keys".
""".replace("{pick}", pick)


def recent_block(titles):
    """Recent titles, so the model can avoid repeating their shape.

    Guidance alone did not hold: eight of the first nine titles opened
    with "Why" or "How". Showing the model what it actually just
    published, and naming the openings as off-limits, is concrete where
    "vary the shape" is not.
    """
    titles = [t for t in titles if t][-6:]
    if not titles:
        return ""
    openings = sorted({t.split()[0].lower() for t in titles if t.split()})
    lines = "\n".join(f"- {t}" for t in titles)
    return ("These are this channel's most recent titles:\n" + lines
            + "\n\nDo NOT open your title with any of these words: "
            + ", ".join(openings) + ".")


LONG_RULES = """Write exactly {scenes} scenes. Each scene's narration must be 55-75 words of
plain spoken English -- no stage directions, no "welcome back", no asking for
likes. Scene 1 must open with a concrete hook in the first sentence.

Mark exactly {shorts} scenes with "short_worthy": true. A short-worthy scene
must stand completely on its own without the scenes around it."""

# A Short is not a trimmed long video. It is watched from a feed, with no
# title read first and no patience for a wind-up, and it is judged almost
# entirely on whether the first second stops the scroll.
SHORTS_RULES = """Write exactly {shorts} SEPARATE Shorts. These are not parts of one video --
each is a standalone vertical video of its own, on its own angle of the
topic, and a viewer will see only one of them. Never refer to another one,
and never say "in this video" or "part two".

Each one's narration must be 45-60 words of plain spoken English, which
runs about 20 seconds. No stage directions, no "welcome back", no asking
for likes, no sign-off.

The FIRST SENTENCE decides everything. It must land a concrete, surprising
fact in under three seconds -- a Short is watched from a feed with no title
read first, so there is no room to set anything up. Never open with a
greeting, a question to the viewer, or "have you ever".

Each one also needs its own "title": under 60 characters, specific, and
written to make sense alone.

Set "short_worthy": true on every one."""


# One vertical Short built from a handful of generated clips. Each clip
# is a separate generation, so nothing carries between them: a character
# in clip one is a different character in clip two. The prompt is
# written around that rather than against it.
ANIMATED_RULES = """Write exactly {scenes} scenes making ONE short vertical video, about
{seconds} seconds each.

All scenes tell ONE story about ONE subject, in order: the hook, the
build-up, the turn, the payoff. Each scene is the next beat of that same
story -- never a different subject, series, film or game.

Each scene's narration must be {words_lo}-{words_hi} words of plain spoken English --
no more, because each scene's picture is a clip exactly {seconds} seconds
long and the voice has to fit inside it. The first sentence has to land
a concrete, surprising fact immediately -- this is watched from a feed
with no title read first.

Each scene's "visual_query" is a prompt for a short animated clip, and
each clip is generated independently. Nothing carries from one to the
next: the story's main figure has to be described in IDENTICAL words in
every clip or the model draws a different person each time, and no
action may depend on the clip before it.

Describe exactly ONE subject doing ONE simple thing, and where -- "a
fluffy orange kitten pouncing on a ball of yarn on a wooden floor".
The video model reliably draws the main subject and drops everything
else: asked for a kitten chasing a butterfly, it drew the kitten and
no butterfly. Ten to twenty words. No text or logos in the picture.

Set "short_worthy": false on all of them -- the whole video is the
Short."""


# One story per animated video. Asked for by name in Dec 2026: the
# four-item mixes jumped between characters and series and did not hold
# together as a video.
STORY_FOCUS = """Pick ONE subject from the over-performing list and tell ONE story about it
across the whole video. For anime that means ONE character from ONE
series -- for example Zoro from One Piece: the whole video is Zoro's
story and no other character's. For films, ONE film; for games, ONE game.
Never compare, rank or list several subjects. Among topics that fit the
channel, favour a high multiple over a high raw view count.

Choose a story with a real arc -- a turning point, a sacrifice, a
promise, a defeat that changed them -- not a list of facts. The title
names the subject and promises the story's payoff."""

# One topic, gone into deeply -- the original format.
DEEP_FOCUS = """Pick the single strongest theme from the over-performing list and write an
original explainer about it. Among topics that fit the channel, favour a
high multiple over a high raw view count.

Avoid rankings and "best of" lists. They date within months, they are the
most contested format on the platform, and a list of titles cannot be
narrated over stock imagery without sounding empty. Choose one specific
question, mechanism, story or decision and go deep on it instead."""

# Several different items in one video. Asked for by name: one deep topic
# per video was too narrow for the channel. The risk with the format is a
# list of names with nothing to say about any of them, so each item has to
# carry one specific, surprising fact of its own.
MIX_FOCUS = """Pick a clear theme from the over-performing list and build a MIX around it:
several DIFFERENT items that share that one thread -- three different
anime episodes, three different games, three upcoming films, four
different animals. Among topics that fit the channel, favour a high
multiple over a high raw view count.

Each item earns its place with ONE specific, surprising fact about it. A
list of names with nothing to say about each is exactly what to avoid.
The title promises the set, for example "3 Anime Episodes Fans Rank Above
Everything Else" -- in your own words. Never say "number one" or "at
number three"; just move on to the next item."""

# A reel is one series' greatest moments, by request: built on the
# episodes MyAnimeList fans rate highest, cut to music.
REEL_FOCUS = """This reel is ONE series' most iconic moments -- the scenes fans rate and
remember most, taken from that series' highest-rated episodes listed
below. Never mix in another series."""

# "What if these two fought?" Asked for by name. The narration names the
# real characters -- discussing them is commentary -- but the clips are
# original fighters, because drawing the real ones invites a claim.
VERSUS_FOCUS = """Pick two popular anime characters from DIFFERENT series for a "who would
win" fight, the kind fans argue about. Use the over-performing list for
which series are hot right now, and never repeat a matchup already
covered. Choose a close, interesting fight rather than a stomp.

Ground it in real feats and abilities from each series, then commit to a
winner and say why -- fence-sitting is what makes these videos boring.
The title names both, for example "What If Gojo Fought Goku?" -- in your
own words. Put both series in the tags."""

VERSUS_RULES = """Write exactly {scenes} scenes making ONE short vertical fight video, about
{seconds} seconds each, in this order:
1. The matchup: both fighters and their series, and the one question
   that decides the fight.
2. The first fighter's strongest feat or ability.
3. The second fighter's answer to it.
4. How the fight ends and who wins, with the deciding reason.

Each scene's narration must be {words_lo}-{words_hi} words of plain spoken English
-- no more, the voice has to fit inside a {seconds}-second clip. Open hard:
the first sentence asks the question, no "welcome back".

Each scene's "visual_query" is a prompt for a short animated clip, made
independently of the others. Never name a character, series or studio in
it, and never describe a recognisable costume or design: each fighter is
an ORIGINAL anime-style figure that only echoes the character's archetype
and power -- "a silver-haired swordsman in a long dark coat", "a
muscular brawler wreathed in orange flame". Use the SAME description for
a fighter every time they appear. Show ONE fighter per clip doing ONE
dramatic thing -- the video model drops a second figure -- except scene
4, which shows the winner's finishing move. Ten to twenty words, dynamic
anime fight action, no text or logos.

Set "short_worthy": false on all of them -- the whole video is the
Short."""

# Added to every narrated Short. Shorts are ranked on how much of the
# video people watch and how often they rewatch it, so the script is
# built to hold attention to the last word and loop cleanly.
RETENTION = """Hold the viewer to the very end:
- Within the first sentence, give a reason to stay: a surprising claim,
  real stakes, or a question the ending will answer.
- Early on, promise something the LAST scene pays off ("the last one
  breaks every rule", "it comes down to one move") -- an open loop.
- Every scene must add something new or raise the stakes. Cut anything
  that only restates.
- End on the payoff, not a summary or a sign-off, and phrase the final
  line so it flows naturally back into the first one -- a Short that
  loops cleanly gets rewatched."""

# For anime strands, by request: the real characters, drawn as close to
# their canonical design as the video model gets from a description. The
# model draws what is spelled out, not what a name implies, so the design
# is written in full -- and identically each time, which is also what
# keeps a character the same person from one clip to the next.
CANON = """CHARACTERS -- this replaces any rule above about original or unnamed
figures in "visual_query": show the REAL characters. In each
"visual_query", name the character and their series, then spell out their
canonical design exactly as fans know it -- age and build, face shape,
eye shape and usual expression, hair colour and style, scars or marks,
outfit, signature weapon or power effect. Age, build and face matter
most: without them the model draws every character as the same young,
round-faced shonen lead. For example
"Tanjiro Kamado from Demon Slayer, a boy with dark burgundy hair, a
forehead scar, hanafuda earrings and a green-and-black checkered haori,
swinging a black katana trailing swirling blue water". Write a
character's description IDENTICALLY every time they appear -- the story's
main character appears in every clip, looking exactly as they do in the
anime. Set each clip in the series' OWN place, named AND described by how
it looks on screen -- colours, architecture, sky, light: "on the grassy
deck of the Thousand Sunny under a bright blue sky", "on a Hidden Leaf
Village rooftop with the carved Hokage faces on the cliff behind". The
model knows characters far better than places, so a bare place name
comes out as a generic background. Never a generic background. The goal is a frame that could
have come straight from the original episode. Still ONE character per
clip doing ONE thing. 30 to 55 words. Anime characters only -- never a
real person's likeness."""

# The pictures come from the series' own wiki (official_images.py), so
# the model only has to say whose picture each scene needs.
OFFICIAL = """PICTURES: this video uses the series' official anime screenshots and manga
panels. Give every scene a "character": the full name of the ONE
character it shows, exactly as the series' wiki titles them (e.g.
"Roronoa Zoro", "Satoru Gojo"). Mostly the story's main character; name
another only when the scene is about them. In an animated video each
clip starts from an official screenshot of that character, so its
"visual_query" describes what happens from there: the motion and the
camera, with the character's face staying in view and no one else
stepping in."""

# A regular mix: one vertical Short of still images, one item per scene.
MIX_RULES = """Write exactly {scenes} scenes making ONE vertical Short. Each scene is ONE of
the different items: name it in the first few words, then give the single
most surprising thing about it.

Each scene's narration must be 18-24 words of plain spoken English. No
stage directions, no "welcome back", no asking for likes, no sign-off. The
first scene's first sentence must land a concrete, surprising fact
immediately -- a Short is watched from a feed with no title read first.

Set "short_worthy": false on all of them -- the whole video is the Short."""

# Music, not narration: original anime-style clips in deliberately
# different looks, so it feels like many shows without using any.
REEL_RULES = """This is a music reel, not a narrated video. Write exactly {scenes} scenes and
leave every "narration" as an empty string "".

Each scene's "visual_query" is a prompt for a short animated clip of ONE
iconic moment from the series' highest-rated episodes, one moment per
episode where the list allows, in story order, building to the most
famous one last. One character doing one dramatic thing, and where. No
text in the picture.

The title names the series and promises its best moments, under 60
characters. "chapter" can be empty. Set "short_worthy": false on all of
them."""


# The default: a video that is still worth watching in a year, which
# is what a channel built on search traffic needs.
EVERGREEN = """Do not react to or summarise any specific video; explain the underlying
subject so the video is still watchable in a year."""

# For a strand that is ABOUT what is new -- trailers, upcoming and
# just-released films -- the evergreen rule forbids the whole subject.
# What replaces it is a rule about facts: the script model's knowledge
# stops at its training date, so it will confidently invent a release
# date, a cast list or a box-office figure for a film it has never
# seen, and on a public channel that is the thing that gets a video
# corrected in the comments and disliked.
TIMELY = """This strand covers what is new: trailers, upcoming releases and films
that have just come out. Pick something that is clearly current in the
list above and talk about it directly -- what a trailer reveals or
hints at, what is known about a film, what its arrival means for its
franchise or the industry. Commentary and analysis, not a recap.

State as fact ONLY what the list above makes plain, or what was
settled long before the film was announced (an actor's earlier roles,
a franchise's history, how the comics went). Never give a release date,
a runtime, a cast member, a box-office figure or a plot detail you
cannot see in the list. If you are not certain, frame it as what the
trailer suggests or what fans expect, or leave it out."""


# The weekly long-form video: one character's story, 10-12 minutes. Built
# for what the anime essay channels that top median views do: analysis a
# fan has not heard before, not a plot summary -- which is also what keeps
# it clear of YouTube's "inauthentic content" rule on mass-produced video.
WEEKLY_FOCUS = """This is the channel's weekly long video: a CHARACTER DEEP DIVE, 10 to 12
minutes, about ONE character from the series named above -- pick the
character from that series whose story fans care about most and that
this channel has not covered yet. The whole video stays on that one
character and that one series.

It is analysis, not a recap. Walk through the character's story in
order, but at every turning point say WHY it matters: what it reveals
about them, what it cost them, how it changes what comes after. A fan
who has seen every episode should still learn something or see it
differently."""

WEEKLY_RULES = """Write exactly {scenes} scenes, in this order: the hook (who they are and the
question the video answers), where they came from, the turning points
of their story in order, their defining fights or moments, the people
who shaped them, and finally what the character means -- the payoff
that answers the opening question.

Each scene's narration is 65-80 words of plain spoken English -- no stage
directions, no "welcome back", no asking for likes or subscribes. The
first sentence of scene 1 gives a reason to stay: a surprising claim,
real stakes, or the question the ending answers. Around the middle,
tease what the final scene reveals. Every scene adds something new.

Facts must be canon. Name arcs, places, techniques and other characters
exactly as the series does. Never invent an episode or chapter number,
a quote, or an event you are not sure of -- leave it out instead.
Open scene 1 with one short line warning of spoilers.

Each scene's "chapter" names its part of the story, so the chapter list
reads as the character's timeline. "description" here is 3-4 sentences.
Set "short_worthy" to false everywhere."""


def build_prompt(candidates, covered, scenes, shorts, searched=(), niche=None,
                 illustrated=False, recent_titles=(), shorts_only=False,
                 animated=False, clip_seconds=5, timely=False, episodes=(),
                 mix=False, reel=False, versus=False, weekly=False):
    """The prompt, independent of which provider will answer it.

    mix: one vertical Short of several different items over stills.
    animated: the same, over generated video clips.
    reel: generated anime clips cut to music, no narration.
    versus: an animated "who would win" fight between two characters.
    weekly: the weekly long-form character deep dive.
    """
    focus = (REEL_FOCUS if reel else VERSUS_FOCUS if versus else
             MIX_FOCUS if mix else STORY_FOCUS if animated else DEEP_FOCUS)
    if weekly:
        focus = WEEKLY_FOCUS
        rules, visuals = WEEKLY_RULES.format(scenes=scenes), ""
    elif reel:
        rules, visuals = REEL_RULES.format(scenes=scenes), ""
    elif mix:
        rules = MIX_RULES.format(scenes=scenes)
        visuals = ILLUSTRATED_VISUALS if illustrated else SEARCHED_VISUALS
    elif animated:
        # The animated rules describe their own visual_query, because a
        # clip prompt is neither an archive search nor a still.
        # ~2.4 spoken words a second at the narration rate in use, so
        # the low end leaves the voice a little room inside the clip.
        rules = (VERSUS_RULES if versus else ANIMATED_RULES).format(
            scenes=scenes, seconds=clip_seconds,
            words_lo=round(clip_seconds * 2.0),
            words_hi=round(clip_seconds * 2.6))
        visuals = ""
    else:
        rules = (SHORTS_RULES if shorts_only else LONG_RULES).format(
            scenes=scenes, shorts=shorts)
        visuals = ILLUSTRATED_VISUALS if illustrated else SEARCHED_VISUALS

    if not reel and (shorts_only or animated or mix):
        rules += "\n\n" + RETENTION
    if animated and (niche or {}).get("characters"):
        rules += "\n\n" + CANON
    if (niche or {}).get("official_images") and (niche or {}).get("show"):
        rules += "\n\n" + OFFICIAL
    return PROMPT.format(
        format_rules=rules,
        evergreen=TIMELY if timely else EVERGREEN,
        focus=focus,
        niche=niche_block(niche) + episodes_block(
            episodes, count=scenes if (mix or reel) else 1),
        recent=recent_block(recent_titles),
        visuals=visuals,
        candidates="\n".join(_candidate_line(c) for c in candidates),
        covered="\n".join(f"- {c}" for c in covered) or "- (nothing yet)",
        searched="\n".join(f"- {s}" for s in searched) or "- (none found)",
        scenes=scenes,
        shorts=shorts,
    )


def generate_azure(endpoint, key, deployment, prompt):
    """Azure OpenAI. One attempt: a paid deployment is not a lottery.

    No temperature or max_tokens is sent. The GPT-5 series rejects
    temperature outright and renamed the token cap, and neither is worth
    having an opinion about here.
    """
    from openai import OpenAI          # only needed on the Azure path

    base = endpoint.rstrip("/")
    if not base.endswith("/openai/v1"):
        base = f"{base}/openai/v1"

    client = OpenAI(base_url=f"{base}/", api_key=key)
    response = client.chat.completions.create(
        model=deployment,
        messages=[{"role": "user", "content": prompt}],
        response_format={"type": "json_object"},
    )

    data = _parse(response.choices[0].message.content)
    if not data.get("scenes"):
        raise RuntimeError("azure returned no scenes")
    return data


def generate(api_key, model, prompt, fallbacks=()):
    client = genai.Client(api_key=api_key)

    # One overloaded model should not cost a day's video when an equally
    # free sibling is idle.
    models = [m for m in (model, *fallbacks) if m]
    for i, name in enumerate(models):
        try:
            return _ask(client, name, prompt)
        except RuntimeError:
            if i == len(models) - 1:
                raise
            print(f"[script] falling back to {models[i + 1]}")


def _parse(text):
    """Parse the model's JSON, tolerating a stray markdown fence."""
    text = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if fence:
        text = fence.group(1)
    return json.loads(text)
