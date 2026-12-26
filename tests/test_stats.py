from decimal import Decimal

import pytest

from bet_tracker.stats import clv, decimal_odds, profit, summarize


@pytest.mark.parametrize(
    ("american", "expected"),
    [(150, "2.5"), (100, "2"), (-100, "2"), (-200, "1.5")],
)
def test_decimal_odds(american, expected):
    assert decimal_odds(american) == Decimal(expected)


@pytest.mark.parametrize(
    ("odds", "stake", "result", "expected"),
    [
        (150, "20", "won", "30.00"),
        (-150, "30", "won", "20.00"),
        (-110, "25", "won", "22.73"),  # 22.727... rounds to the cent
        (-150, "30", "lost", "-30.00"),
        (-150, "30", "push", "0.00"),
    ],
)
def test_profit(make_bet, odds, stake, result, expected):
    bet = make_bet(american_odds=odds, stake=stake, result=result)
    assert profit(bet) == Decimal(expected)


def test_pending_bet_has_no_profit(make_bet):
    assert profit(make_bet()) is None


@pytest.mark.parametrize(
    ("taken", "closing", "expected"),
    [
        (150, 100, "25"),  # 2.5 / 2.0: beat the close
        (100, 150, "-20"),  # 2.0 / 2.5: worse than the close
        (-110, -110, "0"),
        (100, -100, "0"),  # The same price written two ways
    ],
)
def test_clv(make_bet, taken, closing, expected):
    bet = make_bet(american_odds=taken, closing_odds=closing)
    assert clv(bet) == Decimal(expected)


def test_clv_needs_closing_odds(make_bet):
    assert clv(make_bet()) is None


@pytest.mark.parametrize("closing", [0, 99, -99])
def test_invalid_closing_odds_rejected(make_bet, closing):
    with pytest.raises(ValueError):
        make_bet(closing_odds=closing)


def test_summarize(make_bet):
    summary = summarize(
        [
            make_bet(american_odds=150, stake="20", result="won", closing_odds=100),
            make_bet(american_odds=100, stake="10", result="lost", closing_odds=150),
            make_bet(stake="10", result="push"),
            make_bet(stake="60"),
        ]
    )
    assert (summary.won, summary.lost, summary.push, summary.pending) == (1, 1, 1, 1)
    assert summary.total == 4
    assert summary.staked == 100
    assert summary.settled_stake == 40
    assert summary.net_profit == 20
    assert summary.roi == 50  # Excludes the pending stake
    assert summary.average_clv == Decimal("2.5")
    assert summary.clv_count == 2


def test_summarize_without_settled_bets(make_bet):
    summary = summarize([make_bet()])
    assert summary.net_profit == 0
    assert summary.roi is None
    assert summary.average_clv is None
