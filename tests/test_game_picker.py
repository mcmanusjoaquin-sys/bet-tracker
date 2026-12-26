"""The add form's sport, league, game, and sportsbook suggestions."""

import re
from urllib.error import URLError

import pytest
from test_live_scores import FINAL, SCHEDULED, game, no_network  # noqa: F401

from bet_tracker import live_scores
from bet_tracker.live_scores import LiveScores
from bet_tracker.web import DEFAULT_BOOKS, OTHER, create_app

FORM = {
    "sport": "Basketball",
    "league": "NBA",
    "event": "Knicks @ Celtics",
    "pick": "Celtics -4.5",
    "book": "FanDuel",
    "line": "-4.5",
    "american_odds": "-110",
    "stake": "25",
    "timestamp": "2026-12-26",
}


@pytest.fixture
def client_for(repository):
    """Return a client whose scoreboards hold the given games."""

    def make(*events):
        scores = LiveScores(fetch=lambda *_: {"events": list(events)})
        return create_app(repository, scores).test_client()

    return make


@pytest.fixture
def client(client_for):
    return client_for()


# --- /api/games ---


def test_games_endpoint(client_for):
    response = client_for(game()).get("/api/games?league=NBA&date=2026-12-26")
    assert response.status_code == 200
    assert response.json == {
        "games": [
            {
                "matchup": "Knicks @ Celtics",
                "away": "New York Knicks",
                "home": "Boston Celtics",
                "start": "2026-12-26T17:00:00+00:00",
                "state": "live",
                "status": "LIVE · BOS 84–79 (Q3 4:12)",
            }
        ]
    }


def test_games_are_ordered_live_upcoming_finished(client_for):
    client = client_for(
        game("NY", "BOS", **FINAL),
        game("PHI", "LAL", **SCHEDULED, start="2026-12-27T03:00Z"),
        game("GS", "WSH", **SCHEDULED, start="2026-12-27T00:00Z"),
        game("CLEM", "LAC"),
    )
    games = client.get("/api/games?league=nba&date=2026-12-26").json["games"]
    assert [g["matchup"] for g in games] == [
        "Tigers @ Clippers",
        "Warriors @ Wizards",
        "76ers @ Lakers",
        "Knicks @ Celtics",
    ]


@pytest.mark.parametrize(
    ("league", "event", "expected"),
    [
        ("NBA", game("PHI", "LAL"), "76ers @ Lakers"),
        ("NBA", game("PHI", "LAL", neutralSite=True), "76ers vs Lakers"),
        ("NCAAB", game("CLEM", "AUB"), "Clemson @ Auburn"),  # Both are the Tigers
    ],
)
def test_chosen_game_gets_live_scores(client_for, repository, league, event, expected):
    client = client_for(event, game("CLEM", "DUKE"))
    games = client.get(f"/api/games?league={league}&date=2026-12-26").json["games"]
    assert expected in [g["matchup"] for g in games]
    client.post("/bets", data=FORM | {"league": league, "event": expected})
    assert client.get("/api/live-scores").json["scores"].keys() == {"1"}


def test_both_games_of_a_doubleheader_are_listed(client_for):
    client = client_for(game(**FINAL), game(start="2026-12-26T21:00Z"))
    games = client.get("/api/games?league=NBA&date=2026-12-26").json["games"]
    assert [g["matchup"] for g in games] == ["Knicks @ Celtics"] * 2


@pytest.mark.parametrize(
    "query",
    [
        "",
        "league=NBA",
        "date=2026-12-26",
        "league=EPL&date=2026-12-26",
        "league=NBA&date=tomorrow",
        "league=NBA&date=2026-02-30",
    ],
)
def test_games_endpoint_rejects_bad_requests(client, query):
    response = client.get(f"/api/games?{query}")
    assert response.status_code == 400
    assert response.json["games"] == []
    assert response.json["error"]


@pytest.mark.parametrize("error", [TimeoutError("timed out"), URLError("offline")])
def test_games_endpoint_offline(repository, monkeypatch, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(live_scores, "urlopen", fail)
    client = create_app(repository).test_client()
    response = client.get("/api/games?league=NBA&date=2026-12-26")
    assert (response.status_code, response.json) == (200, {"games": []})


def test_games_and_live_scores_share_the_cache(repository):
    calls = []
    scores = LiveScores(fetch=lambda *key: calls.append(key) or {"events": [game()]})
    client = create_app(repository, scores).test_client()
    client.post("/bets", data=FORM)
    client.get("/api/games?league=NBA&date=2026-12-26")
    client.get("/api/games?league=NBA&date=2026-12-26")
    client.get("/api/live-scores")
    assert len(calls) == 1


def test_games_endpoint_rejects_untrusted_host(client):
    url = "/api/games?league=NBA&date=2026-12-26"
    assert client.get(url, headers={"Host": "evil.example"}).status_code == 400


# --- Sport and league menus ---


def menu(html: str, name: str) -> str:
    return re.search(rf'<select id="{name}".*?</select>', html, re.DOTALL)[0]


def selected(html: str) -> list[str]:
    return re.findall(r'<option value="([^"]*)"[^>]* selected>', html)


def test_menus_list_supported_and_previously_used(client, repository, make_bet):
    repository.add(make_bet(sport="basketball", league="EuroLeague"))
    repository.add(make_bet(sport="Tennis", league="ATP"))
    html = client.get("/").text
    sports = re.findall(r'<option value="([^"]+)"', menu(html, "sport"))
    assert sports == ["Basketball", "Football", "Baseball", "Hockey", "Tennis", OTHER]
    leagues = {
        sport: re.findall(r'<option value="([^"]+)"', group)
        for sport, group in re.findall(
            r'<optgroup label="(\w+)">(.*?)</optgroup>', menu(html, "league"), re.DOTALL
        )
    }
    assert leagues == {
        "Basketball": ["NBA", "NCAAB", "EuroLeague"],
        "Football": ["NFL", "NCAAF"],
        "Baseball": ["MLB"],
        "Hockey": ["NHL"],
        "Tennis": ["ATP"],
    }
    assert 'data-games="NBA"' in html
    assert 'data-games="ATP"' not in html


def test_other_sport_and_league(client, repository):
    form = FORM | {
        "sport": OTHER,
        "sport_other": " Cricket ",
        "league": OTHER,
        "league_other": "IPL",
    }
    assert client.post("/bets", data=form).status_code == 303
    bet = repository.get(1)
    assert (bet.sport, bet.league) == ("Cricket", "IPL")


def test_other_left_blank(client, repository):
    response = client.post("/bets", data=FORM | {"league": OTHER, "league_other": " "})
    assert response.status_code == 400
    assert "League cannot be blank." in response.text
    assert repository.list_all() == []


def test_choices_are_kept_after_an_error(client):
    html = client.post("/bets", data=FORM | {"stake": "0"}).text
    assert selected(menu(html, "sport")) == ["Basketball"]
    assert selected(menu(html, "league")) == ["NBA"]

    other = {"sport": OTHER, "sport_other": "Cricket", "league": "IPL", "stake": "0"}
    html = client.post("/bets", data=FORM | other).text
    assert selected(menu(html, "sport")) == [OTHER]
    assert selected(menu(html, "league")) == [OTHER]
    assert re.search(r'name="sport_other"[^>]*value="Cricket"', html, re.DOTALL)
    assert re.search(r'name="league_other"[^>]*value="IPL"', html, re.DOTALL)


# --- Sportsbooks ---


def test_distinct_books(repository, make_bet):
    assert repository.distinct_books() == []
    for book in ("FanDuel", "betmgm", "Caesars", "BetMGM"):
        repository.add(make_bet(book=book))
    repository.add(make_bet(book="Archived Book", archived=True))
    # Most used first, ignoring case and keeping the latest spelling
    assert repository.distinct_books() == [
        "BetMGM", "Archived Book", "Caesars", "FanDuel"
    ]


def book_options(html: str) -> list[str]:
    options = re.search(r'<datalist id="books">(.*?)</datalist>', html)[1]
    return re.findall(r'value="([^"]*)"', options)


def test_book_suggestions(client, repository, make_bet):
    html = client.get("/").text
    assert book_options(html) == DEFAULT_BOOKS
    assert re.search(r'name="book"[^>]*list="books"', html, re.DOTALL)

    repository.add(make_bet(book="Circa"))
    assert book_options(client.get("/").text) == ["Circa"]
    html = client.get("/bets/1/edit").text
    assert book_options(html) == ["Circa"]
    assert re.search(r'name="book"[^>]*list="books"', html, re.DOTALL)

    client.post("/bets", data=FORM | {"book": "A New Book"})
    assert repository.get(2).book == "A New Book"
