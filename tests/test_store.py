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
