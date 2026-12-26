"""Date-only forms and the dashboard's layout."""

import re
from datetime import date, timedelta

import pytest

from bet_tracker.web import create_app

FORM = {
    "sport": "Basketball",
    "league": "NBA",
    "event": "Lakers @ Celtics",
    "pick": "Celtics -4.5",
    "book": "FanDuel",
    "line": "-4.5",
    "american_odds": "-110",
    "stake": "25.50",
    "result": "pending",
}


@pytest.fixture
def client(repository):
    return create_app(repository).test_client()


def date_input(html: str) -> str:
    [tag] = re.findall(r'<input type="date"[^>]*>', html)
    return tag


def test_add_form_defaults_to_today(client):
    tag = date_input(client.get("/").text)
    assert 'name="timestamp"' in tag
    assert f'value="{date.today()}"' in tag


def test_add_bet_with_date_only(client, repository):
    client.post("/bets", data=FORM | {"timestamp": "2026-07-04"})
    [bet] = repository.list_all()
    assert bet.timestamp.isoformat().startswith("2026-07-04T00:00:00")
    assert bet.timestamp.tzinfo is not None


def test_add_bet_dated_today_keeps_the_current_time(client, repository):
    client.post("/bets", data=FORM | {"timestamp": ""})
    client.post("/bets", data=FORM | {"timestamp": date.today().isoformat()})
    blank, today = repository.list_all()
    assert today.timestamp - blank.timestamp < timedelta(minutes=1)


def test_add_bet_accepts_full_timestamp(client, repository):
    client.post("/bets", data=FORM | {"timestamp": "2026-07-04T19:05:00-04:00"})
    assert repository.get(1).timestamp.isoformat() == "2026-07-04T19:05:00-04:00"


def test_edit_form_shows_only_the_date(client, repository, make_bet):
    repository.add(make_bet())
    tag = date_input(client.get("/bets/1/edit").text)
    assert 'name="date" value="2026-07-04"' in tag


@pytest.mark.parametrize(
    "dates",
    [
        {"date": "2026-07-04", "timestamp": "2026-07-04T19:05:00"},  # As the form sends
        {"timestamp": "2026-07-04"},
    ],
)
def test_edit_with_same_date_keeps_exact_time(client, repository, make_bet, dates):
    repository.add(make_bet())
    assert client.post("/bets/1/edit", data=FORM | dates).status_code == 303
    assert repository.get(1).timestamp.isoformat() == "2026-07-04T19:05:00-04:00"


def test_edit_with_new_date_keeps_time_of_day(client, repository, make_bet):
    repository.add(make_bet())
    dates = {"date": "2026-07-09", "timestamp": "2026-07-04T19:05:00"}
    client.post("/bets/1/edit", data=FORM | dates)
    timestamp = repository.get(1).timestamp.isoformat()
    assert timestamp.startswith("2026-07-09T19:05:00")


@pytest.mark.parametrize("value", ["", "soon"])
def test_edit_with_invalid_date(client, repository, make_bet, value):
    repository.add(make_bet())
    dates = {"date": value, "timestamp": "2026-07-04T19:05:00"}
    response = client.post("/bets/1/edit", data=FORM | dates)
    assert response.status_code == 400
    assert 'id="date-error"' in response.text
    assert repository.get(1) == make_bet(id=1)


def test_dashboard_shows_date_without_time(client, repository, make_bet):
    repository.add(make_bet())
    html = client.get("/").text
    assert "2026-07-04" in html
    assert "19:05" not in html


def test_add_form_is_collapsed_unless_it_has_errors(client):
    def is_open(html: str) -> bool:
        [tag] = re.findall(r'<details class="add-bet"[^>]*>', html)
        return "open" in tag

    assert not is_open(client.get("/").text)
    assert is_open(client.post("/bets", data=FORM | {"stake": "0"}).text)
