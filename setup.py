"""One-command setup. Run this once, locally, after cloning:

    python setup.py

It collects your keys, mints the YouTube refresh token, validates everything
against the real APIs, pushes all five secrets into the GitHub repo, and
optionally triggers the first run. Safe to re-run -- it overwrites secrets
rather than duplicating them.
"""

import base64
import json
import re
import subprocess
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# readonly is not needed to upload -- it is here so setup can show you which
# channel you just authorised, before you commit to it.
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
API = "https://api.github.com"


def bootstrap():
    """Install what this script needs, so the user runs one command, not two."""
    need = []
    for module, package in [
        ("requests", "requests"),
        ("nacl", "pynacl"),
        ("yaml", "PyYAML"),
        ("google_auth_oauthlib", "google-auth-oauthlib"),
    ]:
        try:
            __import__(module)
        except ImportError:
            need.append(package)

    if not need:
        return

    print(f"Installing {', '.join(need)} ...")
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-q", *need],
        capture_output=True, text=True,
    )
    if result.returncode == 0:
        return

    # Homebrew and system Python on macOS (and Debian) refuse to install into
    # themselves under PEP 668. The error text is cryptic, so translate it.
    if "externally-managed-environment" in (result.stderr + result.stdout):
        sys.exit(
            "\nThis Python refuses package installs (PEP 668). Use a virtual\n"
            "environment, then run setup again:\n\n"
            "    python3 -m venv .venv\n"
            "    source .venv/bin/activate\n"
            "    python setup.py\n"
        )
    sys.exit(f"\npip install failed:\n{result.stderr or result.stdout}")


bootstrap()

import requests  # noqa: E402
import yaml  # noqa: E402
from nacl import encoding, public  # noqa: E402

# Google retires Gemini model ids on a schedule -- gemini-2.5-flash stopped
# accepting new users on 1 December 2026. Read the id from config.yaml so
# there is one place to change it, not two that can drift apart.
FALLBACK_MODEL = "gemini-3.8-flash"


def configured_model():
    try:
        return yaml.safe_load((ROOT / "config.yaml").read_text())["script"]["model"]
    except Exception:
        return FALLBACK_MODEL


def ask(prompt, url=None):
    if url:
        print(f"\n  Get it here: {url}")
    while True:
        value = input(f"  {prompt}: ").strip()
        if value:
            return value
        print("  (required)")


def step(n, title):
    print(f"\n{'=' * 64}\n  STEP {n}  {title}\n{'=' * 64}")


# --------------------------------------------------------------- validation

def check_gemini(key):
    model = configured_model()
    r = requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent",
        params={"key": key},
        json={"contents": [{"parts": [{"text": "Reply with the word ok."}]}]},
        timeout=30,
    )
    if r.status_code == 200:
        return None

    body = r.text[:300]
    low = body.lower()

    # "High demand" / 503 means Google authenticated the key and then ran out
    # of capacity, so the key is proven good. Refusing it here would block
    # setup on someone else's traffic; the pipeline retries and falls back to
    # another model at run time anyway.
    transient = ("high demand", "overloaded", "unavailable", "try again",
                 "resource_exhausted")
    if r.status_code in (429, 500, 503) or any(m in low for m in transient):
        print(f"\n  NOTE: {model} is busy right now, not a problem with your key.")
        print("  The key reached Google and authenticated, so it is accepted.")
        print("  At run time the pipeline retries and falls back to the models")
        print("  listed under script.fallback_models in config.yaml.")
        return None

    # A retired model reads as a key problem unless the cause is named.
    if "no longer available" in body or "not found" in low:
        return (f"model {model!r} was rejected by Google:\n    {body}\n"
                f"    The key may be fine -- set script.model in config.yaml "
                f"to a current model and re-run.")
    if "PERMISSION_DENIED" in body or r.status_code == 403:
        return (f"HTTP {r.status_code}: {body}\n"
                f"    Usually an API-key restriction that omits Generative "
                f"Language API, or the YouTube key pasted by mistake.")
    return f"HTTP {r.status_code}: {body}"


def check_youtube(key):
    r = requests.get(
        "https://www.googleapis.com/youtube/v3/videos",
        params={
            "part": "snippet", "chart": "mostPopular",
            "regionCode": "US", "videoCategoryId": "28",
            "maxResults": 1, "key": key,
        },
        timeout=30,
    )
    if r.status_code != 200:
        return f"HTTP {r.status_code}: {r.text[:200]}"
    return None


def collect(label, prompt, url, validator):
    """Ask for a key and re-ask until it actually works against the live API."""
    while True:
        value = ask(prompt, url)
        print("  checking ...", end=" ", flush=True)
        error = validator(value)
        if error is None:
            print("OK")
            return value
        print(f"FAILED\n  {error}\n  Try again.")


# -------------------------------------------------------------------- oauth

def mint_refresh_token():
    from google_auth_oauthlib.flow import InstalledAppFlow

    default = ROOT / "client_secret.json"
    if default.exists():
        path = default
        print(f"  Using {default.name}")
    else:
        path = Path(ask("Full path to your downloaded client_secret.json"))
        if not path.exists():
            sys.exit(f"not found: {path}")

    print("\n  A browser will open. Google will show a red 'unverified app'")
    print("  warning -- that is expected. Click Advanced -> Go to ... (unsafe).")
    print("\n  IMPORTANT: if you are asked to choose an account, pick the one")
    print("  that owns the channel you want to publish to. Brand Accounts are")
    print("  listed separately from your personal Google account.")
    input("  Press Enter to continue ...")

    flow = InstalledAppFlow.from_client_secrets_file(str(path), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")

    if not creds.refresh_token:
        sys.exit(
            "No refresh token returned. Revoke this app at\n"
            "https://myaccount.google.com/permissions and run setup again."
        )

    confirm_channel(creds.token)
    return creds.client_id, creds.client_secret, creds.refresh_token


def confirm_channel(access_token):
    """Show which channel this token uploads to, and make the user confirm."""
    r = requests.get(
        "https://www.googleapis.com/youtube/v3/channels",
        params={"part": "snippet,statistics", "mine": "true"},
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=30,
    )
    if r.status_code != 200:
        print(f"\n  Could not read the channel (HTTP {r.status_code}).")
        print("  Uploads may still work; verify in YouTube Studio after the run.")
        return

    items = r.json().get("items", [])
    if not items:
        sys.exit(
            "\n  That Google account has NO YouTube channel, so uploads will\n"
            "  fail. Create one at youtube.com, or re-run setup and pick the\n"
            "  account that owns your channel."
        )

    snippet = items[0]["snippet"]
    stats = items[0].get("statistics", {})
    print(f"\n  Connected channel: {snippet['title']}")
    print(f"  Channel ID:        {items[0]['id']}")
    print(f"  Existing videos:   {stats.get('videoCount', '?')}")

    if input("\n  Is this the right channel? [Y/n]: ").strip().lower() not in ("", "y"):
        sys.exit(
            "\n  Stopped. Revoke access at https://myaccount.google.com/permissions\n"
            "  then re-run setup and choose the correct account."
        )


# ------------------------------------------------------------------- github

def repo_slug():
    """Read owner/name out of the configured git remote."""
    url = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        capture_output=True, text=True, cwd=ROOT,
    ).stdout.strip()
    match = re.search(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?$", url)
    if not match:
        sys.exit(f"could not parse owner/repo from remote: {url!r}")
    return match.group(1), match.group(2)


def put_secrets(token, owner, repo, secrets):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    base = f"{API}/repos/{owner}/{repo}/actions/secrets"

    r = requests.get(f"{base}/public-key", headers=headers, timeout=30)
    if r.status_code == 404:
        sys.exit(f"repo {owner}/{repo} not found, or the token lacks access")
    if r.status_code == 401:
        sys.exit("GitHub rejected the token (401). Check it has 'repo' scope.")
    r.raise_for_status()
    pubkey = r.json()

    box = public.SealedBox(
        public.PublicKey(pubkey["key"].encode(), encoding.Base64Encoder())
    )

    for name, value in secrets.items():
        body = {
            "encrypted_value": base64.b64encode(
                box.encrypt(value.encode())
            ).decode(),
            "key_id": pubkey["key_id"],
        }
        resp = requests.put(
            f"{base}/{name}", headers=headers, json=body, timeout=30
        )
        resp.raise_for_status()
        print(f"  set {name}")


def trigger(token, owner, repo):
    r = requests.post(
        f"{API}/repos/{owner}/{repo}/actions/workflows/publish.yml/dispatches",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
        json={"ref": "main"},
        timeout=30,
    )
    if r.status_code == 204:
        return True
    print(f"  could not trigger automatically (HTTP {r.status_code})")
    return False


# --------------------------------------------------------------------- main

def main():
    owner, repo = repo_slug()
    print(f"\nyt-autopilot setup  ->  {owner}/{repo}")

    step(1, "API keys")
    gemini = collect(
        "GEMINI_API_KEY", "Gemini API key",
        "https://aistudio.google.com/apikey", check_gemini,
    )
    youtube = collect(
        "YOUTUBE_API_KEY", "YouTube Data API v3 key",
        "https://console.cloud.google.com/apis/credentials", check_youtube,
    )

    step(2, "YouTube upload authorisation")
    client_id, client_secret, refresh = mint_refresh_token()
    print("  refresh token obtained")

    step(3, "Push secrets to GitHub")
    print("\n  Need a GitHub token with 'repo' scope (classic).")
    print("  Opening the creation page -- tick 'repo', generate, copy it.")
    try:
        webbrowser.open("https://github.com/settings/tokens/new?scopes=repo"
                        "&description=yt-autopilot%20setup")
    except Exception:
        pass
    gh = ask("GitHub token")

    put_secrets(gh, owner, repo, {
        "GEMINI_API_KEY": gemini,
        "YOUTUBE_API_KEY": youtube,
        "YT_CLIENT_ID": client_id,
        "YT_CLIENT_SECRET": client_secret,
        "YT_REFRESH_TOKEN": refresh,
    })

    step(4, "First run")
    if input("  Trigger a run now? [Y/n]: ").strip().lower() in ("", "y"):
        if trigger(gh, owner, repo):
            print(f"\n  Started. Watch it at:")
            print(f"  https://github.com/{owner}/{repo}/actions")
            print("\n  Takes 20-35 min. The video lands PRIVATE in YouTube")
            print("  Studio -- that is correct until your API audit clears.")
    else:
        print(f"  Run it later from the Actions tab.")

    print("\nDone. You can delete client_secret.json now if you like.")
    print("\nOne task left, and it is the slow one: submit the YouTube API")
    print("audit so uploads can go public. Until it is approved every upload")
    print("is force-locked to private, whatever the API asks for.")
    print("  https://support.google.com/youtube/contact/yt_api_form")
    print("Then set upload.privacy: public in config.yaml.\n")


if __name__ == "__main__":
    main()
