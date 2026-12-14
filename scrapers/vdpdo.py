"""VDP.DO - https://vdp.do (Dominican Republic / Caribbean)

Reconnaissance findings (2026-12-14): a server-rendered Next.js site, robots.txt allows
everything for generic user agents (it only blocks AI training crawlers).
  * GET /en/programs/
      -> the open programs, each linked as `/en/programs/<slug>`. No pagination (6 programs).
  * GET /en/programs/<slug>
      -> the React Server Components payload (`self.__next_f.push([1, "..."])` scripts)
         carries the scope as JSON: `"assets": [{"identifier", "type" (web / api / other),
         "environment", "in_scope": [notes], "out_of_scope": [excluded sub-targets],
         "bounty", ...}], "outOfScope": ["free-text exclusion", ...]`.
         The rewards table is rendered as `<dd class="tabular-nums">US$10–US$25</dd>` cells.

Mapping:
  id        = slug
  name      = the page's <h1>, without the generic "Programa de divulgación responsable de "
  public    = True (`visibility` is "public" on every listed program), disabled = False,
  managed   = None
  in scope  = assets[].identifier; type from assets[].type (`web` -> web-application,
              `api` -> api, `other` -> other, missing -> guessed from the target; unknown
              types are kept, slugified, and logged at INFO). A wildcard host gives `wildcard`. `*foo.com` becomes `*.foo.com`.
              assets[].in_scope holds notes ("Bucket de medios"), not targets: not read.
  out scope = assets[].out_of_scope (excluded sub-targets) + outOfScope[] (free text, kept as
              `other` unless it contains a target).
  bounty    = min / max of the US$ amounts in the rewards table; null if there is none, or if
              another currency (RD$...) appears.
"""
from __future__ import annotations

import html as htmllib
import json
import logging
import re

import requests

from .common import (
    Fetcher,
    SuspiciousDrop,
    fix_wildcard,
    load_previous,
    make_program,
    parse_bounty_range,
    progress,
    run_cli,
    slugify,
)
from .scopetext import extract_tokens, guess_type

log = logging.getLogger("scrapers.vdpdo")

PLATFORM = "vdpdo"
BASE_URL = "https://vdp.do"
LIST_URL = f"{BASE_URL}/en/programs/"

TYPE_MAP = {"web": "web-application", "api": "api", "other": "other"}
NAME_PREFIX_RE = re.compile(r"^programa de divulgaci[oó]n responsable de\s+", re.I)

_PUSH_RE = re.compile(r"self\.__next_f\.push\((\[.*?\])\)</script>", re.S)
_LINK_RE = re.compile(r'href="/en/programs/([a-z0-9][a-z0-9-]*)/?"')
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S)
_REWARD_CELL_RE = re.compile(r'<dd class="tabular-nums[^"]*">([^<]*)</dd>')
_DOLLAR_CUR_RE = re.compile(r"\b([A-Z]{1,3})\$")


def rsc_payload(html: str) -> str:
    """Concatenated string chunks of the Next.js RSC payload."""
    out = []
    for raw in _PUSH_RE.findall(html):
        try:
            chunk = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if len(chunk) > 1 and isinstance(chunk[1], str):
            out.append(chunk[1])
    return "".join(out)


def _json_list_after(payload: str, key: str) -> list:
    """The JSON array that follows the first `"key":[` in the payload ([] if absent)."""
    marker = f'"{key}":['
    i = payload.find(marker)
    if i < 0:
        return []
    value, _ = json.JSONDecoder().raw_decode(payload, i + len(marker) - 1)
    return value if isinstance(value, list) else []


def _host_is_wildcard(target: str) -> bool:
    return re.sub(r"^[a-z][a-z0-9+.-]*://", "", target, flags=re.I).startswith("*.")


def asset_entry(asset: dict) -> dict | None:
    target = fix_wildcard(" ".join(str(asset.get("identifier") or "").split()))
    if not target:
        return None
    raw = str(asset.get("type") or "").strip().lower()
    if _host_is_wildcard(target):
        typ = "wildcard"
    elif raw in TYPE_MAP:
        typ = TYPE_MAP[raw]
    elif not raw:
        typ = guess_type(target)
    else:
        typ = slugify(raw)
        log.info("Unknown VDP.DO asset type %r for %s", raw, target)
    return {"target": target, "type": typ}


def exclusion_entries(text: str) -> list[dict]:
    text = fix_wildcard(" ".join(str(text).split()))
    if not text:
        return []
    tokens = extract_tokens(text)
    # A bare target ("https://ctf.vdp.do/") is a clean exclusion; a sentence stays as is.
    if len(tokens) == 1 and tokens[0].rstrip("/") == text.rstrip("/"):
        return [{"target": text, "type": "wildcard" if _host_is_wildcard(text) else guess_type(text)}]
    return [{"target": text, "type": "other"}]


def reward_range(html: str) -> tuple[int | None, int | None]:
    cells = [htmllib.unescape(c) for c in _REWARD_CELL_RE.findall(html)]
    cells = [c for c in cells if re.search(r"\d", c)]
    # "US$10" -> "USD 10"; any other "XX$" (RD$...) becomes an unknown currency -> null.
    cells = [_DOLLAR_CUR_RE.sub(lambda m: "USD " if m.group(1) == "US" else "XXX ", c) for c in cells]
    return parse_bounty_range(cells)


def program_name(html: str, slug: str) -> str:
    m = _H1_RE.search(html)
    name = " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", m.group(1))).split()) if m else ""
    return NAME_PREFIX_RE.sub("", name).strip() or slug


def build_program(slug: str, html: str) -> dict:
    payload = rsc_payload(html)
    if '"assets":[' not in payload:
        raise ValueError("no scope data in the page (site changed?)")
    assets = [a for a in _json_list_after(payload, "assets") if isinstance(a, dict)]
    in_scope, out_of_scope = [], []
    for a in assets:
        if (e := asset_entry(a)) is not None:
            in_scope.append(e)
        for excluded in a.get("out_of_scope") or []:
            out_of_scope += exclusion_entries(excluded)
    for text in _json_list_after(payload, "outOfScope"):
        if isinstance(text, str):
            out_of_scope += exclusion_entries(text)
    min_b, max_b = reward_range(html)
    program = make_program(
        id=slug,
        name=program_name(html, slug),
        public=True,
        disabled=False,
        managed=None,
        min_bounty=min_b,
        max_bounty=max_b,
        in_scope=in_scope,
        out_of_scope=out_of_scope,
    )
    log.debug("  %s: %d in scope, %d out of scope, bounty %s-%s", slug,
              len(program["targets"]["in_scope"]), len(program["targets"]["out_of_scope"]), min_b, max_b)
    if not program["targets"]["in_scope"]:
        log.warning("%s: no target found", slug)
    return program


def list_programs(fetcher: Fetcher) -> list[str]:
    log.info("Listing: %s", LIST_URL)
    slugs = list(dict.fromkeys(_LINK_RE.findall(fetcher.get(LIST_URL))))
    log.info("  %d programs", len(slugs))
    return slugs


def crawl(limit: int | None = None, only: list[str] | None = None) -> list[dict]:
    fetcher = Fetcher(BASE_URL, delay=1.0)
    slugs = list_programs(fetcher)
    if only:
        for slug in only:
            if slug not in slugs:
                log.warning("%s is not on the listing", slug)
        slugs = [s for s in slugs if s in only]
    elif limit:
        slugs = slugs[:limit]

    log.info("Fetching %d program pages", len(slugs))
    previous = load_previous(PLATFORM)
    results, failures = [], []
    for i, slug in enumerate(slugs, 1):
        url = f"{LIST_URL}{slug}"
        progress(i, len(slugs), url)
        try:
            results.append(build_program(slug, fetcher.get(url)))
        except (requests.RequestException, ValueError) as exc:
            log.warning("Failed on %s: %s", slug, exc)
            failures.append(slug)
            if slug in previous:
                results.append(previous[slug])
    if failures:
        log.warning("%d program(s) failed: %s", len(failures), ", ".join(failures[:10]))
    if slugs and len(failures) > max(1, 0.1 * len(slugs)):
        raise SuspiciousDrop(f"{len(failures)}/{len(slugs)} programs failed")
    return results


def main() -> None:
    run_cli(PLATFORM, crawl)


if __name__ == "__main__":
    main()
