"""Bet types, moneyline lines, and ESPN's pre-game odds."""

import csv
import io
import re
import sqlite3
from contextlib import closing
from urllib.error import URLError

import pytest
from click.testing import CliRunner
from test_live_scores import DAY, FINAL, SCHEDULED, game, no_network  # noqa: F401
from test_repository import PHASE_ONE_SCHEMA

from bet_tracker import cli as cli_module
from bet_tracker import live_scores
from bet_tracker.live_scores import LiveScores
from bet_tracker.models import BetType
from bet_tracker.repository import BetRepository
from bet_tracker.web import create_app

FORM = {
    "sport": "Football",
    "league": "NFL",
    "event": "Commanders @ Vikings",
    "pick": "Vikings ML",
    "book": "FanDuel",
    "line": "",
    "american_odds": "-325",
    "stake": "25",
}


def espn_odds(home_line="-7", away_ml="+260", home_ml="-325", **changes) -> dict:
    """Build an odds entry in ESPN's format, for a game with BOS at home to NY."""
    return {
        "provider": {"name": "DraftKings"},
        "details": f"BOS {home_line}",
        "overUnder": 41.5,
        "spread": float(home_line),
        "pointSpread": {"home": {"close": {"line": home_line, "odds": "-110"}}},
        "moneyline": {
            "home": {"close": {"odds": home_ml}},
            "away": {"close": {"odds": away_ml}},
        },
    } | changes


def upcoming(*odds) -> dict:
    return game(**SCHEDULED, odds=list(odds))


def suggestion(event) -> dict:
    [found] = LiveScores(fetch=lambda *_: {"events": [event]}).suggestions("NBA", DAY)
    return found


@pytest.fixture
def client(repository):
    return create_app(repository, LiveScores(fetch=lambda *_: {"events": []})).test_client()


@pytest.fixture
def run(repository, monkeypatch):
    monkeypatch.setattr(cli_module, "BetRepository", lambda: repository)
    return lambda *args, input=None: CliRunner().invoke(
        cli_module.cli, args, input=input
    )


# --- Pre-game odds ---


def test_games_endpoint_includes_odds(repository):
    scores = LiveScores(fetch=lambda *_: {"events": [upcoming(espn_odds())]})
    client = create_app(repository, scores).test_client()
    [found] = client.get("/api/games?league=NBA&date=2026-12-26").json["games"]
    assert found["odds"] == {
        "provider": "DraftKings",
        "spread": "BOS -7",
        "total": "41.5",
        "away_moneyline": "+260",
        "home_moneyline": "-325",
        "text": "Spread BOS -7 · Total 41.5 · ML NY +260 / BOS -325",
    }


@pytest.mark.parametrize(
    ("odds", "text"),
    [
        (
            espn_odds("+3.5", "-171", "+144"),
            "Spread NY -3.5 · Total 41.5 · ML NY -171 / BOS +144",
        ),
        (  # Hockey: ESPN's "details" holds the moneyline, not the spread
            espn_odds("+1.5", "-155", "+130", details="NY -155", overUnder=5.5),
            "Spread NY -1.5 · Total 5.5 · ML NY -155 / BOS +130",
        ),
        (espn_odds("0"), "Spread PK · Total 41.5 · ML NY +260 / BOS -325"),
        (espn_odds(away_ml="OFF", home_ml="OFF"), "Spread BOS -7 · Total 41.5"),
        (
            espn_odds(away_ml="EVEN", home_ml="-120", overUnder=None),
            "Spread BOS -7 · ML NY +100 / BOS -120",
        ),
        (  # Without the detailed fields
            {
                "spread": -7.0,
                "overUnder": 41,
                "awayTeamOdds": {"moneyLine": 260},
                "homeTeamOdds": {"moneyLine": -325},
            },
            "Spread BOS -7 · Total 41 · ML NY +260 / BOS -325",
        ),
    ],
)
def test_odds_text(odds, text):
    assert suggestion(upcoming(odds))["odds"]["text"] == text


def test_first_sportsbook_with_odds_is_used():
    other = espn_odds(provider={"name": "Other Book"})
    found = suggestion(upcoming(None, {"provider": {"name": "Empty"}}, other))
    assert found["odds"]["provider"] == "Other Book"


@pytest.mark.parametrize(
    "event",
    [
        game(odds=[espn_odds()]),  # Live
        game(**FINAL, odds=[espn_odds()]),
        game(**SCHEDULED),
        game(**SCHEDULED, odds=None),
        game(**SCHEDULED, odds=[]),
        game(**SCHEDULED, odds="unexpected"),
        game(**SCHEDULED, odds=[None, "unexpected", {"moneyline": [], "spread": {}}]),
    ],
)
def test_game_is_listed_without_odds(event):
    found = suggestion(event)
    assert found["matchup"] == "Knicks @ Celtics"
    assert "odds" not in found


def test_offline_has_no_games_or_odds(repository, monkeypatch):
    def offline(*args, **kwargs):
        raise URLError("offline")

    monkeypatch.setattr(live_scores, "urlopen", offline)
    response = create_app(repository).test_client().get(
        "/api/games?league=NFL&date=2026-12-27"
    )
    assert (response.status_code, response.json) == (200, {"games": []})


# --- Model and storage ---


@pytest.mark.parametrize("value", [None, "", "  "])
def test_bet_type_is_optional(make_bet, value):
    assert make_bet(bet_type=value).bet_type is None


def test_invalid_bet_type(make_bet):
    with pytest.raises(ValueError, match="must be spread, moneyline"):
        make_bet(bet_type="teaser")


def test_moneyline_line_defaults_to_ml(make_bet):
    assert make_bet(bet_type="moneyline", line="").line == "ML"
    assert make_bet(bet_type="moneyline", line="-150").line == "-150"
    for bet_type in ("spread", None):
        with pytest.raises(ValueError, match="cannot be blank"):
            make_bet(bet_type=bet_type, line="")


@pytest.mark.parametrize("bet_type", [*BetType, None])
def test_bet_type_round_trip(repository, make_bet, bet_type):
    repository.add(make_bet())
    changed = make_bet(id=1, bet_type=bet_type)
    repository.add(changed)
    assert repository.get(2).bet_type is bet_type
    changed.id = 1
    assert repository.update_bet(changed)
    assert repository.get(1) == changed


def test_migrates_bet_type_column(db_path):
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(PHASE_ONE_SCHEMA)
        conn.execute("ALTER TABLE bets ADD COLUMN closing_odds INTEGER")
        conn.execute("ALTER TABLE bets ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
        conn.execute(
            "INSERT INTO bets VALUES (7, 'Baseball', 'MLB', 'Yankees @ Red Sox',"
            " 'Yankees ML', 'DraftKings', '-150', -150, '25.50',"
            " '2026-07-04T19:05:00-04:00', 'won', -160, 1)"
        )
    BetRepository(db_path)
    repository = BetRepository(db_path)  # Migrating twice is harmless
    [bet] = repository.list_all()
    assert (bet.id, bet.line, bet.closing_odds) == (7, "-150", -160)
    assert bet.archived is True
    assert bet.bet_type is None
    bet.bet_type = BetType.MONEYLINE
    repository.update_bet(bet)
    assert repository.get(7).bet_type is BetType.MONEYLINE


# --- Web forms ---


def selected_type(html: str) -> list[str]:
    menu = re.search(r'<select id="bet_type".*?</select>', html, re.DOTALL)[0]
    return re.findall(r'value="([^"]*)" selected', menu)


def test_add_moneyline_without_line(client, repository):
    data = FORM | {"bet_type": "moneyline"}
    assert client.post("/bets", data=data).status_code == 303
    bet = repository.get(1)
    assert (bet.bet_type, bet.line, bet.american_odds) == ("moneyline", "ML", -325)
    assert "· Moneyline" in client.get("/").text


@pytest.mark.parametrize("bet_type", ["spread", "", None])
def test_other_types_still_need_a_line(client, repository, bet_type):
    data = FORM if bet_type is None else FORM | {"bet_type": bet_type}
    response = client.post("/bets", data=data)
    assert response.status_code == 400
    assert "Line cannot be blank." in response.text
    assert repository.list_all() == []


def test_invalid_bet_type_is_reported(client):
    response = client.post("/bets", data=FORM | {"line": "-7", "bet_type": "teaser"})
    assert response.status_code == 400
    assert "Bet type must be spread" in response.text


def test_bet_type_is_kept_after_an_error(client):
    data = FORM | {"bet_type": "moneyline", "stake": "0"}
    assert selected_type(client.post("/bets", data=data).text) == ["moneyline"]


def test_edit_bet_type(client, repository, make_bet):
    repository.add(make_bet(bet_type="total"))
    assert selected_type(client.get("/bets/1/edit").text) == ["total"]
    edit = FORM | {"timestamp": "2026-07-04", "result": "pending", "line": "-7"}
    client.post("/bets/1/edit", data=edit)  # Not sent, so kept
    assert repository.get(1).bet_type is BetType.TOTAL
    client.post("/bets/1/edit", data=edit | {"bet_type": "moneyline", "line": ""})
    assert repository.get(1).line == "ML"
    client.post("/bets/1/edit", data=edit | {"bet_type": ""})
    assert repository.get(1).bet_type is None


# --- CLI and CSV ---


def test_cli_add_moneyline(run, repository):
    # Enter accepts ML for the line
    answers = "Football\nNFL\nWSH @ MIN\nVikings ML\nFanDuel\n\n-325\n25\n\n\n"
    result = run("add", "--bet-type", "moneyline", input=answers)
    assert result.exit_code == 0
    assert "[ML]" in result.output
    bet = repository.get(1)
    assert (bet.bet_type, bet.line) == (BetType.MONEYLINE, "ML")


def test_cli_edit_bet_type(run, repository, make_bet):
    repository.add(make_bet(bet_type="spread"))
    keep = "\n" * 11
    assert "[Spread]" in run("edit", "1", input=keep).output
    assert repository.get(1).bet_type is BetType.SPREAD
    run("edit", "1", "--bet-type", "player_prop", input=keep)
    assert repository.get(1).bet_type is BetType.PLAYER_PROP
    run("edit", "1", "--bet-type", "none", input=keep)
    assert repository.get(1) == make_bet(id=1)
    assert run("add", "--bet-type", "teaser").exit_code == 2


def test_exports_include_bet_type(run, client, repository, make_bet, tmp_path):
    repository.add(make_bet(bet_type="player_prop"))
    repository.add(make_bet())
    path = tmp_path / "out.csv"
    run("export", str(path))
    for text in (path.read_text(encoding="utf-8"), client.get("/bets.csv").text):
        rows = list(csv.DictReader(io.StringIO(text)))
        assert list(rows[0])[-2:] == ["archived", "bet_type"]
        assert [row["bet_type"] for row in rows] == ["player_prop", ""]
