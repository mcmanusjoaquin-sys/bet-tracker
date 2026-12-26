import csv
import io
import re
from decimal import Decimal

import pytest
from click.testing import CliRunner
from flask import Flask

from bet_tracker import cli as cli_module
from bet_tracker.models import Result
from bet_tracker.web import create_app

VALID_FORM = {
    "sport": "Basketball",
    "league": "NBA",
    "event": "Lakers @ Celtics",
    "pick": "Celtics -4.5",
    "book": "FanDuel",
    "line": "-4.5",
    "american_odds": "-110",
    "stake": "25.50",
}


EDIT_FORM = VALID_FORM | {
    "timestamp": "2026-07-04T19:05",
    "result": "pending",
    "closing_odds": "",
}


@pytest.fixture
def client(repository):
    return create_app(repository).test_client()


@pytest.fixture
def bets(repository, make_bet):
    """Three bets with distinct picks, spanning sports, books, and results."""
    repository.add(
        make_bet(
            pick="Pick A", american_odds=150, stake="20", result="won", closing_odds=100
        )
    )
    repository.add(
        make_bet(pick="Pick B", sport="Basketball", stake="30", result="lost")
    )
    repository.add(make_bet(pick="Pick C", book="FanDuel", stake="50"))


def cards(html: str) -> dict[str, str]:
    """Return each summary card's label and main value."""
    return dict(re.findall(r'<dt>(.*?)</dt>\s*<dd class="[^"]*">(.*?)</dd>', html))


def picks(html: str) -> list[str]:
    return re.findall(r"<td[^>]*>(Pick \w)</td>", html)


def test_index_without_bets(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "No bets yet" in response.text
    assert cards(response.text)["ROI"] == "-"


def test_index_shows_summary_and_bets_newest_id_first(client, bets):
    html = client.get("/").text
    assert cards(html) == {
        "Total bets": "3",
        "Record (W-L-P)": "1-1-0",
        "Total staked": "$100.00",
        "Net P&amp;L": "$0.00",
        "ROI": "+0.00%",
        "Average CLV": "+25.00%",
    }
    assert "1 pending" in html
    assert picks(html) == ["Pick C", "Pick B", "Pick A"]
    assert "+$30.00" in html  # Per-bet P&L
    assert "-$30.00" in html


@pytest.mark.parametrize(
    ("query", "expected", "record"),
    [
        ("sport=basketball", ["Pick B"], "0-1-0"),
        ("book=DraftKings", ["Pick B", "Pick A"], "1-1-0"),
        ("result=won", ["Pick A"], "1-0-0"),
        ("sport=Baseball&book=DraftKings&result=won", ["Pick A"], "1-0-0"),
        ("sport=Basketball&result=won", [], "0-0-0"),
        ("sport=&book=&result=", ["Pick C", "Pick B", "Pick A"], "1-1-0"),
        ("result=bogus", ["Pick C", "Pick B", "Pick A"], "1-1-0"),
    ],
)
def test_filters_apply_to_cards_and_table(client, bets, query, expected, record):
    html = client.get(f"/?{query}").text
    assert picks(html) == expected
    assert cards(html)["Total bets"] == str(len(expected))
    assert cards(html)["Record (W-L-P)"] == record


def test_add_bet_with_defaults(client, repository):
    response = client.post("/bets", data=VALID_FORM, follow_redirects=True)
    assert "Saved bet #1." in response.text
    [bet] = repository.list_all()
    assert (bet.pick, bet.american_odds) == ("Celtics -4.5", -110)
    assert bet.stake == Decimal("25.50")
    assert bet.result == Result.PENDING
    assert bet.timestamp.tzinfo is not None


@pytest.mark.parametrize(
    ("pick", "line", "odds"),
    [
        ("Tatum over 27.5 points", "27.5", "-115"),  # Player prop
        ("Celtics -4.5", "-4.5", "-110"),  # Spread
        ("Under 220.5", "220.5", "+100"),  # Total
        ("Lakers ML", "+160", "+160"),  # Moneyline
    ],
)
def test_add_bet_markets(client, repository, pick, line, odds):
    form = VALID_FORM | {"pick": pick, "line": line, "american_odds": odds}
    assert client.post("/bets", data=form).status_code == 303
    [bet] = repository.list_all()
    assert (bet.pick, bet.line, bet.american_odds) == (pick, line, int(odds))


def test_add_bet_with_timestamp_and_result(client, repository):
    form = VALID_FORM | {"timestamp": "2026-07-04T19:05", "result": "won"}
    client.post("/bets", data=form)
    [bet] = repository.list_all()
    assert bet.timestamp.isoformat().startswith("2026-07-04T19:05:00")
    assert bet.result == Result.WON


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("sport", "  ", "Sport cannot be blank."),
        ("line", "", "Line cannot be blank."),
        ("american_odds", "50", "Odds must be -100 or lower, or +100 or higher."),
        ("american_odds", "9" * 30, "Odds is too large."),
        ("stake", "-5", "Stake must be greater than zero."),
        ("stake", "1.234", "Stake cannot have more than two decimal places."),
        ("timestamp", "yesterday", "Timestamp must be ISO 8601"),
        ("result", "void", "Result must be pending, won, lost, or push."),
    ],
)
def test_add_bet_validation(client, repository, field, value, message):
    response = client.post("/bets", data=VALID_FORM | {field: value})
    assert response.status_code == 400
    assert message in response.text
    assert response.text.count('class="error"') == 1
    assert 'value="Lakers @ Celtics"' in response.text  # Other input is kept
    assert repository.list_all() == []


def test_add_bet_reports_every_error_at_once(client):
    response = client.post("/bets", data={})
    assert response.text.count('class="error"') == 8  # All but timestamp and result


def test_user_text_is_escaped(client, repository, make_bet):
    repository.add(make_bet(pick="<script>alert(1)</script>"))
    assert "<script>alert(1)" not in client.get("/").text


def test_settle_bet_keeps_filters(client, bets, repository):
    response = client.post(
        "/bets/3/settle?book=FanDuel", data={"result": "won", "closing_odds": "-200"}
    )
    assert response.status_code == 303
    assert response.location == "/?book=FanDuel"
    bet = repository.get(3)
    assert (bet.result, bet.closing_odds) == (Result.WON, -200)


def test_update_and_clear_closing_odds(client, bets, repository):
    client.post("/bets/1/settle", data={"result": "won", "closing_odds": "+120"})
    assert repository.get(1).closing_odds == 120
    client.post("/bets/1/settle", data={"result": "won", "closing_odds": ""})
    assert repository.get(1).closing_odds is None


def test_closing_odds_on_pending_bet(client, bets, repository):
    client.post("/bets/3/settle", data={"result": "pending", "closing_odds": "-160"})
    bet = repository.get(3)
    assert (bet.result, bet.closing_odds) == (Result.PENDING, -160)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"result": "won", "closing_odds": "50"}, "Closing odds must be -100 or lower"),
        ({"result": "pending"}, "Result must be won, lost, or push."),
        ({"result": "void"}, "Result must be won, lost, or push."),
        ({}, "Result must be won, lost, or push."),
    ],
)
def test_settle_validation(client, bets, repository, data, message):
    before = repository.get(1)
    response = client.post("/bets/1/settle", data=data)
    assert response.status_code == 400
    assert f"Bet #1 not saved. {message}" in response.text
    assert repository.get(1) == before


def test_settle_unknown_bet(client):
    assert client.post("/bets/99/settle", data={"result": "won"}).status_code == 404


def test_rejects_requests_from_other_sites(client, repository):
    evil = {"Origin": "https://evil.example"}
    assert client.post("/bets", data=VALID_FORM, headers=evil).status_code == 403
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert repository.list_all() == []
    same = {"Origin": "http://localhost"}
    assert client.post("/bets", data=VALID_FORM, headers=same).status_code == 303


@pytest.mark.parametrize(("args", "port"), [([], 5000), (["--port", "8000"], 8000)])
def test_web_command_binds_to_loopback(repository, monkeypatch, args, port):
    calls = []
    monkeypatch.setattr(cli_module, "BetRepository", lambda: repository)
    monkeypatch.setattr(Flask, "run", lambda self, **kwargs: calls.append(kwargs))
    result = CliRunner().invoke(cli_module.cli, ["web", *args])
    assert result.exit_code == 0
    assert (calls[0]["host"], calls[0]["port"]) == ("127.0.0.1", port)


def test_edit_form_is_prefilled(client, repository, make_bet):
    repository.add(make_bet(result="won", closing_odds=120))
    html = client.get("/bets/1/edit").text
    values = dict(re.findall(r'name="(\w+)" type="[^"]+" value="([^"]*)"', html))
    assert values == {
        "sport": "Baseball",
        "league": "MLB",
        "event": "Yankees @ Red Sox",
        "pick": "Yankees -1.5",
        "book": "DraftKings",
        "line": "-1.5",
        "american_odds": "-150",
        "stake": "30.00",
        "timestamp": "2026-07-04T19:05:00",
        "closing_odds": "+120",
    }
    assert '<option value="won" selected>' in html


def test_edit_bet(client, repository, make_bet):
    repository.add(make_bet(result="won", closing_odds=-160))
    response = client.post("/bets/1/edit?sport=Baseball", data=EDIT_FORM)
    assert response.status_code == 303
    assert response.location == "/?sport=Baseball"
    # The time was not changed, so its original UTC offset is kept.
    assert repository.get(1) == make_bet(id=1, **VALID_FORM)
    assert repository.get(1).timestamp.isoformat() == "2026-07-04T19:05:00-04:00"


def test_edit_timestamp_and_closing_odds(client, repository, make_bet):
    repository.add(make_bet())
    changes = {"timestamp": "2026-07-05T12:30", "closing_odds": "-120"}
    client.post("/bets/1/edit", data=EDIT_FORM | changes)
    bet = repository.get(1)
    assert bet.timestamp.isoformat().startswith("2026-07-05T12:30:00")
    assert bet.closing_odds == -120


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("pick", " ", "Pick cannot be blank."),
        ("american_odds", "50", "Odds must be -100 or lower"),
        ("stake", "0", "Stake must be greater than zero."),
        ("timestamp", "", "Timestamp cannot be blank."),
        ("result", "", "Result must be pending, won, lost, or push."),
        ("closing_odds", "50", "Closing odds must be -100 or lower"),
    ],
)
def test_invalid_edit(client, repository, make_bet, field, value, message):
    repository.add(make_bet())
    response = client.post("/bets/1/edit", data=EDIT_FORM | {field: value})
    assert response.status_code == 400
    assert message in response.text
    assert response.text.count('class="error"') == 1
    assert 'value="Lakers @ Celtics"' in response.text  # Other input is kept
    assert repository.get(1) == make_bet(id=1)


def test_delete_bet(client, bets, repository):
    assert client.get("/bets/1/delete").status_code == 405
    response = client.post("/bets/1/delete?book=DraftKings")
    assert response.status_code == 303
    assert response.location == "/?book=DraftKings"
    assert [bet.id for bet in repository.list_all()] == [2, 3]
    assert "Deleted bet #1." in client.get("/").text


def test_edit_and_delete_unknown_bet(client):
    assert client.get("/bets/99/edit").status_code == 404
    assert client.post("/bets/99/edit", data=EDIT_FORM).status_code == 404
    assert client.post("/bets/99/delete").status_code == 404


def test_edit_and_delete_reject_other_sites(client, repository, make_bet):
    evil = {"Origin": "https://evil.example"}
    repository.add(make_bet())
    edit = client.post("/bets/1/edit", data=EDIT_FORM, headers=evil)
    delete = client.post("/bets/1/delete", headers=evil)
    assert (edit.status_code, delete.status_code) == (403, 403)
    assert repository.list_all() == [make_bet(id=1)]


def test_archive_and_unarchive(client, bets, repository):
    response = client.post("/bets/1/archive?book=DraftKings")
    assert response.status_code == 303
    assert response.location == "/?book=DraftKings"
    assert repository.get(1).archived is True
    assert "Archived bet #1." in client.get("/").text

    response = client.post("/bets/1/unarchive?show=archived")
    assert response.location == "/?show=archived"
    assert repository.get(1).archived is False


@pytest.mark.parametrize("action", ["archive", "unarchive"])
def test_archive_protections(client, bets, repository, action):
    url = f"/bets/1/{action}"
    evil = {"Origin": "https://evil.example"}
    before = repository.list_all()
    assert client.get(url).status_code == 405
    assert client.post(url, headers=evil).status_code == 403
    assert client.post(f"/bets/99/{action}").status_code == 404
    assert repository.list_all() == before


@pytest.mark.parametrize(
    ("query", "expected", "record"),
    [
        ("", ["Pick C", "Pick B"], "0-1-0"),
        ("show=active", ["Pick C", "Pick B"], "0-1-0"),
        ("show=bogus", ["Pick C", "Pick B"], "0-1-0"),
        ("show=archived", ["Pick A"], "1-0-0"),
        ("show=all", ["Pick C", "Pick B", "Pick A"], "1-1-0"),
        ("show=all&result=won", ["Pick A"], "1-0-0"),
        ("result=won", [], "0-0-0"),
    ],
)
def test_show_filter(client, bets, repository, query, expected, record):
    repository.set_archived(1, True)
    html = client.get(f"/?{query}").text
    assert picks(html) == expected
    assert cards(html)["Record (W-L-P)"] == record
    # The export matches the dashboard, but oldest first.
    rows = csv.DictReader(io.StringIO(client.get(f"/bets.csv?{query}").text))
    assert [row["pick"] for row in rows] == expected[::-1]


def test_edit_keeps_bet_archived(client, repository, make_bet):
    repository.add(make_bet(archived=True))
    client.post("/bets/1/edit", data=EDIT_FORM)
    assert repository.get(1) == make_bet(id=1, archived=True, **VALID_FORM)


def test_export_download(client, bets):
    response = client.get("/bets.csv")
    assert response.status_code == 200
    assert response.content_type == "text/csv; charset=utf-8"
    assert response.headers["Content-Disposition"] == 'attachment; filename="bets.csv"'
    html = client.get("/?sport=Baseball&show=all").text
    assert 'href="/bets.csv?sport=Baseball&amp;show=all"' in html
