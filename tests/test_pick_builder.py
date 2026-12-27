"""The add form's pick builder: its markup, and what it submits.

The buttons only fill in the pick and line, so these check that the server accepts and
grades every form of them.
"""

import re

import pytest
from test_closing_odds import espn_game, lookup
from test_live_scores import TEAMS, no_network  # noqa: F401

from bet_tracker.grader import auto_settle, find_closing, suggest_grade
from bet_tracker.live_scores import parse_game
from bet_tracker.web import create_app

FORM = {
    "sport": "Basketball",
    "league": "NBA",
    "timestamp": "2026-12-26",
    "event": "Knicks @ Celtics",
    "american_odds": "-110",
    "book": "DraftKings",
    "stake": "25",
    "result": "pending",
}


@pytest.fixture
def client(repository):
    return create_app(repository, lookup()).test_client()


def add_form(client) -> str:
    return client.get("/").text.split('class="add-bet"')[1].split("</details>")[0]


# --- Markup ---


def test_bet_type_comes_between_the_game_and_the_pick(client):
    page = add_form(client)
    order = [
        'id="league"',
        'id="event"',
        'id="games"',
        'id="bet_type"',
        'id="pick-builder"',
        'id="pick"',
        'id="line"',
        'id="american_odds"',
        'id="stake"',
    ]
    positions = [page.index(marker) for marker in order]
    assert positions == sorted(positions)


def test_builder_is_hidden_until_the_script_shows_it(client):
    """Without a script, the pick and line are the only fields in view."""
    page = add_form(client)
    assert re.search(r'<div id="pick-builder"[^>]* hidden>', page)
    assert re.search(r'<button [^>]*id="builder-show" hidden>', page)
    for name in ("pick", "line"):
        [tag] = re.findall(rf'<input id="{name}"[^>]*>', page)
        assert f'name="{name}"' in tag
        assert "hidden" not in tag


def test_builder_controls_are_never_submitted(client):
    builder = add_form(client).split('id="pick-builder"')[1]
    builder = builder.split('<label for="pick"')[0]
    buttons = re.findall(r"<button[^>]*>", builder)
    assert len(buttons) == 7  # Type manually, over/under, two teams, and two signs
    assert all('type="button"' in button for button in buttons)
    assert "name=" not in builder
    for label in ("Over or under", "Team", "Minus or plus"):
        assert f'role="group" aria-label="{label}"' in builder


def test_edit_form_has_no_builder(client, repository, make_bet):
    repository.add(make_bet())
    page = client.get("/bets/1/edit").text
    assert "pick-builder" not in page
    assert "builder-show" not in page


# --- What the builder submits, for Knicks 100, Celtics 110 ---


@pytest.mark.parametrize(
    ("bet_type", "pick", "line", "result", "closing"),
    [
        ("total", "Over 209.5", "209.5", "won", -112),
        ("total", "Under 209.5", "209.5", "lost", -108),
        ("total", "Over 210", "210", "push", "Closed 209.5 (-112)"),
        ("moneyline", "Celtics ML", "ML", "won", -325),
        ("moneyline", "Knicks ML", "ML", "lost", 260),
        ("spread", "Celtics -7.5", "-7.5", "won", -110),
        ("spread", "Knicks +7.5", "+7.5", "lost", -111),
        ("spread", "Knicks +10", "+10", "push", "Closed +7.5 (-111)"),
        ("spread", "Celtics +0.5", "+0.5", "won", "Closed -7.5 (-110)"),
        ("spread", "Knicks PK", "PK", "lost", "Closed +7.5 (-111)"),
    ],
)
def test_builder_picks_are_saved_and_graded(
    client, repository, bet_type, pick, line, result, closing
):
    data = FORM | {"bet_type": bet_type, "pick": pick, "line": line}
    assert client.post("/bets", data=data).status_code == 303
    [bet] = repository.list_all()
    assert (bet.bet_type, bet.pick, bet.line) == (bet_type, pick, line)

    scores = lookup()
    found = find_closing([bet], scores.find([bet]), scores)[bet.id]
    assert (found.odds or found.note) == closing
    [(_, grade)] = auto_settle(repository, scores, [bet]).settled
    assert grade.result == result


@pytest.mark.parametrize(
    ("bet_type", "pick", "line"),
    [("total", "Over", ""), ("spread", "Celtics", ""), ("moneyline", "", "")],
)
def test_unfinished_picks_are_refused(client, repository, bet_type, pick, line):
    data = FORM | {"bet_type": bet_type, "pick": pick, "line": line}
    assert client.post("/bets", data=data).status_code == 400
    assert repository.list_all() == []


# --- Team names that look like something else ---


@pytest.mark.parametrize(
    ("location", "pick", "line", "result"),
    [
        ("Seattle U", "Seattle U ML", "ML", "won"),
        ("Seattle U", "Seattle U -9.5", "-9.5", "won"),
        ("Seattle U", "Seattle U PK", "PK", "won"),
        ("Miami (OH)", "Miami (OH) -10.5", "-10.5", "lost"),
        ("Texas A&M", "Texas A&M ML", "ML", "won"),
        ("St. John's", "St. John's +3", "+3", "won"),
    ],
)
def test_college_names(make_bet, monkeypatch, location, pick, line, result):
    monkeypatch.setitem(TEAMS, "BOS", (location, "Mascots"))
    bet = make_bet(
        sport="Basketball",
        league="NCAAB",
        event=f"New York @ {location}",
        pick=pick,
        line=line,
    )
    assert suggest_grade(bet, parse_game(espn_game(), "NCAAB")).result == result


@pytest.mark.parametrize("pick", ["u209.5", "U 209.5", "o209.5", "O 209.5"])
def test_single_letters_still_mean_over_and_under(make_bet, pick):
    bet = make_bet(league="NBA", event="Knicks @ Celtics", pick=pick, line="209.5")
    grade = suggest_grade(bet, parse_game(espn_game(), "NBA"))
    assert grade.result == ("won" if pick[0] in "oO" else "lost")


@pytest.mark.parametrize("pick", ["U", "Celtics U", "Celtics u 209.5"])
def test_stray_letters_are_not_graded(make_bet, pick):
    bet = make_bet(league="NBA", event="Knicks @ Celtics", pick=pick, line="209.5")
    assert suggest_grade(bet, parse_game(espn_game(), "NBA")) is None
