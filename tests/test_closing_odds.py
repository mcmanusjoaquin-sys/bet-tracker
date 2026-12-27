"""Closing odds from ESPN's core API, and the Refresh scores button."""

import io
import json
from urllib.error import URLError

import pytest
from click.testing import CliRunner
from test_live_scores import (  # noqa: F401
    DAY,
    FINAL,
    SCHEDULED,
    game,
    nba_bet,
    no_network,
)

from bet_tracker import cli as cli_module
from bet_tracker import live_scores
from bet_tracker.grader import auto_settle, fill_closing_odds, find_closing
from bet_tracker.live_scores import (
    LEAGUES,
    ClosingOdds,
    LiveScores,
    fetch_closing_odds,
    parse_closing_odds,
)
from bet_tracker.models import Result
from bet_tracker.web import create_app


def side(moneyline, spread, spread_odds) -> dict:
    return {
        "moneyLine": 9999,  # Not from the close
        "open": {"moneyLine": {"american": "+999"}},
        "close": {
            "pointSpread": {"american": spread},
            "spread": {"american": spread_odds, "decimal": 1.9},
            "moneyLine": {"american": moneyline, "decimal": 1.4},
        },
    }


def book(name="DraftKings", **changes) -> dict:
    """Build a sportsbook's entry in ESPN's format: home -7.5, total 209.5."""
    return {
        "provider": {"name": name},
        "overUnder": 209.5,
        "overOdds": -112.0,
        "underOdds": -108.0,
        "spread": -7.5,
        "homeTeamOdds": side("-325", "-7.5", "-110"),
        "awayTeamOdds": side("+260", "+7.5", "-111"),
        "close": {
            "over": {"american": "-112"},
            "under": {"american": "-108"},
            "total": {"american": "209.5"},
        },
    } | changes


IN_PLAY = book(
    "DraftKings - Live Odds",
    overUnder=239.5,
    close={"total": {"american": "239.5"}, "over": {"american": "-106"}},
)
EXPECTED = ClosingOdds(
    provider="DraftKings",
    home_moneyline=-325,
    away_moneyline=260,
    home_spread=-7.5,
    away_spread=7.5,
    home_spread_odds=-110,
    away_spread_odds=-111,
    total=209.5,
    over_odds=-112,
    under_odds=-108,
)


def espn_game(event_id="401", **changes) -> dict:
    """Build a finished game with IDs: Knicks 100, Celtics 110."""
    event = game(**FINAL | {"score": ("100", "110"), "id": event_id} | changes)
    return event | {"id": event_id}


def lookup(*events, odds=None, clock=None) -> LiveScores:
    """Return scores for 26 December, with the odds or an error for every game."""

    def fetch(league, day):
        scores.board_calls.append((league, day))
        return {"events": list(events or [espn_game()]) if day == DAY else []}

    def fetch_closing(*key):
        scores.odds_calls.append(key)
        if isinstance(odds, Exception):
            raise odds
        return {"items": [book()] if odds is None else odds}

    options = {"clock": clock} if clock else {}
    scores = LiveScores(fetch, fetch_closing=fetch_closing, **options)
    scores.board_calls, scores.odds_calls = [], []
    return scores


# --- Reading ESPN's odds ---


def test_parses_closing_odds():
    assert parse_closing_odds({"items": [book()]}) == EXPECTED


def test_in_play_odds_are_never_used():
    assert parse_closing_odds({"items": [IN_PLAY, book()]}) == EXPECTED
    assert parse_closing_odds({"items": [IN_PLAY]}) is None


def test_prefers_draftkings_then_the_first_with_closing_odds():
    other, third = book("Other Book"), book("Third Book")
    undated = {"provider": {"name": "Undated"}, "overUnder": 200, "overOdds": -110}
    assert parse_closing_odds({"items": [other, book()]}) == EXPECTED
    found = parse_closing_odds({"items": [undated, other, third]})
    assert found.provider == "Other Book"
    empty = {"provider": {"name": "DraftKings"}}
    assert parse_closing_odds({"items": [empty, third]}).provider == "Third Book"


@pytest.mark.parametrize(
    "changes",
    [
        {"close": None},  # Only the top-level fields
        {
            "close": None,
            "overOdds": None,
            "underOdds": None,
            "total": {
                "over": {"close": {"line": "o209.5", "odds": "-112"}},
                "under": {"close": {"line": "u209.5", "odds": "-108"}},
            },
        },
        {
            "close": {},
            "overOdds": None,
            "underOdds": None,
            "total": {
                "over": {"close": {"american": "-112"}},
                "under": {"close": {"american": "-108"}},
            },
        },
    ],
)
def test_total_fallbacks(changes):
    assert parse_closing_odds({"items": [book(**changes)]}) == EXPECTED


def test_missing_and_unusable_fields():
    entry = book(
        homeTeamOdds=side("OFF", "PK", "EVEN"),
        awayTeamOdds={"close": {"pointSpread": {"american": "0"}}},
        overOdds=None,
        close={"total": {"american": "209.5"}, "under": {"american": "-108"}},
    )
    assert parse_closing_odds({"items": [entry]}) == ClosingOdds(
        "DraftKings",
        home_spread=0,
        away_spread=0,
        home_spread_odds=100,
        total=209.5,
        under_odds=-108,
    )


def test_spreads_that_contradict_each_other_are_dropped():
    entry = book(awayTeamOdds=side("+260", "+6.5", "-111"))
    found = parse_closing_odds({"items": [entry]})
    assert (found.home_spread, found.home_spread_odds) == (None, None)
    assert found.home_moneyline == -325


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {},
        {"items": None},
        {"items": []},
        {"items": [None, "x", {}, {"provider": None}]},
        {"items": [{"provider": {"name": "DraftKings"}, "homeTeamOdds": "x"}]},
        {"items": [{"provider": {"name": "DraftKings"}, "close": {"total": "NaN"}}]},
    ],
)
def test_no_closing_odds(data):
    assert parse_closing_odds(data) is None


@pytest.mark.parametrize(
    ("league", "path"),
    [
        ("NFL", "football/leagues/nfl"),
        ("NBA", "basketball/leagues/nba"),
        ("MLB", "baseball/leagues/mlb"),
        ("NHL", "hockey/leagues/nhl"),
        ("NCAAB", "basketball/leagues/mens-college-basketball"),
        ("NCAAF", "football/leagues/college-football"),
    ],
)
def test_request(monkeypatch, league, path):
    urls = []

    def urlopen(url, timeout):
        urls.append(url)
        return io.BytesIO(json.dumps({"items": [book()]}).encode())

    monkeypatch.setattr(live_scores, "urlopen", urlopen)
    assert parse_closing_odds(fetch_closing_odds(league, "401", "402")) == EXPECTED
    assert urls == [
        f"https://sports.core.api.espn.com/v2/sports/{path}"
        "/events/401/competitions/402/odds"
    ]
    assert league in LEAGUES


def test_game_keeps_its_ids():
    [found] = lookup(espn_game("401", id="402")).games("NBA", DAY)
    assert (found.event_id, found.competition_id) == ("401", "402")


# --- Caching ---


def closing(scores) -> ClosingOdds | None:
    [found] = scores.games("NBA", DAY)
    return scores.closing_odds([("NBA", found)])[found]


def test_finished_games_are_remembered_for_hours():
    time = [0.0]
    scores = lookup(clock=lambda: time[0])
    assert closing(scores) == EXPECTED
    time[0] = 12 * 60 * 60
    assert closing(scores) == EXPECTED
    assert scores.odds_calls == [("NBA", "401", "401")]


@pytest.mark.parametrize(
    ("event", "odds"),
    [(espn_game(state="in", name="STATUS_IN_PROGRESS"), None), (espn_game(), [])],
)
def test_live_or_missing_odds_are_checked_again(event, odds):
    time = [0.0]
    scores = lookup(event, odds=odds, clock=lambda: time[0])
    closing(scores)
    time[0] = 200
    closing(scores)
    assert len(scores.odds_calls) == 1
    time[0] = 301
    closing(scores)
    assert len(scores.odds_calls) == 2


@pytest.mark.parametrize("error", [URLError("offline"), TimeoutError(), ValueError()])
def test_failure_is_silent_and_retried(error):
    scores = lookup(odds=error)
    assert closing(scores) is None
    assert closing(scores) is None
    assert len(scores.odds_calls) == 2


@pytest.mark.parametrize(
    "event",
    [
        espn_game(**SCHEDULED),
        espn_game(name="STATUS_POSTPONED"),
        espn_game("../401"),
        espn_game(""),
    ],
)
def test_other_games_are_not_requested(event):
    scores = lookup(event)
    assert closing(scores) is None
    assert scores.odds_calls == []


# --- Matching odds to bets ---


@pytest.fixture
def match(nba_bet):  # noqa: F811
    def run(pick, line, bet_type=None, scores=None, **bet):
        bets = [nba_bet(pick=pick, line=line, bet_type=bet_type, **bet)]
        scores = scores or lookup()
        found = scores.find(bets, settled=True)
        return find_closing(bets, found, scores).get(1)

    return run


@pytest.mark.parametrize(
    ("pick", "line", "bet_type", "odds"),
    [
        ("Celtics ML", "ML", "moneyline", -325),
        ("Knicks ML", "ML", None, 260),
        ("Celtics -7.5", "-7.5", "spread", -110),
        ("Knicks +7.5", "+7.5", None, -111),
        ("Over 209.5", "209.5", "total", -112),
        ("u209.5", "209.5", None, -108),
    ],
)
def test_same_line(match, pick, line, bet_type, odds):
    found = match(pick, line, bet_type)
    assert (found.provider, found.odds, found.note) == ("DraftKings", odds, None)


@pytest.mark.parametrize(
    ("pick", "line", "note"),
    [
        ("Celtics -6.5", "-6.5", "Closed -7.5 (-110)"),
        ("Celtics +7.5", "+7.5", "Closed -7.5 (-110)"),
        ("Knicks +8", "+8", "Closed +7.5 (-111)"),
        ("Celtics PK", "PK", "Closed -7.5 (-110)"),
        ("Over 210", "210", "Closed 209.5 (-112)"),
        ("Under 208.5", "208.5", "Closed 209.5 (-108)"),
    ],
)
def test_moved_line_is_only_a_note(match, pick, line, note):
    found = match(pick, line)
    assert (found.odds, found.note) == (None, note)


@pytest.mark.parametrize(
    ("pick", "line", "bet_type"),
    [
        ("Tatum over 27.5 points", "27.5", "player_prop"),
        ("Over 209.5", "209.5", "other"),
        ("Celtics 1H -7.5", "-7.5", "spread"),
        ("Celtics team total over 209.5", "209.5", "total"),
        ("Lakers ML", "ML", "moneyline"),
        ("Celtics -7.5", "-6.5", "spread"),
    ],
)
def test_unclear_bets_are_skipped_without_a_request(match, pick, line, bet_type):
    scores = lookup()
    assert isinstance(match(pick, line, bet_type, scores), str)
    assert scores.odds_calls == []


def test_missing_odds_give_a_reason(match):
    for odds in (URLError("offline"), []):
        found = match("Celtics ML", "ML", scores=lookup(odds=odds))
        assert found == "closing odds unavailable"
    unpriced = book(homeTeamOdds=side("OFF", "-7.5", "OFF"))
    for pick, line in (("Celtics ML", "ML"), ("Celtics -7.5", "-7.5")):
        found = match(pick, line, scores=lookup(odds=[unpriced]))
        assert found == "closing odds unavailable"


def test_bets_with_closing_odds_are_not_looked_up(match):
    scores = lookup()
    assert match("Celtics ML", "ML", scores=scores, closing_odds=-300) is None
    assert scores.odds_calls == []


# --- Settling ---


@pytest.fixture
def bets(repository, nba_bet):  # noqa: F811
    """Same line, moved line, the user's own closing odds, and a player prop."""
    for pick, line, changes in [
        ("Celtics ML", "ML", {}),
        ("Celtics -6.5", "-6.5", {}),
        ("Over 209.5", "209.5", {"closing_odds": -105}),
        ("Tatum over 27.5", "27.5", {"bet_type": "player_prop"}),
    ]:
        repository.add(nba_bet(pick=pick, line=line, **changes))


def saved(repository) -> list[tuple[str, int | None]]:
    return [(bet.result.value, bet.closing_odds) for bet in repository.list_all()]


SETTLED = [("won", -325), ("won", None), ("won", -105), ("pending", None)]
UNCHANGED = [("pending", None), ("pending", None), ("pending", -105), ("pending", None)]


def test_auto_settle_saves_closing_odds(repository, bets):
    dry = auto_settle(repository, lookup(), repository.list_all(), dry_run=True)
    assert saved(repository) == UNCHANGED
    outcome = auto_settle(repository, lookup(), repository.list_all())
    assert outcome == dry
    assert outcome.closing_count() == 1
    assert outcome.closing[2].note == "Closed -7.5 (-110)"
    assert saved(repository) == SETTLED


def test_auto_settle_without_closing_odds(repository, bets):
    scores = lookup(odds=URLError("offline"))
    outcome = auto_settle(repository, scores, repository.list_all())
    assert len(outcome.settled) == 3
    assert saved(repository)[0] == ("won", None)


def test_closing_odds_entered_meanwhile_are_kept(repository, bets):
    scores = lookup()
    fetch = scores._fetch_closing

    def edited(*key):
        repository.settle(1, Result.PENDING, closing_odds=-300)
        return fetch(*key)

    scores._fetch_closing = edited
    auto_settle(repository, scores, repository.list_all())
    assert saved(repository)[0] == ("pending", -300)


def test_repository_never_overwrites_closing_odds(repository, make_bet):
    repository.add(make_bet(closing_odds=-120))
    repository.add(make_bet())
    assert not repository.fill_closing_odds(1, -200)
    assert repository.fill_closing_odds(2, -200)
    assert repository.settle_pending(1, Result.WON, -200)
    assert not repository.fill_closing_odds(9, -200)
    assert saved(repository) == [("won", -120), ("pending", -200)]


# --- Web ---


@pytest.fixture
def scores():
    return lookup()


@pytest.fixture
def client(repository, bets, scores):
    return create_app(repository, scores).test_client()


def test_live_scores_include_closing_odds(client, repository):
    found = client.get("/api/live-scores").json["scores"]
    assert found["1"]["closing"] == {
        "provider": "DraftKings",
        "odds": -325,
        "note": None,
    }
    assert found["2"]["closing"]["note"] == "Closed -7.5 (-110)"
    assert "closing" not in found["3"]
    assert "closing" not in found["4"]
    assert saved(repository) == UNCHANGED


def test_closing_odds_during_a_game(repository, bets):
    live = espn_game(state="in", name="STATUS_IN_PROGRESS")
    client = create_app(repository, lookup(live)).test_client()
    found = client.get("/api/live-scores").json["scores"]["1"]
    assert (found["state"], found["closing"]["odds"]) == ("live", -325)
    assert "grade" not in found


def test_confirm_saves_closing_odds(client, repository):
    client.post("/bets/1/confirm-grade", data={"result": "won"})
    assert "Saved closing odds -325." in client.get("/").text
    client.post("/bets/2/confirm-grade", data={"result": "won"})
    assert "Closed -7.5 (-110), so no closing odds were saved." in client.get("/").text
    client.post("/bets/3/confirm-grade", data={"result": "won"})
    assert saved(repository) == SETTLED


def test_batch_saves_closing_odds(client, repository):
    client.post("/bets/auto-settle")
    page = client.get("/").text
    assert "Auto-settled 3 bets (3 won), 1 with closing odds from ESPN." in page
    assert saved(repository) == SETTLED


def test_refresh_bypasses_the_cache(repository, bets):
    time = [100.0]
    scores = lookup(clock=lambda: time[0])
    client = create_app(repository, scores).test_client()

    def fetches(query="") -> int:
        before = len(scores.board_calls)
        client.get(f"/api/live-scores{query}")
        return len(scores.board_calls) - before

    assert fetches() == 1
    time[0] += 4
    assert fetches("?refresh=1") == 0  # Too soon
    time[0] += 2
    assert fetches() == 0
    assert fetches("?refresh=0") == 0
    assert fetches("?refresh=1&book=DraftKings") == 1
    assert fetches("?refresh=1") == 0
    assert fetches("?refresh=1&book=Nobody") == 0  # Filters still apply
    assert len(scores.odds_calls) == 1


def test_failed_refresh_keeps_the_last_scores(repository, bets):
    time = [100.0]
    scores = lookup(clock=lambda: time[0])
    client = create_app(repository, scores).test_client()
    client.get("/api/live-scores")

    def offline(*_):
        raise URLError("offline")

    scores._fetch = offline
    time[0] += 10
    assert "1" in client.get("/api/live-scores?refresh=1").json["scores"]
    time[0] += 60
    assert client.get("/api/live-scores?refresh=1").json["scores"] == {}


# --- CLI ---


@pytest.fixture
def run(repository, monkeypatch):
    monkeypatch.setattr(cli_module, "BetRepository", lambda: repository)
    monkeypatch.setattr(cli_module, "LiveScores", lookup)
    return lambda *args: CliRunner().invoke(cli_module.cli, args)


def test_cli_auto_settle_saves_closing_odds(run, repository, bets):
    result = run("auto-settle", "--dry-run")
    assert "BOS won), closing odds -325" in result.output
    assert saved(repository) == UNCHANGED
    assert "100), Closed -7.5 (-110)" in run("auto-settle").output
    assert saved(repository) == SETTLED


def test_cli_fetch_closing_odds(run, repository, bets):
    repository.settle(1, Result.LOST)  # Settled bets count too
    result = run("fetch-closing-odds", "--dry-run")
    assert result.exit_code == 0
    assert "Would update #1: Celtics ML, closing odds -325 (DraftKings)" in result.output
    assert repository.get(1).closing_odds is None

    result = run("fetch-closing-odds")
    assert "Skipped #2: Celtics -6.5 (line moved: Closed -7.5 (-110))" in result.output
    assert "Skipped #4: Tatum over 27.5 (not available for player" in result.output
    assert "Updated 1 bet, skipped 2.\n1 already had closing odds." in result.output
    assert saved(repository) == [("lost", -325), *UNCHANGED[1:]]
    assert "Updated 0 bets, skipped 2.\n2 already" in run("fetch-closing-odds").output


def test_cli_fetch_closing_odds_offline_or_upcoming(run, repository, bets, monkeypatch):
    for scores, reason in [
        (lookup(odds=URLError("offline")), "closing odds unavailable"),
        (lookup(espn_game(**SCHEDULED)), "game hasn't started"),
    ]:
        monkeypatch.setattr(cli_module, "LiveScores", lambda scores=scores: scores)
        result = run("fetch-closing-odds")
        assert result.exit_code == 0
        assert f"Skipped #1: Celtics ML ({reason})" in result.output
    assert saved(repository) == UNCHANGED


@pytest.mark.parametrize("state", ["in", "post"])
def test_backfill_skips_a_bet_that_may_be_on_the_next_game(repository, nba_bet, state):  # noqa: F811
    first = espn_game(state=state)
    if state == "in":
        first = espn_game(state="in", name="STATUS_IN_PROGRESS")
    rematch = espn_game("403", **SCHEDULED, start="2026-12-28T00:00Z")
    scores = LiveScores(
        fetch=lambda _, day: {"events": [first if day == DAY else rematch]},
        fetch_closing=lambda *_: {"items": [book()]},
    )
    late = "2026-12-26T22:00:00-05:00"
    repository.add(nba_bet(pick="Celtics ML", line="ML", timestamp=late))
    outcome = fill_closing_odds(repository, scores, repository.list_all())
    assert "met again next day" in outcome.skipped[0][1]


def test_backfill_leaves_edited_bets_alone(repository, bets):
    stale = repository.list_all()
    repository.settle(1, Result.WON, closing_odds=-300)
    outcome = fill_closing_odds(repository, lookup(), stale)
    assert outcome.updated == []
    assert repository.get(1).closing_odds == -300
