import copy
import io
import json
from datetime import date
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from bet_tracker import live_scores
from bet_tracker.live_scores import LiveScores, event_teams, league_key
from bet_tracker.web import create_app

DAY = date(2026, 12, 26)

TEAMS = {
    "BOS": ("Boston", "Celtics"),
    "NY": ("New York", "Knicks"),
    "GS": ("Golden State", "Warriors"),
    "PHI": ("Philadelphia", "76ers"),
    "LAL": ("Los Angeles", "Lakers"),
    "LAC": ("LA", "Clippers"),
    "WSH": ("Washington", "Wizards"),
    "CLEM": ("Clemson", "Tigers"),
    "AUB": ("Auburn", "Tigers"),
    "DUKE": ("Duke", "Blue Devils"),
}


def side(home_away: str, abbreviation: str, score: str) -> dict:
    location, name = TEAMS[abbreviation]
    return {
        "homeAway": home_away,
        "score": score,
        "team": {
            "abbreviation": abbreviation,
            "location": location,
            "name": name,
            "displayName": f"{location} {name}",
            "shortDisplayName": name,
        },
    }


def game(
    away="NY",
    home="BOS",
    score=("79", "84"),
    state="in",
    name="STATUS_IN_PROGRESS",
    detail="4:12 - 3rd",
    period=3,
    clock="4:12",
    start="2026-12-26T17:00Z",
    **competition,
) -> dict:
    """Build an event in ESPN's format."""
    status = {
        "period": period,
        "displayClock": clock,
        "type": {"name": name, "state": state, "shortDetail": detail},
    }
    competitors = [side("home", home, score[1]), side("away", away, score[0])]
    return {
        "date": start,
        "competitions": [
            {"status": status, "competitors": competitors, **competition}
        ],
    }


FINAL = {"state": "post", "name": "STATUS_FINAL", "detail": "Final", "period": 4}
SCHEDULED = {"state": "pre", "name": "STATUS_SCHEDULED", "detail": "12/26", "period": 0}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail any test that would reach the real network."""

    def refuse(*args, **kwargs):
        pytest.fail("Tried to use the network")

    monkeypatch.setattr(live_scores, "urlopen", refuse)


@pytest.fixture
def nba_bet(make_bet):
    def make(event="Celtics vs Knicks", **overrides):
        fields = {"id": 1, "league": "NBA", "timestamp": "2026-12-26T12:00:00-05:00"}
        return make_bet(event=event, **fields | overrides)

    return make


def scores_for(bet, *events) -> dict:
    return LiveScores(fetch=lambda *_: {"events": list(events)}).for_bets([bet])


# --- Matching ---


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ("Celtics vs Knicks", ("Celtics", "Knicks")),
        ("Celtics VS. Knicks", ("Celtics", "Knicks")),
        ("Celtics v Knicks", ("Celtics", "Knicks")),
        ("Knicks @ Celtics", ("Knicks", "Celtics")),
        ("Knicks at Celtics", ("Knicks", "Celtics")),
        ("Knicks - Celtics", ("Knicks", "Celtics")),
        ("Super Bowl LXI", None),
        ("Celtics @", None),
    ],
)
def test_event_teams(event, expected):
    assert event_teams(event) == expected


@pytest.mark.parametrize(
    ("league", "sport", "expected"),
    [
        ("NBA", "Basketball", "NBA"),
        (" nfl ", "Football", "NFL"),
        ("College Football", "Football", "NCAAF"),
        ("NCAA", "Basketball", "NCAAB"),
        ("NCAA", "Football", "NCAAF"),
        ("NCAA", "Baseball", None),
        ("Premier League", "Soccer", None),
    ],
)
def test_league_key(make_bet, league, sport, expected):
    assert league_key(make_bet(league=league, sport=sport)) == expected


@pytest.mark.parametrize(
    ("event", "away", "home"),
    [
        ("Celtics vs Knicks", "NY", "BOS"),
        ("Knicks @ Celtics", "NY", "BOS"),
        ("New York Knicks at Boston Celtics", "NY", "BOS"),
        ("Boston vs New York", "NY", "BOS"),
        ("NYK @ bos", "NY", "BOS"),
        ("GSW @ WAS", "GS", "WSH"),
        ("Sixers vs. LA Lakers", "PHI", "LAL"),
        ("Celtics vs Knicks (Game 2)", "NY", "BOS"),
        ("Celtics vs Knicks - Christmas Day", "NY", "BOS"),
    ],
)
def test_matches_team_names(nba_bet, event, away, home):
    assert 1 in scores_for(nba_bet(event), game("LAC", "GS"), game(away, home))


@pytest.mark.parametrize(
    "event", ["Celtics vs Lakers", "Celtics vs Celtics", "Celtics", "Heat @ Bulls"]
)
def test_no_match(nba_bet, event):
    assert scores_for(nba_bet(event), game()) == {}


def test_ambiguous_match_shows_nothing(nba_bet):
    games = [game("LAL", "BOS"), game("LAC", "BOS")]
    assert scores_for(nba_bet("LA @ Boston"), *games) == {}
    assert 1 in scores_for(nba_bet("LAL @ Boston"), *games)


def test_college_matching_is_strict(nba_bet):
    bet = nba_bet("#5 Duke vs Auburn Tigers", league="NCAAB")
    assert scores_for(bet, game("CLEM", "DUKE")) == {}
    assert 1 in scores_for(bet, game("AUB", "DUKE"))


def test_doubleheader_prefers_the_game_in_progress(nba_bet):
    first = game(**FINAL, start="2026-12-26T17:00Z")
    second = game(start="2026-12-26T21:00Z")
    assert scores_for(nba_bet(), first, second)[1]["state"] == "live"


def test_only_pending_bets_in_supported_leagues_are_looked_up(nba_bet):
    calls = []
    scores = LiveScores(fetch=lambda *key: calls.append(key) or {"events": [game()]})
    bets = [
        nba_bet(id=1),
        nba_bet(id=2, result="won"),
        nba_bet(id=3, league="EPL"),
        nba_bet("Season MVP", id=4),
    ]
    assert list(scores.for_bets(bets)) == [1]
    assert calls == [("NBA", DAY)]


# --- Pill text ---


@pytest.mark.parametrize(
    ("event", "state", "text"),
    [
        (game(), "live", "LIVE · BOS 84–79 (Q3 4:12)"),
        (game(score=("90", "84")), "live", "LIVE · NY 90–84 (Q3 4:12)"),
        (game(score=("84", "84")), "live", "LIVE · NY–BOS 84–84 (Q3 4:12)"),
        (
            game(name="STATUS_HALFTIME", detail="Halftime", period=2),
            "live",
            "LIVE · BOS 84–79 (Halftime)",
        ),
        (game(period=5, detail="4:12 - OT"), "live", "LIVE · BOS 84–79 (4:12 - OT)"),
        (game(score=("104", "112"), **FINAL), "final", "FINAL · BOS 112–104"),
        (
            game(score=("104", "112"), **FINAL | {"detail": "Final/OT"}),
            "final",
            "FINAL/OT · BOS 112–104",
        ),
        (
            game(state="post", name="STATUS_POSTPONED", detail="Postponed"),
            "other",
            "Postponed",
        ),
        (game(**SCHEDULED, timeValid=False), "scheduled", "Start time TBD"),
    ],
)
def test_pill_text(nba_bet, event, state, text):
    score = scores_for(nba_bet(), event)[1]
    assert (score["state"], score["text"]) == (state, text)


def test_scheduled_game_shows_local_start_time(nba_bet, monkeypatch):
    import time

    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        tonight = game(**SCHEDULED, start="2026-12-27T00:30Z")
        assert scores_for(nba_bet(), tonight)[1]["text"] == "Starts 7:30 PM"
        late = game(**SCHEDULED, start="2026-12-27T05:05Z")
        assert scores_for(nba_bet(), late)[1]["text"] == "Starts Dec 27, 12:05 AM"
    finally:
        monkeypatch.undo()
        time.tzset()


# --- Fetching, caching, and failures ---


def test_fetch_uses_league_date_and_short_timeout(monkeypatch):
    calls = []

    def fake_urlopen(url, timeout):
        calls.append((url, timeout))
        return io.BytesIO(json.dumps({"events": [game()]}).encode())

    monkeypatch.setattr(live_scores, "urlopen", fake_urlopen)
    [found] = LiveScores().games("NCAAF", DAY)
    assert found.home.nickname == "Celtics"
    [(url, timeout)] = calls
    parts = urlsplit(url)
    assert parts.netloc == "site.api.espn.com"
    assert parts.path.endswith("/football/college-football/scoreboard")
    query = {"dates": ["20261226"], "groups": ["80"], "limit": ["500"]}
    assert parse_qs(parts.query) == query
    assert timeout <= 4


def test_cache_is_per_league_and_date_and_expires():
    calls, now = [], [1000.0]
    scores = LiveScores(
        fetch=lambda *key: calls.append(key) or {"events": [game()]},
        clock=lambda: now[0],
    )
    scores.games("NBA", DAY)
    now[0] += 59
    assert len(scores.games("NBA", DAY)) == 1
    assert len(calls) == 1
    scores.games("NBA", date(2026, 12, 25))
    scores.games("NFL", DAY)
    assert len(calls) == 3
    now[0] += 2
    scores.games("NBA", DAY)
    assert len(calls) == 4


@pytest.mark.parametrize(
    "error", [TimeoutError("timed out"), URLError("offline"), ValueError("not JSON")]
)
def test_failures_show_nothing_and_are_retried(nba_bet, error):
    responses = [error, {"events": [game()]}]

    def fetch(*_):
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    scores = LiveScores(fetch=fetch)
    assert scores.for_bets([nba_bet()]) == {}
    assert 1 in scores.for_bets([nba_bet()])  # The failure was not cached


@pytest.mark.parametrize("data", [{}, [], None, {"events": None}])
def test_unexpected_scoreboard(nba_bet, data):
    assert LiveScores(fetch=lambda *_: data).for_bets([nba_bet()]) == {}


def test_unreadable_game_is_skipped(nba_bet):
    broken = copy.deepcopy(game())
    del broken["competitions"][0]["status"]
    assert 1 in scores_for(nba_bet(), broken, {}, None, game())


# --- The endpoint ---


def test_live_scores_endpoint(repository, nba_bet):
    repository.add(nba_bet())
    repository.add(nba_bet(result="won"))
    repository.add(nba_bet(archived=True))
    scores = LiveScores(fetch=lambda *_: {"events": [game()]})
    client = create_app(repository, scores).test_client()

    response = client.get("/api/live-scores")
    assert response.status_code == 200
    assert response.json == {
        "scores": {
            "1": {
                "state": "live",
                "text": "LIVE · BOS 84–79 (Q3 4:12)",
                "title": "New York Knicks 79 at Boston Celtics 84",
            }
        }
    }
    assert client.get("/api/live-scores?show=all").json["scores"].keys() == {"1", "3"}
    assert client.get("/api/live-scores?result=won").json == {"scores": {}}
    evil = {"Host": "evil.example"}
    assert client.get("/api/live-scores", headers=evil).status_code == 400


def test_live_scores_endpoint_offline(repository, nba_bet, monkeypatch):
    def offline(*args, **kwargs):
        raise URLError("offline")

    monkeypatch.setattr(live_scores, "urlopen", offline)
    repository.add(nba_bet())
    response = create_app(repository).test_client().get("/api/live-scores")
    assert (response.status_code, response.json) == (200, {"scores": {}})


def test_dashboard_never_fetches_scores_itself(repository, nba_bet):
    """The page only leaves placeholders, on pending bets, for the script to fill."""
    repository.add(nba_bet())
    repository.add(nba_bet(result="won"))
    html = create_app(repository).test_client().get("/").text  # no_network is active
    assert 'data-bet-id="1" hidden' in html
    assert 'data-bet-id="2"' not in html
    assert 'data-url="/api/live-scores"' in html
