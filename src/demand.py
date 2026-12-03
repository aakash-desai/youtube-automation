"""What people actually type into YouTube search.

The trending chart shows what is being watched; it says nothing about what
is being looked for. YouTube's autocomplete endpoint answers the second
question: a phrase only gets suggested if real users search it often
enough, so the suggestion list is a free, keyless read on demand.

Two honest limits:
  - there are no volume numbers, only "popular enough to suggest", so
    treat position as a weak relative signal and nothing more;
  - the endpoint is undocumented. A few hundred calls from one IP is fine,
    thousands get a 429 or a captcha page instead of JSON. One run makes
    one call per seed.
"""

import json

import requests

SUGGEST = "https://suggestqueries.google.com/complete/search"

# client=firefox returns plain JSON. client=youtube wraps it in JSONP that
# has to be string-sliced before parsing, for no benefit.
CLIENT = "firefox"

HEADERS = {"User-Agent": "yt-autopilot/1.0 (automated video pipeline)"}


def suggestions(seed, region="US", language="en", timeout=20):
    """Live YouTube search suggestions for one seed phrase, best first."""
    r = requests.get(
        SUGGEST,
        params={"client": CLIENT, "ds": "yt", "q": seed,
                "hl": language, "gl": region.lower()},
        headers=HEADERS,
        timeout=timeout,
    )
    if r.status_code != 200:
        raise LookupError(f"suggest returned HTTP {r.status_code} for {seed!r}")

    # No charset header, and non-English suggestions arrive mangled unless
    # the body is decoded explicitly.
    r.encoding = "utf-8"
    try:
        payload = json.loads(r.text)
    except ValueError:
        # A captcha page rather than JSON means we are being rate limited.
        raise LookupError(f"suggest returned non-JSON for {seed!r} (rate limited?)")

    if not isinstance(payload, list) or len(payload) < 2:
        return []
    return [s for s in payload[1] if isinstance(s, str)]


def searched_for(seeds, region="US", language="en", limit=25):
    """Suggestions across several seeds, deduped, keeping best-first order.

    A failing seed is skipped rather than raising: demand is an extra
    signal for the script model, never a reason to lose the day's video.
    """
    found, seen = [], set()
    for seed in seeds:
        try:
            results = suggestions(seed, region, language)
        except (LookupError, requests.RequestException) as exc:
            print(f"[demand] {seed!r}: {exc}")
            continue
        for phrase in results:
            key = phrase.lower().strip()
            # Drop the seed echoed back; it carries no new information.
            if key and key != seed.lower().strip() and key not in seen:
                seen.add(key)
                found.append(phrase)

    if found:
        print(f"[demand] {len(found)} search phrases from {len(seeds)} seed(s): "
              + ", ".join(found[:4]) + ("..." if len(found) > 4 else ""))
    return found[:limit]
