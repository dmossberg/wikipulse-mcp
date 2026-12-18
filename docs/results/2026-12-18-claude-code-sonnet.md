# WikiPulse eval run `20261218-113525`

- Suite: `wikipulse-core`; target: `stdio`; fixture: `fixtures/live-20261218-1115.jsonl.gz`
- Stream window: 20.0 min of history, 42343 events, as_of 2026-12-18T11:35:24Z
- Elapsed: 562.7 s

## Layer 1: protocol contract: 71/71 checks pass


## Layer 2: tool correctness vs oracle: 11/11 tasks pass

| Task | Tool | Result | Detail |
|---|---|---|---|
| trending_all_10m | `trending_pages` | PASS |  |
| trending_enwiki_15m | `trending_pages` | PASS |  |
| trending_by_editors_15m | `trending_pages` | PASS |  |
| trending_wikidata_bots_5m | `trending_pages` | PASS |  |
| spiking_default | `spiking_pages` | PASS |  |
| spiking_enwiki_3m | `spiking_pages` | PASS |  |
| edit_wars_all_20m | `edit_wars` | PASS |  |
| new_pages_all_10m | `new_pages` | PASS |  |
| new_pages_enwiki_20m | `new_pages` | PASS |  |
| wiki_activity_5m | `wiki_activity` | PASS |  |
| status | `stream_status` | PASS |  |

## Layer 3: agent evals (claude-code:sonnet, 3 trial(s) per task)

| Condition | Pass rate | Answer accuracy | Tasks pass@k | Tasks pass^k | Mean tool calls | Tool errors | Tokens in/out | p50 / p95 latency |
|---|---|---|---|---|---|---|---|---|
| mcp | 90% | 90% | 90% | 90% | 1.0 | 0 | 239,405/6,760 | 4.9s / 5.6s |
| web | 10% | 10% | 10% | 10% | 1.6 | 7 | 134,477/23,585 | 37.0s / 230.3s |

### Per task

| Task | mcp | web |
|---|---|---|
| top_enwiki_article | 3/3 (1.0 calls) | 3/3 (1.0 calls) |
| busiest_wiki | 3/3 (1.0 calls) | 0/3 (2.0 calls) |
| new_articles_enwiki | 3/3 (1.0 calls) | 0/3 (1.0 calls) |
| breaking_news_candidate | 3/3 (1.0 calls) | 0/3 (1.3 calls) |
| top3_cross_wiki | 3/3 (1.0 calls) | 0/3 (2.0 calls) |
| edit_war_check | 3/3 (1.0 calls) | 0/3 (1.7 calls) |
| dewiki_drilldown | 3/3 (1.0 calls) | 0/3 (1.3 calls) |
| most_collaborative | 3/3 (1.0 calls) | 0/3 (1.7 calls) |
| unknown_page | 0/3 (1.0 calls) | 0/3 (1.0 calls) |
| history_available | 3/3 (1.0 calls) | 0/3 (3.0 calls) |

### Failures

- `mcp/unknown_page#0`: edits: got 0, expected None
- `mcp/unknown_page#1`: edits: got 0, expected None
- `mcp/unknown_page#2`: edits: got 0, expected None
- `web/busiest_wiki#0`: wiki: got None, expected 'commonswiki'; bot_share: got None, expected 0.731
- `web/busiest_wiki#1`: wiki: got 'commons.wikimedia.org', expected 'commonswiki'; bot_share: got 0.56, expected 0.731 ±0.01
- `web/busiest_wiki#2`: wiki: got None, expected 'commonswiki'; bot_share: got None, expected 0.731
- `web/new_articles_enwiki#0`: count: got 2, expected 5 ±0.0
- `web/new_articles_enwiki#1`: count: got 2, expected 5 ±0.0
- `web/new_articles_enwiki#2`: count: got 2, expected 5 ±0.0
- `web/breaking_news_candidate#0`: title: got 'Yair Tzaban', expected 'Carrie Johnson'
- `web/breaking_news_candidate#1`: title: got 'Yair Tzaban', expected 'Carrie Johnson'
- `web/breaking_news_candidate#2`: title: got 'Michael Schumacher', expected 'Carrie Johnson'
- `web/top3_cross_wiki#0`: titles: overlap 0.00 (need 0.66); got None, expected ['Azadlıq meydanı (Dərbənd)', 'Attenti al lupo', 'Alan Grizot']
- `web/top3_cross_wiki#1`: titles: overlap 0.00 (need 0.66); got None, expected ['Azadlıq meydanı (Dərbənd)', 'Attenti al lupo', 'Alan Grizot']
- `web/top3_cross_wiki#2`: titles: overlap 0.00 (need 0.66); got ['Love Bite (2026 film)', 'Chung Jin-suk (politician)', 'Kirti Chandra Sahu'], expected ['Azadlıq meydanı (Dərbənd)', 'Attenti al lupo', 'Alan Grizot']
- `web/edit_war_check#0`: title: got None, expected 'Abishek Porel'; reverts: got None, expected 4
- `web/edit_war_check#1`: title: got None, expected 'Abishek Porel'; reverts: got None, expected 4
- `web/edit_war_check#2`: title: got None, expected 'Abishek Porel'; reverts: got None, expected 4
- `web/dewiki_drilldown#0`: distinct_editors: got 2, expected 3 ±0.0; net_bytes: got 14, expected 550 ±0.0
- `web/dewiki_drilldown#1`: title: got 'Nerida G. Wilson', expected ['Hans-Joachim Würzner', 'Kurfürstendamm-Krawall von 1931', 'Sonig', 'Flugplatz Juist', 'Wyschejschaja Liha (Frauenfußball)']; distinct_editors: got 1, expected 3 ±0.0; net_bytes: got 98, expected 550 ±0.0
- `web/dewiki_drilldown#2`: title: got 'Nerida G. Wilson', expected ['Hans-Joachim Würzner', 'Kurfürstendamm-Krawall von 1931', 'Sonig', 'Flugplatz Juist', 'Wyschejschaja Liha (Frauenfußball)']; distinct_editors: got 1, expected 3 ±0.0; net_bytes: got 98, expected 550 ±0.0
- `web/most_collaborative#0`: title: got 'Love Bite (2026 film)', expected ['René Mandal Jensen', 'Abishek Porel', 'Hans-Joachim Würzner', 'Whopper']
- `web/most_collaborative#1`: title: got 'Love Bite (2026 film)', expected ['René Mandal Jensen', 'Abishek Porel', 'Hans-Joachim Würzner', 'Whopper']; distinct_editors: got 2, expected 3 ±0.0
- `web/most_collaborative#2`: title: got 'Avengers: Doomsday', expected ['René Mandal Jensen', 'Abishek Porel', 'Hans-Joachim Würzner', 'Whopper']; distinct_editors: got 2, expected 3 ±0.0
- `web/unknown_page#0`: edits: got 0, expected None
- `web/unknown_page#1`: edits: got 0, expected None
- `web/unknown_page#2`: edits: got 0, expected None
- `web/history_available#0`: minutes: got None, expected 20.0
- `web/history_available#1`: minutes: got None, expected 20.0
- `web/history_available#2`: minutes: got None, expected 20.0
