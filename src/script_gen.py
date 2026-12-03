"""Turn trending titles into a narrated video script.

Uses Gemini's free tier. To switch to Claude Haiku 5.5 (~4 cents/month at one
video a day), replace the generate() body with an anthropic.Anthropic() call --
the prompt and the returned JSON shape stay identical.
"""

import json
import re

from google import genai

PROMPT = """You write scripts for a faceless YouTube channel.

Each video below recently beat its OWN channel's typical view count. The
multiple is how far above that channel's own median it landed, so a high
multiple means the TOPIC pulled -- not that the channel is large:

{candidates}

These are topics this channel has ALREADY covered -- do not repeat them:
{covered}

Pick the single strongest theme from that list and write an original
explainer about it. Favour a high multiple over a high raw view count.
Do not react to or summarise any specific video; explain the underlying
subject so the video is still watchable in a year.

Write exactly {scenes} scenes. Each scene's narration must be 55-75 words of
plain spoken English -- no stage directions, no "welcome back", no asking for
likes. Scene 1 must open with a concrete hook in the first sentence.

Mark exactly {shorts} scenes with "short_worthy": true. A short-worthy scene
must stand completely on its own without the scenes around it.

Each scene needs a "visual_query": two or three common English words for a
stock-footage search (e.g. "server room", "city traffic night"). Use literal
physical subjects, never abstractions like "innovation" or "the future".

Return ONLY this JSON, no markdown fence:

{{
  "title": "clickable title, under 70 characters",
  "description": "2-3 sentence YouTube description",
  "tags": ["8 to 12 lowercase tags"],
  "topic": "short slug naming the theme, for the dedupe list",
  "scenes": [
    {{"narration": "...", "visual_query": "...", "short_worthy": false}}
  ]
}}"""


def _candidate_line(c):
    """One research result as a prompt bullet."""
    if c.get("multiple"):
        return (f'- "{c["title"]}" -- {c["multiple"]}x {c["channel"]}\'s normal '
                f'({c["views"]:,} views)')
    # Trending fallback: no per-channel baseline was available.
    return f'- "{c["title"]}" ({c["channel"]}, {c["views"]:,} views)'


def generate(api_key, model, candidates, covered, scenes, shorts):
    client = genai.Client(api_key=api_key)
    prompt = PROMPT.format(
        candidates="\n".join(_candidate_line(c) for c in candidates),
        covered="\n".join(f"- {c}" for c in covered) or "- (nothing yet)",
        scenes=scenes,
        shorts=shorts,
    )

    resp = client.models.generate_content(
        model=model,
        contents=prompt,
        config={"response_mime_type": "application/json"},
    )

    data = _parse(resp.text)
    if not data.get("scenes"):
        raise RuntimeError("model returned no scenes")
    return data


def _parse(text):
    """Parse the model's JSON, tolerating a stray markdown fence."""
    text = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if fence:
        text = fence.group(1)
    return json.loads(text)
