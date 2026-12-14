"""Offline tests. The HTML below is SYNTHETIC: it reproduces the structure observed on
https://vdp.do/en/programs/ and https://vdp.do/en/programs/<slug> (2026-12-14): a Next.js page
whose React Server Components payload carries the scope as JSON."""
import json
import logging

import pytest

from scrapers import common, vdpdo


def _asset(identifier, type="web", in_scope=(), out_of_scope=()):
    return {"identifier": identifier, "type": type, "environment": "production",
            "in_scope": list(in_scope), "out_of_scope": list(out_of_scope), "testing": "",
            "excluded_vrt": [], "bounty": True, "source": None, "has_testing": False}


def _push(text):
    return f"<script>self.__next_f.push({json.dumps([1, text])})</script>"


def _page(name="Numetria", assets=(), out_of_scope=(), rewards=()):
    rsc = (
        '7e:["$","$L7e",null,{"assets":' + json.dumps(list(assets))
        + ',"outOfScope":' + json.dumps(list(out_of_scope), ensure_ascii=False)
        + ',"labels":{"outOfScope":"Out of scope","noOutOfScope":"No exclusions."}}]\n'
    )
    dds = "".join(f'<dd class="tabular-nums ">{r}</dd>' for r in rewards)
    # The payload is split in several chunks, as on the real site.
    return (
        f"<html><body><h1 class='x'><span>Programa de divulgación responsable de {name}</span></h1>"
        f"<p>Description: secret.example.com</p><dl>{dds}"
        '<dd class="tabular-nums text-muted-foreground">No reward</dd></dl>'
        + _push(rsc[:40]) + _push(rsc[40:]) + "</body></html>"
    )


def test_assets_types_and_bare_wildcards():
    p = vdpdo.build_program("numetria", _page(assets=[
        _asset("https://ecf.numetria.com", "api"),
        _asset("http://numetria.com"),
        _asset("medios.numetria.com", "other", in_scope=["Bucket de medios"]),
        _asset("*.firmely.io"),
        _asset("*foo.com"),
        _asset("https://*.vdp.do/", out_of_scope=["https://ctf.vdp.do/"]),
        _asset("api.example.com", ""),
        _asset("lib.example.com", "source_code"),
    ]))
    assert [(e["target"], e["type"]) for e in p["targets"]["in_scope"]] == [
        ("https://ecf.numetria.com", "api"),
        ("http://numetria.com", "web-application"),
        ("medios.numetria.com", "other"),
        ("*.firmely.io", "wildcard"),
        ("*.foo.com", "wildcard"),
        ("https://*.vdp.do/", "wildcard"),
        ("api.example.com", "api"),
        ("lib.example.com", "source-code"),
    ]
    assert p["targets"]["out_of_scope"] == [{"target": "https://ctf.vdp.do/", "type": "web-application"}]
    assert (p["id"], p["name"], p["public"], p["disabled"], p["managed"]) == (
        "numetria", "Numetria", True, False, None)


def test_free_text_exclusions_are_other_unless_bare_target():
    p = vdpdo.build_program("x", _page(assets=[_asset("x.example.com")], out_of_scope=[
        "Ingeniería social y phishing", "*legacy.example.com", "Servicios de terceros (hosting)",
    ]))
    assert p["targets"]["out_of_scope"] == [
        {"target": "Ingeniería social y phishing", "type": "other"},
        {"target": "*.legacy.example.com", "type": "wildcard"},
        {"target": "Servicios de terceros (hosting)", "type": "other"},
    ]


def test_bounty_from_reward_table():
    usd = vdpdo.build_program("a", _page(rewards=["US$120–US$160", "US$10–US$25", "US$60–US$120"]))
    none = vdpdo.build_program("b", _page())
    dop = vdpdo.build_program("c", _page(rewards=["RD$5,000–RD$10,000"]))
    mixed = vdpdo.build_program("d", _page(rewards=["US$100", "RD$5,000"]))
    assert (usd["min_bounty"], usd["max_bounty"]) == (10, 160)
    assert (none["min_bounty"], none["max_bounty"]) == (None, None)
    assert (dop["min_bounty"], dop["max_bounty"]) == (None, None)
    assert (mixed["min_bounty"], mixed["max_bounty"]) == (None, None)


def test_description_is_not_read():
    assert "secret.example.com" not in json.dumps(vdpdo.build_program("a", _page(assets=[_asset("a.example.com")])))


def test_page_without_scope_data_fails():
    with pytest.raises(ValueError):
        vdpdo.build_program("a", "<html><body><h1>Maintenance</h1></body></html>")


def test_no_target_warns(caplog):
    with caplog.at_level(logging.WARNING, logger="scrapers"):
        p = vdpdo.build_program("a", _page())
    assert p["targets"]["in_scope"] == [] and "no target found" in caplog.text


# ------------------------------------------------------------------ crawl

LISTING = """<html><body><a href="/en/programs">Programs</a>
<a href="/en/programs/birdtur">Birdtur</a><a href="/en/programs/vdp-do">View</a>
<a href="/en/programs/birdtur">View program</a></body></html>"""


class FakeFetcher:
    calls: list[str] = []

    def __init__(self, *a, **k):
        pass

    def get(self, url):
        FakeFetcher.calls.append(url)
        if url == vdpdo.LIST_URL:
            return LISTING
        slug = url.rsplit("/", 1)[1]
        return _page(slug.title(), assets=[_asset(f"{slug}.example.com")])


@pytest.fixture
def fake(monkeypatch, tmp_path):
    FakeFetcher.calls = []
    monkeypatch.setattr(vdpdo, "Fetcher", FakeFetcher)
    monkeypatch.setattr(common, "DATA_DIR", tmp_path)
    return tmp_path


def test_crawl_dedups_listing(fake, caplog):
    with caplog.at_level(logging.INFO, logger="scrapers"):
        out = vdpdo.crawl()
    assert [p["id"] for p in out] == ["birdtur", "vdp-do"]
    assert f"[2/2] {vdpdo.LIST_URL}vdp-do" in caplog.text


def test_cli_only_and_dry_run(fake):
    common.run_cli("vdpdo", vdpdo.crawl, ["--only", "vdp-do"])
    assert FakeFetcher.calls[-1] == f"{vdpdo.LIST_URL}vdp-do"
    assert not (fake / "vdpdo_data.json").exists()


def test_cli_full_run_writes_file(fake):
    common.run_cli("vdpdo", vdpdo.crawl, [])
    assert [p["id"] for p in json.loads((fake / "vdpdo_data.json").read_text())] == ["birdtur", "vdp-do"]
