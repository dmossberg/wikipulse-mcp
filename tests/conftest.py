import gzip
import json
import random
from datetime import UTC, datetime, timedelta

import pytest

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def ev(
    sec: float, title: str, *, wiki="enwiki", user="Alice", bot=False, type="edit", ns=0, delta=10, comment="copyedit"
):
    host = {"enwiki": "en.wikipedia.org", "dewiki": "de.wikipedia.org", "wikidatawiki": "www.wikidata.org"}[wiki]
    return {
        "dt": (T0 + timedelta(seconds=sec)).isoformat().replace("+00:00", "Z"),
        "timestamp": int((T0 + timedelta(seconds=sec)).timestamp()),
        "wiki": wiki,
        "server_name": host,
        "title": title,
        "type": type,
        "bot": bot,
        "user": user,
        "namespace": ns,
        "length": {"old": 100, "new": 100 + delta},
        "comment": comment,
    }


def synthetic_events(seed: int = 7) -> list[dict]:
    """30 minutes of background noise plus a clear spike, an edit war and some new pages."""
    rnd = random.Random(seed)
    out = []
    pages = [f"Background {i}" for i in range(40)]
    for _ in range(1500):
        out.append(
            ev(
                rnd.uniform(0, 1800),
                rnd.choice(pages),
                wiki=rnd.choice(["enwiki", "dewiki"]),
                user=f"U{rnd.randint(1, 60)}",
                delta=rnd.randint(-50, 200),
            )
        )
    for _ in range(400):
        out.append(ev(rnd.uniform(0, 1800), f"Q{rnd.randint(1, 50)}", wiki="wikidatawiki", user="DataBot", bot=True))
    for i in range(25):  # breaking news: burst in the last 4 minutes
        out.append(ev(1560 + i * 9, "Volcano eruption 2026", user=f"Reporter{i % 9}", delta=300))
    for i, user in enumerate(["Hawk", "Dove", "Hawk", "Dove", "Hawk"]):
        out.append(
            ev(
                1200 + i * 60,
                "Contested topic",
                user=user,
                delta=(-400 if i % 2 else 400),
                comment="Undid revision 123 by X" if i else "add claim",
            )
        )
    for i in range(6):
        out.append(ev(1500 + i * 30, f"Brand new {i}", type="new", user=f"Creator{i}", delta=2000))
    out.append(ev(1700, "Talk:Something", ns=1))
    out.sort(key=lambda e: e["dt"])
    return out


@pytest.fixture(scope="session")
def fixture_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("fx") / "synthetic.jsonl.gz"
    with gzip.open(path, "wt") as fh:
        for e in synthetic_events():
            fh.write(json.dumps(e) + "\n")
    return str(path)
