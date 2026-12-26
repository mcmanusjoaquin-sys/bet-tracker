import csv
import io

from bet_tracker.csv_export import to_csv

HEADER = (
    "id,timestamp,sport,league,event,pick,book,line,american_odds,closing_odds,"
    "stake,result,profit_loss,clv_pct,archived"
)


def test_to_csv(make_bet):
    settled = make_bet(
        id=1, american_odds=150, closing_odds=100, stake="20", result="won",
        archived=True,
    )
    assert to_csv([settled, make_bet(id=2)]).splitlines() == [
        HEADER,
        "1,2026-07-04T19:05:00-04:00,Baseball,MLB,Yankees @ Red Sox,Yankees -1.5,"
        "DraftKings,-1.5,150,100,20.00,won,30.00,25.00,true",
        "2,2026-07-04T19:05:00-04:00,Baseball,MLB,Yankees @ Red Sox,Yankees -1.5,"
        "DraftKings,-1.5,-150,,30.00,pending,,,false",
    ]


def test_to_csv_quotes_special_characters(make_bet):
    pick = 'Dončić "over" 27.5, points'
    [row] = csv.DictReader(io.StringIO(to_csv([make_bet(pick=pick)])))
    assert row["pick"] == pick


def test_to_csv_without_bets():
    assert to_csv([]) == HEADER + "\r\n"
