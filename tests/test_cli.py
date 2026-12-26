import csv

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


def test_edit_keeps_everything_on_enter(run, repository, make_bet):
    repository.add(make_bet(result="won", closing_odds=-160))
    before = repository.get(1)
    result = run("edit", "1", input="\n" * 11)
    assert result.exit_code == 0
    assert "Updated Bet #1" in result.output
    assert repository.get(1) == before


def test_edit_changes_resets_and_clears(run, repository, make_bet):
    repository.add(make_bet(result="won", closing_odds=-160))
    # Change pick, odds (after an invalid try), and stake; reopen; clear closing odds
    answers = "\n\n\nNew pick\n\n\n50\n+120\n45.5\n\npending\nnone\n"
    result = run("edit", "1", input=answers)
    assert "must be -100 or lower" in result.output
    assert repository.get(1) == make_bet(
        id=1, pick="New pick", american_odds=120, stake="45.5"
    )


def test_edit_sets_closing_odds(run, repository, make_bet):
    repository.add(make_bet())
    run("edit", "1", input="\n" * 10 + "20\n-170\n")
    assert repository.get(1) == make_bet(id=1, closing_odds=-170)


def test_abandoned_edit_saves_nothing(run, repository, make_bet):
    repository.add(make_bet())
    assert run("edit", "1", input="Hockey\n").exit_code == 1
    assert repository.get(1) == make_bet(id=1)


@pytest.mark.parametrize("args", [("edit", "99"), ("delete", "99"), ("delete", "99", "-y")])
def test_edit_and_delete_unknown_bet(run, args):
    result = run(*args)
    assert result.exit_code == 1
    assert result.output == "Error: No bet with ID 99.\n"


def test_delete_asks_first(run, repository, make_bet):
    repository.add(make_bet())
    declined = run("delete", "1", input="n\n")
    assert declined.exit_code == 1
    assert declined.output.splitlines()[0] == (
        "Bet #1: 2026-07-04 Baseball, Yankees @ Red Sox, "
        "Yankees -1.5 at -150 (DraftKings), $30.00, pending"
    )
    assert repository.get(1) is not None

    assert "Deleted bet #1." in run("delete", "1", input="y\n").output
    assert repository.get(1) is None


@pytest.mark.parametrize("flag", ["-y", "--yes"])
def test_delete_without_asking(run, repository, make_bet, flag):
    repository.add(make_bet())
    result = run("delete", "1", flag)
    assert "Delete this bet?" not in result.output
    assert repository.get(1) is None


@pytest.fixture
def mixed_bets(repository, make_bet):
    """An active win and an archived loss."""
    repository.add(
        make_bet(pick="Kept", american_odds=100, stake="10", result="won")
    )
    repository.add(
        make_bet(
            pick="Hidden",
            sport="Basketball",
            book="FanDuel",
            stake="30",
            result="lost",
            archived=True,
        )
    )


def test_archive_and_unarchive(run, repository, make_bet):
    repository.add(make_bet())
    assert run("archive", "1").output == "Archived bet #1.\n"
    assert repository.get(1).archived is True
    assert run("list").output == "No matching bets.\n"
    assert run("unarchive", "1").output == "Unarchived bet #1.\n"
    assert repository.get(1) == make_bet(id=1)


@pytest.mark.parametrize("command", ["archive", "unarchive"])
def test_archive_unknown_bet(run, command):
    result = run(command, "99")
    assert result.exit_code == 1
    assert result.output == "Error: No bet with ID 99.\n"


def test_edit_keeps_bet_archived(run, repository, make_bet):
    repository.add(make_bet(archived=True))
    run("edit", "1", input="Hockey\n" + "\n" * 10)
    assert repository.get(1) == make_bet(id=1, sport="Hockey", archived=True)


@pytest.mark.parametrize(
    ("flags", "shown", "record", "staked"),
    [
        ((), {"Kept"}, "1-0-0", "$10.00"),
        (("--include-archived",), {"Kept", "Hidden"}, "1-1-0", "$40.00"),
        (("--archived-only",), {"Hidden"}, "0-1-0", "$30.00"),
    ],
)
def test_list_and_stats_archive_flags(run, mixed_bets, flags, shown, record, staked):
    listing = run("list", *flags).output
    assert {pick for pick in ("Kept", "Hidden") if pick in listing} == shown
    stats = run("stats", *flags).output
    assert record in stats
    assert f"Total staked     {staked}" in stats


def test_list_marks_archived_bets_when_mixed(run, mixed_bets):
    header, _, *rows = run("list", "--include-archived").output.splitlines()
    assert header.split()[-1] == "Archived"
    assert [row.split()[-1] for row in rows] == ["no", "yes"]


@pytest.mark.parametrize("command", ["list", "stats", "export"])
def test_archive_flags_are_exclusive(run, command):
    result = run(command, "--include-archived", "--archived-only")
    assert result.exit_code == 2
    assert "not both" in result.output


@pytest.mark.parametrize(
    ("args", "picks"),
    [
        ((), ["Kept"]),
        (("--include-archived",), ["Kept", "Hidden"]),
        (("--archived-only",), ["Hidden"]),
        (("--include-archived", "--sport", "basketball"), ["Hidden"]),
        (("--include-archived", "--book", "DRAFTKINGS"), ["Kept"]),
        (("--include-archived", "--result", "lost"), ["Hidden"]),
        (("--result", "lost"), []),
    ],
)
def test_export_filters(run, mixed_bets, tmp_path, args, picks):
    path = tmp_path / "out.csv"
    result = run("export", str(path), *args)
    assert result.exit_code == 0
    assert f"Exported {len(picks)} bet" in result.output
    with path.open(encoding="utf-8", newline="") as file:
        assert [row["pick"] for row in csv.DictReader(file)] == picks


def test_export_defaults_to_bets_csv(run, repository, make_bet, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repository.add(make_bet(pick="Dončić over 27.5"))
    assert run("export").output == "Exported 1 bet to bets.csv.\n"
    assert "Dončić" in (tmp_path / "bets.csv").read_bytes().decode("utf-8")


def test_export_errors(run, repository, db_path, make_bet, tmp_path):
    repository.add(make_bet())
    assert "choose another file" in run("export", str(db_path)).output
    assert repository.list_all() == [make_bet(id=1)]  # The database is intact
    missing = run("export", str(tmp_path / "missing" / "out.csv"))
    assert missing.exit_code == 1
    assert "Could not write" in missing.output
