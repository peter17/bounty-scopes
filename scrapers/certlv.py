"""CERT.LV CVD - https://cvd.cert.lv (Latvian national vulnerability disclosure platform)

Reconnaissance findings (2026-12-14): server-rendered HTML, robots.txt allows everything.
  * GET /programs?page=N
      -> 12 program cards per page (`<a href="/programs/view/<id>">`, name in `<h4>`).
         A page past the last one repeats the last page, so the crawl stops on the first page
         that brings no new program.
  * GET /programs/view/<id>
      -> structured scope: `<ul id="scope_<in>_<kind>">` with one `<li>` per target, where
         <in> is 1 (Testēšanas apgabals, in scope) or 0 (Netestējamais apgabals, out of scope)
         and <kind> is 1 (Domēna vārdi, domains), 2 (IP apakštīkli, IPs / CIDRs) or 3 (Citi,
         other: URLs, store links...). Also the program end date (Programmas beigas).

Mapping:
  id        = numeric id from the URL (as a string)
  name      = card title on the listing
  public    = True (the listing only shows public programs)
  disabled  = the end date (Programmas beigas) is in the past
  managed   = None
  scope     = the scope_* lists. Wildcards are written without the dot on some programs
              (`*airbaltic.com`): they become `*.airbaltic.com`.
  bounty    = null: these are VDPs (thank-you letters, no money). The description and the
              rules are prose and are not read.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

from .common import (
    Fetcher,
    SuspiciousDrop,
    fix_wildcard,
    load_previous,
    make_program,
    progress,
    run_cli,
)
from .scopetext import guess_type

log = logging.getLogger("scrapers.certlv")

PLATFORM = "certlv"
BASE_URL = "https://cvd.cert.lv"
LIST_URL = f"{BASE_URL}/programs"
MAX_PAGES = 30  # safety net against endless pagination

_VIEW_RE = re.compile(r"^/programs/view/(\d+)/?$")
_SCOPE_ID_RE = re.compile(r"^scope_([01])_(\d)$")


def parse_listing(html: str) -> list[tuple[str, str]]:
    """[(id, name)] of the program cards on one listing page."""
    soup = BeautifulSoup(html, "html.parser")
    out: dict[str, str] = {}
    for a in soup.select("a.text-title[href]"):
        m = _VIEW_RE.match(a["href"].replace(BASE_URL, ""))
        h4 = a.find("h4")
        if m and h4:
            out.setdefault(m.group(1), " ".join(h4.get_text(" ").split()))
    return list(out.items())


def _entry(text: str, kind: str) -> dict:
    target = fix_wildcard(" ".join(text.split()))
    typ = "ip-address" if kind == "2" else guess_type(target)
    return {"target": target, "type": typ}


def parse_end_date(soup: BeautifulSoup) -> datetime | None:
    for h5 in soup.find_all("h5"):
        if "beigas" in h5.get_text().lower():  # "Programmas beigas"
            p = h5.find_next_sibling("p")
            m = re.search(r"\d{2}\.\d{2}\.\d{4}(?: \d{2}:\d{2}:\d{2})?", p.get_text() if p else "")
            if m:
                fmt = "%d.%m.%Y %H:%M:%S" if " " in m.group() else "%d.%m.%Y"
                return datetime.strptime(m.group(), fmt).replace(tzinfo=timezone.utc)
    return None


def build_program(pid: str, name: str, html: str, now: datetime | None = None) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    in_scope, out_of_scope = [], []
    for ul in soup.find_all("ul", id=_SCOPE_ID_RE):
        side, kind = _SCOPE_ID_RE.match(ul["id"]).groups()
        for li in ul.find_all("li", recursive=False):
            if li.get_text(strip=True):
                (in_scope if side == "1" else out_of_scope).append(_entry(li.get_text(" "), kind))
    end = parse_end_date(soup)
    program = make_program(
        id=pid,
        name=name,
        public=True,
        disabled=bool(end and end < (now or datetime.now(timezone.utc))),
        managed=None,
        in_scope=in_scope,
        out_of_scope=out_of_scope,
    )
    log.debug("  %s: %d in scope, %d out of scope, ends %s", pid,
              len(program["targets"]["in_scope"]), len(program["targets"]["out_of_scope"]), end)
    if not program["targets"]["in_scope"]:
        log.warning("%s (%s): no target found", pid, name)
    return program


def list_programs(fetcher: Fetcher) -> list[tuple[str, str]]:
    items: dict[str, str] = {}
    for page in range(1, MAX_PAGES + 1):
        url = f"{LIST_URL}?page={page}"
        log.info("Page %d: %s", page, url)
        new = [(i, n) for i, n in parse_listing(fetcher.get(url)) if i not in items]
        if not new:
            break
        items.update(new)
        log.info("  %d programs so far", len(items))
    return list(items.items())


def crawl(limit: int | None = None, only: list[str] | None = None) -> list[dict]:
    fetcher = Fetcher(BASE_URL, delay=1.0)
    items = list_programs(fetcher)
    if only:
        known = {i for i, _ in items}
        for pid in only:
            if pid not in known:
                log.warning("%s is not on the listing", pid)
        items = [(i, n) for i, n in items if i in only]
    elif limit:
        items = items[:limit]

    log.info("Fetching %d program pages", len(items))
    previous = load_previous(PLATFORM)
    results, failures = [], []
    for n, (pid, name) in enumerate(items, 1):
        url = f"{LIST_URL}/view/{pid}"
        progress(n, len(items), url)
        try:
            results.append(build_program(pid, name, fetcher.get(url)))
        except (requests.RequestException, ValueError) as exc:
            log.warning("Failed on %s: %s", pid, exc)
            failures.append(pid)
            if pid in previous:
                results.append(previous[pid])
    if failures:
        log.warning("%d program(s) failed: %s", len(failures), ", ".join(failures[:10]))
    if items and len(failures) > max(1, 0.1 * len(items)):
        raise SuspiciousDrop(f"{len(failures)}/{len(items)} programs failed")
    return results


def main() -> None:
    run_cli(PLATFORM, crawl)


if __name__ == "__main__":
    main()
