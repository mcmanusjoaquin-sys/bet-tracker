import pytest
from click.testing import CliRunner

from bet_tracker import cli as cli_module


@pytest.fixture
def run(repository, monkeypatch):
    """Invoke the CLI against the temporary database."""
    monkeypatch.setattr(cli_module, "BetRepository", lambda: repository)

    def invoke(*args: str, input: str | None = None):
        return CliRunner().invoke(cli_module.cli, args, input=input)

    return invoke


def test_add_then_list(run):
    answers = "Baseball\nMLB\nNYY @ BOS\nNYY -1.5\nDraftKings\n-1.5\n50\n-150\n30\n\n\n"
    added = run("add", input=answers)
    assert added.exit_code == 0
    assert "must be -100 or lower" in added.output  # 50 is rejected, then re-asked
    assert "Saved bet #1." in added.output

    header, _, row = run("list").output.splitlines()
    assert header.split()[0] == "ID"
    assert header.split()[-1] == "CLV"
    assert row.split()[0] == "1"
    assert row.split()[-2:] == ["pending", "-"]


def test_settle_and_update_closing_odds(run, repository, make_bet):
    repository.add(make_bet(american_odds=150, stake="20"))
    assert run("settle", "1", "won").output == "Bet #1 won: +$30.00\n"
    updated = run("settle", "1", "won", "--closing-odds", "+100")
    assert updated.output == "Bet #1 won: +$30.00, CLV +25.00%\n"
    assert "+25.00%" in run("list").output


def test_settle_accepts_negative_closing_odds(run, repository, make_bet):
    repository.add(make_bet())
    result = run("settle", "1", "lost", "--closing-odds", "-200")
    assert result.output == "Bet #1 lost: -$30.00, CLV +11.11%\n"


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("99", "won"), "No bet with ID 99."),
        (("1", "pending"), "'pending' is not one of"),
        (("1", "won", "--closing-odds", "50"), "must be -100 or lower"),
    ],
)
def test_settle_errors_leave_bet_unchanged(run, repository, make_bet, args, message):
    repository.add(make_bet())
    result = run("settle", *args)
    assert result.exit_code != 0
    assert message in result.output
    assert repository.list_all() == [make_bet(id=1)]


def test_stats(run, repository, make_bet):
    repository.add(
        make_bet(american_odds=150, stake="20", result="won", closing_odds=100)
    )
    repository.add(make_bet(sport="Basketball", stake="30", result="lost"))
    repository.add(make_bet(book="FanDuel", stake="50"))

    assert run("stats").output.splitlines() == [
        "Total bets       3",
        "Record (W-L-P)   1-1-0 (1 pending)",
        "Total staked     $100.00 ($50.00 settled)",
        "Net profit/loss  $0.00",
        "ROI              +0.00%",
        "Average CLV      +25.00% (1 with closing odds)",
    ]
    assert "0-1-0 (0 pending)" in run("stats", "--sport", "basketball").output
    assert "0-0-0 (1 pending)" in run("stats", "--book", "FANDUEL").output
    both = run("stats", "--sport", "basketball", "--book", "fanduel")
    assert both.output == "No matching bets.\n"


def test_empty_database(run):
    assert run("list").output == "No bets saved yet.\n"
    assert run("stats").output == "No matching bets.\n"
