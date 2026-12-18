from wikipulse_mcp.events import parse
from wikipulse_mcp.store import WindowStore

from .conftest import ev, synthetic_events


def make_store(events=None, retention=60):
    s = WindowStore(retention, source="test")
    for e in events or synthetic_events():
        s.add(parse(e))
    return s


def test_clock_is_stream_time_and_window_is_half_open():
    s = make_store([ev(0, "A"), ev(60, "A"), ev(120, "A")])
    assert s.trending_pages(1, "enwiki", True, False, 5)["pages"][0]["edits"] == 1
    assert s.trending_pages(2, "enwiki", True, False, 5)["pages"][0]["edits"] == 2


def test_retention_evicts_old_events():
    s = make_store([ev(0, "Old"), ev(200, "New")], retention=1)
    assert [c.title for c in s.events] == ["New"]


def test_bots_and_non_articles_excluded_by_default():
    s = make_store()
    titles = {p["title"] for p in s.trending_pages(60, None, False, False, 50)["pages"]}
    assert not any(t.startswith("Q") for t in titles)
    assert "Talk:Something" not in titles


def test_spike_detected():
    top = make_store().spiking_pages(5, 15, None, 3, 3)["pages"][0]
    assert top["title"] == "Volcano eruption 2026"
    assert top["baseline_edits"] == 0


def test_edit_war_detected():
    wars = make_store().edit_wars(30, None, 2, 5)["pages"]
    assert wars[0]["title"] == "Contested topic"
    assert wars[0]["reverts"] == 4
    assert wars[0]["distinct_editors"] == 2


def test_new_pages_and_warning_when_window_exceeds_history():
    s = make_store()
    assert s.new_pages(10, "enwiki", False, 20)["total"] == 6
    assert "warning" not in s.trending_pages(30, None, True, False, 1)
    assert "warning" in s.trending_pages(60, None, True, False, 1)


def test_review_regressions():
    s = WindowStore()
    # one person reverting twice plus an unrelated editor is not a war
    for i, (user, comment) in enumerate([("Solo", "Undid revision 1"), ("Other", "typo"), ("Solo", "Reverted edit")]):
        s.add(parse(ev(60 + i * 10, "Lonely page", user=user, comment=comment)))
    # a page whose rate fell vs baseline is not a spike
    for i in range(12):
        s.add(parse(ev(100 + i * 60, "Cooling page", user=f"A{i % 3}")))
    for i in range(3):
        s.add(parse(ev(1000 + i * 30, "Cooling page", user=f"B{i}")))
    s.add(parse(ev(1100, "Lonely page", type="log", user="Admin")))
    assert s.edit_wars(30, None, 2, 10)["pages"] == []
    assert "Cooling page" not in [p["title"] for p in s.spiking_pages(5, 15, None, 3, 10, 2)["pages"]]
    assert s.page_activity("Lonely page", "enwiki", 60)["summary"]["edits"] == 3
    assert "warning" in s.spiking_pages(5, 30, None, 3, 10)


async def test_web_fetch_blocks_private_hosts():
    from wikipulse_evals.agents import WebToolbox

    for url in ["http://127.0.0.1:8000/mcp", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd"]:
        text, err = await WebToolbox().call("fetch_url", {"url": url})
        assert err and "fetch failed" in text, url
