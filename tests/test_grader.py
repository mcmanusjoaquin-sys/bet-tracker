"""Automatic grading: the grader, the web's confirm and batch buttons, and the CLI."""

import pytest
from click.testing import CliRunner
from test_live_scores import FINAL, SCHEDULED, game, nba_bet, no_network  # noqa: F401

from bet_tracker import cli as cli_module
from bet_tracker.grader import auto_settle, suggest_grade
from bet_tracker.live_scores import LiveScores, parse_game
from bet_tracker.models import Result
from bet_tracker.web import create_app

EVIL = {"Origin": "https://evil.example"}


def final(away=100, home=110, teams=("NY", "BOS"), **changes) -> dict:
    """Build a finished game, by default Knicks 100, Celtics 110."""
    names = {"away": teams[0], "home": teams[1]}
    return game(**FINAL | names | {"score": (str(away), str(home))} | changes)


def scores(*events) -> LiveScores:
    """Return the events for 26 December only."""
    return LiveScores(
        fetch=lambda _, day: {"events": list(events) if day.day == 26 else []}
    )


@pytest.fixture
def grade(nba_bet):  # noqa: F811
    def run(pick, line, bet_type=None, event=None, league="NBA", **bet):
        parsed = parse_game(event or final(), league)
        return suggest_grade(
            nba_bet(pick=pick, line=line, bet_type=bet_type, league=league, **bet),
            parsed,
        )

    return run


@pytest.fixture
def bets(repository, nba_bet):  # noqa: F811
    """A win, a loss, a push, a player prop, and a bet on another game."""
    for pick, line, bet_type in [
        ("Celtics -4.5", "-4.5", "spread"),
        ("Under 200.5", "200.5", "total"),
        ("Knicks +10", "+10", None),
        ("Tatum over 27.5 points", "27.5", "player_prop"),
    ]:
        repository.add(nba_bet(pick=pick, line=line, bet_type=bet_type))
    repository.add(nba_bet("Lakers @ Warriors", pick="Lakers ML", line="ML"))


def results(repository) -> list[str]:
    return [bet.result.value for bet in repository.list_all()]


# --- Grades ---


@pytest.mark.parametrize(
    ("pick", "line", "bet_type", "result", "reason"),
    [
        ("Over 209.5", "209.5", "total", "won", "total 210 > 209.5"),
        ("Under 209.5", "209.5", "total", "lost", "total 210 > 209.5"),
        ("over 210.5", "210.5", None, "lost", "total 210 < 210.5"),
        ("u210.5", "210.5", None, "won", "total 210 < 210.5"),
        ("O 210", "210", None, "push", "total 210 = 210"),
        ("Under 210", "u210", "total", "push", "total 210 = 210"),
        ("Over", "209.5", "total", "won", "total 210 > 209.5"),
        ("Knicks/Celtics over 209½", "209.5", None, "won", "total 210 > 209.5"),
        ("Celtics -9.5", "-9.5", "spread", "won", "BOS -9.5: 100.5 > 100"),
        ("Celtics -10.5", "-10.5", "spread", "lost", "BOS -10.5: 99.5 < 100"),
        ("Celtics -10", "-10", "spread", "push", "BOS -10: 100 = 100"),
        ("Knicks +10.5", "+10.5", None, "won", "NY +10.5: 110.5 > 110"),
        ("Knicks +9.5 (-110)", "+9.5", None, "lost", "NY +9.5: 109.5 < 110"),
        ("Knicks", "+10", "spread", "push", "NY +10: 110 = 110"),
        ("Celtics −9.5", "9.5", None, "won", "BOS -9.5: 100.5 > 100"),
        ("Celtics PK", "PK", None, "won", "BOS PK: 110 > 100"),
        ("Knicks", "0", "spread", "lost", "NY PK: 100 < 110"),
        ("Celtics ML", "ML", "moneyline", "won", "BOS won"),
        ("Knicks moneyline", "ML", None, "lost", "NY lost"),
        ("Knicks", "ML", None, "lost", "NY lost"),
        ("Celtics ML -110", "-110", None, "won", "BOS won"),  # The odds as the line
    ],
)
def test_grades(grade, pick, line, bet_type, result, reason):
    suggested = grade(pick, line, bet_type, american_odds=-110)
    assert suggested.result == result
    assert suggested.reason == f"Final BOS 110–100 · {reason}"


@pytest.mark.parametrize(
    ("pick", "line", "reason"),
    [("Celtics ML", "ML", "BOS tied"), ("Knicks PK", "PK", "NY PK: 20 = 20")],
)
def test_tie_is_a_push(grade, pick, line, reason):
    suggested = grade(pick, line, event=final(20, 20))
    assert suggested.result == Result.PUSH
    assert suggested.reason.endswith(reason)


@pytest.mark.parametrize("name", ["BOS", "Boston", "Boston Celtics", "celtics"])
def test_team_names(grade, name):
    assert grade(f"{name} ML", "ML").result == Result.WON


@pytest.mark.parametrize(
    ("pick", "event"),
    [
        ("Sixers ML", "Knicks @ 76ers"),
        ("76ers -3", "NYK @ PHI"),
        ("PHI -3", "Knicks @ Sixers"),
    ],
)
def test_team_aliases_and_numbered_names(grade, nba_bet, pick, event):  # noqa: F811
    line = "ML" if "ML" in pick else "-3"
    played = parse_game(final(teams=("NY", "PHI")), "NBA")
    bet = nba_bet(event, pick=pick, line=line)
    assert suggest_grade(bet, played).result == Result.WON


# --- Never graded ---


@pytest.mark.parametrize(
    "event",
    [
        game(),  # Live
        game(**SCHEDULED),
        final(name="STATUS_POSTPONED"),
        final(name="STATUS_CANCELED"),
        final(name="STATUS_SUSPENDED"),
        final(name="STATUS_FORFEIT"),
        final(away="", home=""),
        final(away="N/A"),
        final(away="1.5"),
        final(away="-1"),
        final(0, 0),
        final(away="", home=0),
    ],
)
def test_unfinished_or_unclear_games(grade, event):
    assert grade("Celtics ML", "ML", event=event) is None
    assert grade("Over 1.5", "1.5", event=event) is None


def test_missing_score_is_not_zero(grade):
    event = final()
    del event["competitions"][0]["competitors"][1]["score"]
    assert grade("Celtics ML", "ML", event=event) is None


def test_shortened_baseball_game(nba_bet):  # noqa: F811
    bet = nba_bet(league="MLB", pick="Celtics ML", line="ML")
    for detail, graded in (("Final", True), ("Final/10", True), ("Final/6", False)):
        played = parse_game(final(3, 5, detail=detail), "MLB")
        assert (suggest_grade(bet, played) is not None) == graded


@pytest.mark.parametrize("bet_type", ["player_prop", "other"])
@pytest.mark.parametrize(("pick", "line"), [("Over 200.5", "200.5"), ("Celtics", "ML")])
def test_types_that_are_never_graded(grade, bet_type, pick, line):
    assert grade(pick, line, bet_type) is None


@pytest.mark.parametrize("market", """
    1H|2H|1Q|2Q|3Q|4Q|Q1|H1|1P|first half|second half|1st half|first quarter|quarter
    F5|first 5|1st 5 innings|period|team total|TT|parlay|SGP|teaser|points|pts
    rebounds|assists|yards|TD|TDs|touchdowns|strikeouts|hits|goals|regulation
""".replace("\n", "|").split("|"))
def test_partial_games_and_derivatives(grade, market):
    market = market.strip()
    if not market:
        return
    for bet_type in (None, "total"):
        assert grade(f"{market} over 50.5", "50.5", bet_type) is None
        assert grade(f"Over 50.5 {market}", "50.5", bet_type) is None
    assert grade(f"Celtics -4.5 {market}", "-4.5", "spread") is None
    assert grade(f"Celtics {market} ML", "ML", "moneyline") is None
    assert grade("Over 50.5", f"50.5 {market}", "total") is None


@pytest.mark.parametrize(
    ("pick", "line", "bet_type"),
    [
        ("Lakers -4.5", "-4.5", "spread"),  # Not in this game
        ("Celtics Knicks", "-4.5", "spread"),
        ("Celtics or Knicks ML", "ML", None),
        ("Celtics ML + Over 200.5", "200.5", None),
        ("Celtics over 100.5", "100.5", "total"),  # A team total
        ("Tatum over 27.5", "27.5", None),
        ("Over/Under 200.5", "200.5", "total"),
        ("200.5", "200.5", "total"),
        ("Alt Celtics -4.5", "-4.5", "spread"),
        ("Celtics by 10+", "10", None),
        ("Celtics -4.5", "-5.5", "spread"),  # The pick and line disagree
        ("Celtics -4.5", "+4.5", "spread"),
        ("Over 200.5", "201.5", "total"),
        ("Over 200.5", "u200.5", "total"),
        ("Celtics -4.5", "ML", None),
        ("Celtics ML", "-4.5", None),
        ("Celtics", "4.5", "spread"),  # No sign
        ("Celtics -4.25", "-4.25", "spread"),  # Quarter lines can be half won
        ("Celtics", "-4.5 -110", "spread"),
        ("Celtics", "four", "spread"),
        ("Celtics", "-150", None),  # A price, but not this bet's
        ("Over 200.5", "+200.5", "total"),
        ("Over 200.5", "NaN", "total"),
        ("Over 200.5", "200.5", "spread"),  # The type disagrees
        ("Celtics -4.5", "-4.5", "moneyline"),
        ("Celtics ML", "ML", "spread"),
        ("Celtics -4.5", "-4.5", "total"),
    ],
)
def test_ambiguous_picks(grade, pick, line, bet_type):
    assert grade(pick, line, bet_type, american_odds=-110) is None


def test_ambiguous_team_and_wrong_game(nba_bet):  # noqa: F811
    shared = parse_game(final(teams=("LAL", "LAC")), "NBA")
    la = nba_bet("Lakers @ Clippers", pick="LA ML", line="ML")
    assert suggest_grade(la, shared) is None
    clear = nba_bet("Lakers @ Clippers", pick="Lakers ML", line="ML")
    assert suggest_grade(clear, shared).result == Result.LOST
    other = nba_bet("Lakers @ Clippers", pick="Over 200.5", line="200.5")
    assert suggest_grade(other, parse_game(final(), "NBA")) is None


def test_settled_bet_is_not_graded(grade):
    assert grade("Celtics ML", "ML", result="lost") is None


# --- Settling ---


def test_auto_settle(repository, bets):
    before = repository.list_all()
    dry = auto_settle(repository, scores(final()), before, dry_run=True)
    assert repository.list_all() == before
    outcome = auto_settle(repository, scores(final()), before)
    assert outcome == dry
    assert outcome.results() == "1 won, 1 lost, 1 push"
    assert [(bet.id, reason) for bet, reason in outcome.skipped] == [
        (4, "player prop bets aren't graded"),
        (5, "no matching game on the bet's date"),
    ]
    assert results(repository) == ["won", "lost", "push", "pending", "pending"]


def test_doubleheader_is_skipped(repository, nba_bet):  # noqa: F811
    repository.add(nba_bet(pick="Celtics ML", line="ML"))
    second = final(110, 100, start="2026-12-26T23:00Z")
    outcome = auto_settle(repository, scores(final(), second), repository.list_all())
    assert outcome.skipped[0][1] == "teams played more than once that day"


@pytest.mark.parametrize("next_day", ["rematch", "other game", "offline"])
def test_bet_logged_after_the_game_began(repository, nba_bet, next_day):  # noqa: F811
    """It may be on the next day's game between the same teams."""

    def fetch(_, day):
        if day.day == 26:
            return {"events": [final()]}
        if next_day == "offline":
            raise OSError
        teams = {} if next_day == "rematch" else {"away": "LAL"}
        return {"events": [game(**SCHEDULED, **teams, start="2026-12-28T00:00Z")]}

    late = nba_bet(pick="Celtics ML", line="ML", timestamp="2026-12-26T22:00:00-05:00")
    repository.add(late)
    outcome = auto_settle(repository, LiveScores(fetch=fetch), repository.list_all())
    assert len(outcome.settled) == (next_day == "other game")


def test_bet_changed_while_fetching_is_left_alone(repository, bets):
    stale = repository.list_all()

    def fetch(*_):
        repository.settle(1, Result.LOST)
        repository.delete_bet(2)
        return {"events": [final()]}

    outcome = auto_settle(repository, LiveScores(fetch=fetch), stale)
    assert [bet.id for bet, _ in outcome.settled] == [3]
    assert repository.get(1).result == Result.LOST


# --- Web ---


@pytest.fixture
def client(repository, bets):
    return create_app(repository, scores(final())).test_client()


def test_loading_only_suggests(client, repository):
    before = repository.list_all()
    client.get("/")
    found = client.get("/api/live-scores").json["scores"]
    assert found["1"]["grade"] == {
        "result": "won",
        "reason": "Final BOS 110–100 · BOS -4.5: 105.5 > 100",
    }
    assert [i for i in found if "grade" in found[i]] == ["1", "2", "3"]
    assert repository.list_all() == before


def test_confirm_grade(client, repository):
    repository.settle(1, Result.PENDING, closing_odds=-120)
    response = client.post(
        "/bets/1/confirm-grade?book=DraftKings", data={"result": "won"}
    )
    assert (response.status_code, response.location) == (303, "/?book=DraftKings")
    assert "Settled bet #1: won. Final BOS 110–100" in client.get("/").text
    bet = repository.get(1)
    assert (bet.result, bet.closing_odds) == (Result.WON, -120)


def test_confirm_grade_is_worked_out_again(client, repository):
    client.post("/bets/1/confirm-grade", data={"result": "lost"})
    assert "score has changed" in client.get("/").text
    client.post("/bets/4/confirm-grade", data={"result": "won"})
    assert "Bet #4 was not settled" in client.get("/").text
    assert results(repository) == ["pending"] * 5
    repository.settle(1, Result.LOST)
    client.post("/bets/1/confirm-grade", data={"result": "won"})
    assert repository.get(1).result == Result.LOST


def test_confirm_grade_errors(client):
    assert client.post("/bets/1/confirm-grade").status_code == 400
    missing = client.post("/bets/99/confirm-grade", data={"result": "won"})
    assert missing.status_code == 404


def test_batch_auto_settle(client, repository):
    assert client.post("/bets/auto-settle").status_code == 303
    page = client.get("/").text
    assert "Auto-settled 3 bets (1 won, 1 lost, 1 push). Skipped 2 (" in page
    assert results(repository) == ["won", "lost", "push", "pending", "pending"]


def test_batch_only_settles_bets_in_view(client, repository):
    repository.set_archived(1, True)
    client.post("/bets/auto-settle")
    assert results(repository)[:3] == ["pending", "lost", "push"]


@pytest.mark.parametrize("path", ["/bets/1/confirm-grade", "/bets/auto-settle"])
def test_settling_protections(client, repository, path):
    data = {"result": "won"}
    assert client.post(path, data=data, headers=EVIL).status_code == 403
    assert client.get(path).status_code == 405
    assert results(repository) == ["pending"] * 5


# --- CLI ---


@pytest.fixture
def run(repository, monkeypatch):
    monkeypatch.setattr(cli_module, "BetRepository", lambda: repository)
    monkeypatch.setattr(cli_module, "LiveScores", lambda: scores(final()))
    return lambda *args: CliRunner().invoke(cli_module.cli, ["auto-settle", *args])


def test_cli_dry_run_then_settle(run, repository, bets):
    result = run("--dry-run")
    assert result.exit_code == 0
    assert "Would settle #1 won: Celtics -4.5 (Final BOS 110–100" in result.output
    assert "Would settle 3 bets (1 won, 1 lost, 1 push), skipped 2." in result.output
    assert results(repository) == ["pending"] * 5

    result = run()
    assert "Settled #3 push: Knicks +10" in result.output
    assert "Skipped #4: Tatum over 27.5 points (player prop" in result.output
    assert "Settled 3 bets (1 won, 1 lost, 1 push), skipped 2." in result.output
    assert results(repository) == ["won", "lost", "push", "pending", "pending"]


def test_cli_ignores_archived_bets(run, repository, nba_bet):  # noqa: F811
    assert run().output == "No pending bets.\n"
    repository.add(nba_bet(pick="Celtics ML", line="ML", archived=True))
    assert run().output == "No pending bets.\n"


def test_cli_offline(run, repository, bets, monkeypatch):
    def offline(*_):
        raise OSError

    monkeypatch.setattr(cli_module, "LiveScores", lambda: LiveScores(fetch=offline))
    result = run()
    assert result.exit_code == 0
    assert "(scores unavailable)" in result.output
    assert "Settled 0 bets, skipped 5." in result.output
