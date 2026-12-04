#!/usr/bin/env python3
"""Verify that a Heroku release succeeded and all scaled dynos come back up.

Uses the Heroku Platform API v3 with HEROKU_API_KEY from the environment.
Stdlib-only so it runs on any GitHub Actions runner without extra installs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable


API_BASE = "https://api.heroku.com"
ACCEPT_HEADER = "application/vnd.heroku+json; version=3"


class HerokuAPIError(RuntimeError):
    """Raised when a Heroku Platform API call fails."""


def heroku_get(
    path: str,
    api_key: str,
    extra_headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> Any:
    headers = {
        "Accept": ACCEPT_HEADER,
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "fire-deploy-check/1.0",
    }
    if extra_headers:
        headers.update(extra_headers)

    req = urllib.request.Request(f"{API_BASE}{path}", headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise HerokuAPIError(f"GET {path} failed with HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise HerokuAPIError(f"GET {path} failed: {exc.reason}") from exc


def get_expected_formation(
    app: str,
    api_key: str,
    fetcher: Callable[..., Any] = heroku_get,
) -> dict[str, int]:
    formation = fetcher(f"/apps/{app}/formation", api_key)
    expected: dict[str, int] = {}
    for entry in formation:
        qty = int(entry.get("quantity") or 0)
        if qty > 0:
            expected[entry["type"]] = qty
    return expected


def get_latest_release(
    app: str,
    api_key: str,
    fetcher: Callable[..., Any] = heroku_get,
) -> dict[str, Any] | None:
    releases = fetcher(
        f"/apps/{app}/releases",
        api_key,
        extra_headers={"Range": "version ..; order=desc, max=1"},
    )
    if not releases:
        return None
    return releases[0]


def get_slug_commit(
    app: str,
    slug_id: str,
    api_key: str,
    fetcher: Callable[..., Any] = heroku_get,
) -> str | None:
    slug = fetcher(f"/apps/{app}/slugs/{slug_id}", api_key)
    return slug.get("commit")


def commit_matches(actual: str | None, expected: str) -> bool:
    if not actual:
        return False
    a = actual.lower()
    e = expected.lower()
    return a.startswith(e) or e.startswith(a)


def summarize_dynos(dynos: list[dict[str, Any]], expected_types: set[str]) -> str:
    relevant = [d for d in dynos if d.get("type") in expected_types]
    if not relevant:
        return "(no dynos)"
    parts = []
    for d in sorted(relevant, key=lambda x: x.get("name", "")):
        rel_ver = (d.get("release") or {}).get("version", "?")
        parts.append(f"{d.get('name')}={d.get('state')}(v{rel_ver})")
    return ", ".join(parts)


def wait_for_dynos(
    app: str,
    api_key: str,
    expected_commit: str | None = None,
    timeout_seconds: int = 180,
    interval_seconds: float = 5.0,
    fetcher: Callable[..., Any] = heroku_get,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    expected_formation = get_expected_formation(app, api_key, fetcher=fetcher)
    if not expected_formation:
        raise RuntimeError(f"App {app} has no scaled dynos in formation.")

    expected_types = set(expected_formation.keys())
    deadline = monotonic() + timeout_seconds
    last_summary = "(not yet polled)"
    verified_slug_commits: dict[str, str | None] = {}

    while True:
        release = get_latest_release(app, api_key, fetcher=fetcher)
        if release is None:
            last_summary = "no releases found"
        else:
            release_id = release["id"]
            release_version = release.get("version")
            release_status = release.get("status")

            if release_status == "failed":
                raise RuntimeError(
                    f"Release v{release_version} ({release_id}) failed."
                )

            commit_ok = True
            if expected_commit:
                slug_id = (release.get("slug") or {}).get("id")
                if not slug_id:
                    commit_ok = False
                else:
                    if slug_id not in verified_slug_commits:
                        verified_slug_commits[slug_id] = get_slug_commit(
                            app, slug_id, api_key, fetcher=fetcher
                        )
                    actual_commit = verified_slug_commits[slug_id]
                    commit_ok = commit_matches(actual_commit, expected_commit)
                    if not commit_ok:
                        last_summary = (
                            f"latest release v{release_version} has commit "
                            f"{actual_commit!r}, waiting for {expected_commit!r}"
                        )

            if commit_ok and release_status != "succeeded":
                last_summary = (
                    f"release v{release_version} status is {release_status!r}"
                )
            elif commit_ok and release_status == "succeeded":
                dynos = fetcher(f"/apps/{app}/dynos", api_key)
                last_summary = (
                    f"v{release_version}: "
                    f"{summarize_dynos(dynos, expected_types)}"
                )

                crashed = [
                    d
                    for d in dynos
                    if d.get("type") in expected_types
                    and (d.get("release") or {}).get("id") == release_id
                    and d.get("state") == "crashed"
                ]
                if crashed:
                    names = ", ".join(sorted(d.get("name", "?") for d in crashed))
                    raise RuntimeError(
                        f"Dyno(s) crashed on release v{release_version}: {names} "
                        f"({last_summary})"
                    )

                up_counts: dict[str, int] = {t: 0 for t in expected_types}
                for d in dynos:
                    dtype = d.get("type")
                    if (
                        dtype in expected_types
                        and (d.get("release") or {}).get("id") == release_id
                        and d.get("state") == "up"
                    ):
                        up_counts[dtype] += 1

                if all(
                    up_counts[t] >= qty for t, qty in expected_formation.items()
                ):
                    print(
                        f"All dynos up for {app} on release v{release_version}: "
                        f"{summarize_dynos(dynos, expected_types)}"
                    )
                    return {
                        "release_id": release_id,
                        "release_version": release_version,
                        "formation": expected_formation,
                        "dynos": dynos,
                    }

        print(f"Waiting for {app} dynos: {last_summary}", flush=True)
        if monotonic() >= deadline:
            raise TimeoutError(
                f"Timed out after {timeout_seconds}s waiting for {app} dynos "
                f"(expected {expected_formation}; last state: {last_summary})"
            )
        sleep(interval_seconds)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Wait for a Heroku app's release and scaled dynos to come up."
    )
    parser.add_argument("--app", default="fc-firebot", help="Heroku app name")
    parser.add_argument(
        "--expected-commit",
        default=None,
        help="Git commit SHA expected in the latest release slug",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=180,
        help="Maximum seconds to wait for dynos to come up (default: 180)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=5.0,
        help="Seconds between polls (default: 5)",
    )
    args = parser.parse_args(argv)

    api_key = os.environ.get("HEROKU_API_KEY", "").strip()
    if not api_key:
        print("Error: HEROKU_API_KEY environment variable is not set.", file=sys.stderr)
        return 1

    try:
        wait_for_dynos(
            app=args.app,
            api_key=api_key,
            expected_commit=args.expected_commit,
            timeout_seconds=args.timeout,
            interval_seconds=args.interval,
        )
    except (HerokuAPIError, RuntimeError, TimeoutError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
