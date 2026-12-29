"""Commit this run's new state entries on top of whatever main has now.

    python src/record_state.py "publish: 2026-12-29"

Rebasing state/published.json fails whenever another run appended to it
since this one checked out: both add an entry at the end of the same
list, git calls that a conflict, and the record of a video that is
already live is lost. So instead of merging text, this takes main's
current file and appends only the entries this run added.
"""

import json
import os
import subprocess
import sys
import time

PATH = "state/published.json"


def git(*args, check=True):
    return subprocess.run(["git", *args], check=check,
                          capture_output=True, text=True).stdout


def load_ref(ref):
    return json.loads(git("show", f"{ref}:{PATH}"))


def added(ours, base, field):
    seen = {json.dumps(x, sort_keys=True) for x in base.get(field, [])}
    return [x for x in ours.get(field, []) if json.dumps(x, sort_keys=True) not in seen]


def main():
    message = sys.argv[1]
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    with open(PATH, encoding="utf-8") as f:
        ours = json.load(f)
    base = load_ref("HEAD")
    new = {field: added(ours, base, field) for field in ("videos", "topics")}
    if not any(new.values()):
        print("nothing to record")
        return

    for attempt in range(1, 4):
        git("fetch", "-q", "origin", branch)
        merged = load_ref(f"origin/{branch}")
        for field, items in new.items():
            have = {json.dumps(x, sort_keys=True) for x in merged.get(field, [])}
            merged.setdefault(field, []).extend(
                x for x in items if json.dumps(x, sort_keys=True) not in have)
        git("reset", "-q", "--hard", f"origin/{branch}")
        with open(PATH, "w", encoding="utf-8") as f:
            f.write(json.dumps(merged, indent=2) + "\n")   # as main.py writes it
        git("add", PATH)
        git("commit", "-q", "-m", message)
        if subprocess.run(["git", "push", "-q", "origin", f"HEAD:{branch}"]).returncode == 0:
            print(f"recorded {len(new['videos'])} video(s) on attempt {attempt}")
            return
        print(f"push attempt {attempt} failed, retrying")
        time.sleep(5)
    sys.exit("could not record state/published.json after 3 attempts")


if __name__ == "__main__":
    main()
