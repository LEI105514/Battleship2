"""Fail closed unless SonarQube Cloud passed the gate for the checked-out revision."""

import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


REPO = "LEI105514/Battleship2"
PROJECT = "LEI105514_Battleship2"
APP_ID = 12526
APP_SLUG = "sonarqubecloud"
CHECK_NAME = "SonarCloud Code Analysis"
TIMEOUT_SECONDS = 300
POLL_SECONDS = 10


class NoRedirect(HTTPRedirectHandler):
    """Do not forward the workflow token to another URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def expected_context(details_url, pr_number):
    url = urlsplit(details_url or "")
    if (url.scheme, url.netloc, url.path) != (
        "https",
        "sonarcloud.io",
        "/dashboard",
    ):
        return False
    values = parse_qs(url.query, keep_blank_values=True)
    if values.get("id") != [PROJECT]:
        return False
    if pr_number:
        return values.get("pullRequest") == [pr_number] and "branch" not in values
    return values.get("branch") == ["main"] and "pullRequest" not in values


def passed(check_runs, sha, pr_number):
    matching = []
    for check in check_runs:
        app = check.get("app") or {}
        if (
            check.get("head_sha") == sha
            and check.get("name") == CHECK_NAME
            and app.get("id") == APP_ID
            and app.get("slug") == APP_SLUG
            and expected_context(check.get("details_url"), pr_number)
        ):
            matching.append(check)
    if not matching:
        return False
    if len(matching) != 1:
        raise RuntimeError("Ambiguous SonarQube Cloud checks for this revision.")
    check = matching[0]
    if check.get("status") != "completed":
        return False
    if check.get("conclusion") != "success" or (check.get("output") or {}).get(
        "title"
    ) != "Quality Gate passed":
        raise RuntimeError(
            f"SonarQube Cloud did not pass the Quality Gate for {sha}: "
            f"{check.get('conclusion')}."
        )
    return True


def main():
    sha = os.environ["EXPECTED_SHA"]
    pr_number = os.environ.get("PR_NUMBER", "")
    if (
        not re.fullmatch(r"[a-f0-9]{40}", sha)
        or (pr_number and not re.fullmatch(r"[1-9][0-9]*", pr_number))
        or os.environ["GITHUB_REPOSITORY"].casefold() != REPO.casefold()
    ):
        raise RuntimeError("Invalid repository, revision or pull request context.")
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if actual != sha:
        raise RuntimeError(f"Checked-out revision differs from expected revision {sha}.")

    params = urlencode(
        {"check_name": CHECK_NAME, "app_id": APP_ID, "filter": "latest", "per_page": 100}
    )
    api = f"https://api.github.com/repos/{REPO}/commits/{sha}/check-runs?{params}"
    request = Request(
        api,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    opener = build_opener(NoRedirect())
    deadline = time.monotonic() + TIMEOUT_SECONDS
    print(f"Waiting for the official SonarQube Cloud Quality Gate for {sha}.", flush=True)
    while (remaining := deadline - time.monotonic()) > 0:
        with opener.open(request, timeout=min(remaining, 15)) as response:
            payload = json.load(response)
        checks = payload["check_runs"]
        if not isinstance(checks, list) or payload.get("total_count") != len(checks):
            raise RuntimeError("Incomplete or invalid GitHub Checks API response.")
        if passed(checks, sha, pr_number):
            print(f"SonarQube Cloud Quality Gate passed for {sha}.")
            return
        time.sleep(max(0, min(POLL_SECONDS, deadline - time.monotonic())))
    raise TimeoutError(f"No matching completed SonarQube Cloud gate for {sha} in time.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Quality Gate validation failed: {error}", file=sys.stderr)
        sys.exit(1)
