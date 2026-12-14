"""Offline tests. The HTML below is SYNTHETIC: it reproduces the structure observed on
https://cvd.cert.lv/programs and https://cvd.cert.lv/programs/view/<id> (2026-12-14)."""
import json
import logging
from datetime import datetime, timezone

import pytest

from scrapers import certlv, common


def _card(pid, name):
    return f"""
    <div class="col-xxl-3 col-md-6"><div class="d-block card">
      <a href="/programs/view/{pid}"><img class="card-img-top" src="/x.png" alt=""></a>
      <a class="text-title" href="/programs/view/{pid}"><div class="card-body">
        <h4 class="mt-0">{name}</h4><p class="text-muted">Description...</p>
      </div></a>
    </div></div>"""


def _listing(*cards):
    return f"<html><body><div class='row'>{''.join(_card(*c) for c in cards)}</div></body></html>"


def _scope(side, kind, items):
    lis = "".join(f"<li>{i}</li>" for i in items)
    return f'<li>Label:<ul id="scope_{side}_{kind}">{lis}</ul></li>'


def _program(in_scope=None, out_scope=None, end="31.12.2027 12:00:00"):
    in_scope, out_scope = in_scope or {}, out_scope or {}
    blocks = lambda side, d: "".join(_scope(side, k, d.get(k, [])) for k in ("1", "2", "3"))
    return f"""<html><body>
    <div class="col-md-3"><div class="mb-2"><h5>Programmas sākums</h5><p>19.02.2024 09:00:00</p></div></div>
    <div class="col-md-3"><div class="mb-2"><h5>Programmas beigas</h5><p>{end}   </p></div></div>
    <h5>Apraksts:</h5><div class="border"><p>Tvērumā ir iekļauts 10.9.9.0/24, secret.example.lv</p></div>
    <label>Testēšanas apgabals:</label><ul>{blocks(1, in_scope)}</ul>
    <label>Netestējamais apgabals:</label><ul>{blocks(0, out_scope)}</ul>
    </body></html>"""


def test_listing():
    assert certlv.parse_listing(_listing(("93", "Latvenergo"), ("11", "Jūrmalas  pašvaldība"))) == [
        ("93", "Latvenergo"), ("11", "Jūrmalas pašvaldība"),
    ]


def test_scope_lists_types_and_bare_wildcards():
    p = certlv.build_program("30", "airBaltic", _program(
        in_scope={
            "1": ["*airbaltic.com", "*.aslimnica.lv", "api.example.lv", "https://www.example.lv"],
            "2": ["87.246.161.0/24", "87.246.161.51"],
            "3": ["https://play.google.com/store/apps/details?id=lv.x",
                  "https://apps.apple.com/lv/app/x/id1", "https://github.com/offseq"],
        },
        out_scope={"1": ["c.nic.lv"], "3": ["https://www.example.lv/auth/init"]},
    ))
    assert [(e["target"], e["type"]) for e in p["targets"]["in_scope"]] == [
        ("*.airbaltic.com", "wildcard"),
        ("*.aslimnica.lv", "wildcard"),
        ("api.example.lv", "api"),
        ("https://www.example.lv", "web-application"),
        ("87.246.161.0/24", "ip-address"),
        ("87.246.161.51", "ip-address"),
        ("https://play.google.com/store/apps/details?id=lv.x", "mobile-application-android"),
        ("https://apps.apple.com/lv/app/x/id1", "mobile-application-ios"),
        ("https://github.com/offseq", "other"),
    ]
    assert p["targets"]["out_of_scope"] == [
        {"target": "c.nic.lv", "type": "web-application"},
        {"target": "https://www.example.lv/auth/init", "type": "web-application"},
    ]
    assert (p["id"], p["name"], p["public"], p["disabled"], p["managed"]) == ("30", "airBaltic", True, False, None)
    assert (p["min_bounty"], p["max_bounty"]) == (None, None)


def test_description_is_not_read():
    out = json.dumps(certlv.build_program("1", "X", _program(in_scope={"1": ["a.example.lv"]})))
    assert "10.9.9.0" not in out and "secret.example.lv" not in out


def test_ended_program_is_disabled():
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    ended = certlv.build_program("1", "X", _program({"1": ["a.lv"]}, end="31.12.2026 23:00:00"), now=now)
    running = certlv.build_program("2", "Y", _program({"1": ["a.lv"]}, end="01.04.2027 17:00:00"), now=now)
    assert ended["disabled"] is True and running["disabled"] is False


def test_empty_scope_warns(caplog):
    with caplog.at_level(logging.WARNING, logger="scrapers"):
        p = certlv.build_program("9", "ALL", _program())
    assert p["targets"]["in_scope"] == [] and "no target found" in caplog.text


# ------------------------------------------------------------------ crawl

# Past the last page, the site serves the last page again.
PAGES = {1: _listing(("93", "A"), ("11", "B")), 2: _listing(("7", "C")), 3: _listing(("7", "C"))}


class FakeFetcher:
    calls: list[str] = []

    def __init__(self, *a, **k):
        pass

    def get(self, url):
        FakeFetcher.calls.append(url)
        if "?page=" in url:
            return PAGES.get(int(url.rsplit("=", 1)[1]), PAGES[3])
        return _program({"1": [f"p{url.rsplit('/', 1)[1]}.example.lv"]})


@pytest.fixture
def fake(monkeypatch, tmp_path):
    FakeFetcher.calls = []
    monkeypatch.setattr(certlv, "Fetcher", FakeFetcher)
    monkeypatch.setattr(common, "DATA_DIR", tmp_path)
    return tmp_path


def test_crawl_stops_when_a_page_repeats(fake, caplog):
    with caplog.at_level(logging.INFO, logger="scrapers"):
        out = certlv.crawl()
    assert [p["id"] for p in out] == ["93", "11", "7"]
    assert [c for c in FakeFetcher.calls if "?page=" in c] == [f"{certlv.LIST_URL}?page={n}" for n in (1, 2, 3)]
    assert out[2]["targets"]["in_scope"] == [{"target": "p7.example.lv", "type": "web-application"}]
    assert f"[3/3] {certlv.LIST_URL}/view/7" in caplog.text


def test_cli_only_and_dry_run(fake):
    common.run_cli("certlv", certlv.crawl, ["--only", "11"])
    assert FakeFetcher.calls[-1] == f"{certlv.LIST_URL}/view/11"
    assert not (fake / "certlv_data.json").exists()


def test_cli_full_run_writes_file(fake):
    common.run_cli("certlv", certlv.crawl, [])
    assert [p["id"] for p in json.loads((fake / "certlv_data.json").read_text())] == ["11", "7", "93"]
