"""Suggests results and closing odds for full-game bets.

Grading is deliberately strict. A pick must consist of nothing but a recognized
form, such as "Over 44.5", "Bengals -6.5", or "Bengals ML", and must agree with the
bet's line and type. Anything else is left for the user to settle.
"""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from bet_tracker.live_scores import (
    LEAGUES,
    TEAM_ALIASES,
    ClosingOdds,
    Found,
    Game,
    LiveScores,
    Team,
    event_teams,
    find_game,
    league_key,
    names_team,
    normalize,
    score_text,
)
from bet_tracker.models import Bet, BetType, Result
from bet_tracker.repository import BetRepository

# Partial games, combined bets, and player statistics
DERIVATIVE = re.compile(
    r"""(?<![a-z0-9])(?:
        [1-4]\s?[hqp] | [hqp]\s?[1-4]
        | (?:1st|2nd|3rd|4th|first|second|third|fourth)\s+(?:\d+|five|half|quarter|period|inning)
        | half | halves | halftime | quarters? | periods? | innings? | regulation
        | f\s?[357] | nrfi | yrfi
        | team\s+totals? | tt | parlay | sgp | teaser
        | points | pts | rebounds? | rebs | assists? | asts? | yards? | yds
        | tds? | touchdowns? | strikeouts? | hits? | goals? | threes | sacks?
        | receptions? | completions? | interceptions? | saves | shots
    )(?![a-z0-9])""",
    re.IGNORECASE | re.VERBOSE,
)
NUMBER = re.compile(r"(?<![\w.+-])[+-]?\d+(?:\.\d+)?(?![\w.+])")
# A lone letter needs a number after it, as in "u44.5", unlike in "Seattle U -7.5".
DIRECTION = re.compile(
    r"(?<![\w'/])((?:over|under)(?=[\s\d]|$)|[ou](?=\s*\d))", re.IGNORECASE
)
MONEYLINE = re.compile(r"(?<!\w)(?:ml|money\s?line)(?!\w)", re.IGNORECASE)
PICK_EM = re.compile(r"(?<!\w)(?:pk|pick\s?'?em)(?!\w)", re.IGNORECASE)
FILLER = re.compile(
    r"(?<!\w)(?:game total|total|spread|run line|puck line)(?!\w)", re.IGNORECASE
)


class CannotGrade(Exception):
    """Carries the reason a bet is left for the user to settle."""


@dataclass(frozen=True)
class Grade:
    result: Result
    reason: str  # E.g. "Final MIN 20–17 · total 37 < 41.5"


def suggest_grade(bet: Bet, game: Game) -> Grade | None:
    """Return the suggested result, or None if anything is ambiguous."""
    try:
        return grade(bet, game)
    except CannotGrade:
        return None


def grade(bet: Bet, game: Game) -> Grade:
    """Return the suggested result, or raise CannotGrade with the reason."""
    if bet.result != Result.PENDING:
        raise CannotGrade("already settled")
    league, college = check_bet(bet, game)
    if game.state in ("live", "scheduled"):
        raise CannotGrade("game not finished")
    if game.state != "final":
        raise CannotGrade("game postponed or canceled")
    home, away = read_score(game.home), read_score(game.away)
    if home == away == 0:  # Far likelier to be missing data
        raise CannotGrade("final score unavailable")
    innings = re.search(r"/(\d+)$", game.detail)
    if league == "MLB" and innings and int(innings[1]) < 9:
        raise CannotGrade("shortened game")  # Sportsbooks' rules differ

    market = read_market(bet, game, college)
    if market.kind == BetType.TOTAL:
        result, detail = grade_total(market, home + away)
    else:
        own, other = (home, away) if market.team == game.home else (away, home)
        result, detail = grade_side(market, own, other)
    return Grade(result, f"Final {score_text(game)} · {detail}")


def check_bet(bet: Bet, game: Game) -> tuple[str | None, bool]:
    """Return the bet's league and whether it's college, if it's on the full game."""
    if bet.bet_type in (BetType.PLAYER_PROP, BetType.OTHER):
        raise CannotGrade(f"{bet.bet_type.label.lower()} bets aren't graded")
    if any(DERIVATIVE.search(text) for text in (bet.pick, bet.line, bet.event)):
        raise CannotGrade("not a full-game bet")
    league = league_key(bet)
    college = league is None or LEAGUES[league].college
    if find_game(bet.event, [game], college) is None:
        raise CannotGrade("event doesn't match the game")
    return league, college


def read_score(team: Team) -> int:
    if not re.fullmatch(r"[0-9]+", team.score):
        raise CannotGrade("final score unavailable")
    return int(team.score)


# --- Reading the bet ---


@dataclass(frozen=True)
class Market:
    """What a bet is on, once its pick, line, and type all agree."""

    kind: BetType  # Total, spread, or moneyline
    line: Decimal = Decimal(0)
    over: bool = False  # For totals
    team: Team | None = None  # For spreads and moneylines


def clean(text: str) -> str:
    """Use plain minus signs, and decimals in place of ½."""
    text = re.sub("[−–—]", "-", text)
    return re.sub(r"(\d)\s?½", r"\1.5", text).strip()


def read_market(bet: Bet, game: Game, college: bool) -> Market:
    """Work out what the bet is on, raising CannotGrade if any part is unclear."""
    text = clean(bet.pick)
    directions = {word[0].casefold() for word in DIRECTION.findall(text)}
    text = DIRECTION.sub(" ", text)
    says_moneyline = bool(MONEYLINE.search(text))
    numbers = ["0"] if PICK_EM.search(text) else []
    for pattern in (MONEYLINE, PICK_EM, FILLER):
        text = pattern.sub(" ", text)
    numbers += NUMBER.findall(text)
    price = f"{bet.american_odds:+d}"
    if price in numbers:  # The pick may repeat the odds, as in "Bengals ML -150"
        numbers.remove(price)
    name = normalize(NUMBER.sub(" ", text))
    if len(directions) > 1 or len(numbers) > 1:
        raise CannotGrade("pick is unclear")

    if directions:
        market = read_total(bet, directions.pop() == "o", numbers)
        if says_moneyline or (name and not names_both_teams(text, game, college)):
            raise CannotGrade("pick is unclear")
    else:
        team = read_team(name, game, college)
        line = clean(bet.line)
        if says_moneyline or MONEYLINE.fullmatch(line) or is_price(line, bet):
            if numbers or not (MONEYLINE.fullmatch(line) or is_price(line, bet)):
                raise CannotGrade("pick and line don't agree")
            market = Market(BetType.MONEYLINE, team=team)
        else:
            market = Market(BetType.SPREAD, read_spread(line, numbers), team=team)
    if bet.bet_type not in (None, market.kind):
        raise CannotGrade("bet type doesn't fit the pick and line")
    return market


def is_price(line: str, bet: Bet) -> bool:
    """Return whether the line just repeats the odds, as older moneylines do."""
    return line == f"{bet.american_odds:+d}"


def read_team(name: str, game: Game, college: bool) -> Team:
    """Return the one team a normalized name stands for."""
    names = {name, TEAM_ALIASES.get(name, name)}
    teams = [
        team
        for team in (game.home, game.away)
        if any(names_team(n, team, college) for n in names)
    ]
    if len(teams) != 1:
        raise CannotGrade("pick doesn't clearly name one team or over/under")
    return teams[0]


def names_both_teams(text: str, game: Game, college: bool) -> bool:
    """Return whether a total's pick just repeats the matchup: "Bills/Jets under 40"."""
    sides = event_teams(NUMBER.sub(" ", text).strip())
    if sides is None:
        return False
    try:
        teams = [read_team(normalize(side), game, college) for side in sides]
    except CannotGrade:
        return False
    return teams[0] != teams[1]


def read_number(text: str) -> Decimal:
    """Parse a line that is only a number, in halves."""
    if not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", text):
        raise CannotGrade("line isn't a number")
    number = Decimal(text)
    if number % Decimal("0.5"):  # Quarter lines can be half won
        raise CannotGrade("line isn't in halves")
    return number


def read_total(bet: Bet, over: bool, numbers: list[str]) -> Market:
    line = clean(bet.line)
    if direction := DIRECTION.match(line):  # "O 44.5"
        if (direction[1][0].casefold() == "o") != over:
            raise CannotGrade("pick and line don't agree")
        line = line[direction.end() :].strip()
    total = read_number(line)
    if line[0] in "+-" or total == 0:
        raise CannotGrade("line isn't a total")
    if numbers and (numbers[0][0] in "+-" or Decimal(numbers[0]) != total):
        raise CannotGrade("pick and line don't agree")
    return Market(BetType.TOTAL, total, over=over)


def read_spread(line: str, numbers: list[str]) -> Decimal:
    spread = Decimal(0) if PICK_EM.fullmatch(line) else read_number(line)
    if abs(spread) >= 100:
        raise CannotGrade("line isn't a spread")
    picked = Decimal(numbers[0]) if numbers else None
    if spread and line[0] not in "+-":
        # Without a sign the side is a guess, unless the pick has one.
        if not numbers or numbers[0][0] not in "+-" or abs(picked) != spread:
            raise CannotGrade("spread has no + or - sign")
        return picked
    if picked is not None and picked != spread:
        raise CannotGrade("pick and line don't agree")
    return spread


# --- Comparing scores ---


def compare(left: Decimal | int, right: Decimal | int) -> tuple[Result, str]:
    """Return the result for whoever wants left to be higher, and the comparison."""
    if left > right:
        return Result.WON, ">"
    return (Result.LOST, "<") if left < right else (Result.PUSH, "=")


def grade_total(market: Market, total: int) -> tuple[Result, str]:
    result, sign = compare(total, market.line)
    if not market.over and result != Result.PUSH:
        result = Result.LOST if result == Result.WON else Result.WON
    return result, f"total {total} {sign} {market.line}"


def grade_side(market: Market, own: int, other: int) -> tuple[Result, str]:
    name = market.team.abbreviation
    result, sign = compare(own + market.line, other)
    if market.kind == BetType.MONEYLINE:
        outcome = {Result.WON: "won", Result.LOST: "lost", Result.PUSH: "tied"}
        return result, f"{name} {outcome[result]}"
    line = f"{market.line:+}" if market.line else "PK"
    return result, f"{name} {line}: {own + market.line} {sign} {other}"


# --- Closing odds ---


@dataclass(frozen=True)
class Closing:
    """A bet's closing odds, or a note of what the line closed at if it moved.

    Odds on a different line can't be compared with the bet's, so they are never
    given as its closing odds.
    """

    provider: str
    odds: int | None = None
    note: str | None = None  # E.g. "Closed -7.5 (-110)"

    def __str__(self) -> str:
        return self.note or f"closing odds {self.odds:+d}"


def closing_market(bet: Bet, found: Found) -> Market:
    """Return what the bet is on, or raise CannotGrade if it can't have closing odds."""
    game = require_game(found)
    if bet.bet_type in (BetType.PLAYER_PROP, BetType.OTHER):
        raise CannotGrade(f"not available for {bet.bet_type.label.lower()} bets")
    _, college = check_bet(bet, game)
    if game.state == "scheduled":
        raise CannotGrade("game hasn't started")
    if game.state not in ("live", "final"):
        raise CannotGrade("game postponed or canceled")
    return read_market(bet, game, college)


def match_closing(market: Market, game: Game, closing: ClosingOdds | None) -> Closing:
    """Return the closing odds for the bet's side, or raise CannotGrade."""
    if closing is None:
        raise CannotGrade("closing odds unavailable")
    home = market.team == game.home
    if market.kind == BetType.MONEYLINE:
        line = None
        odds = closing.home_moneyline if home else closing.away_moneyline
    elif market.kind == BetType.SPREAD:
        line = closing.home_spread if home else closing.away_spread
        odds = closing.home_spread_odds if home else closing.away_spread_odds
    else:
        line = closing.total
        odds = closing.over_odds if market.over else closing.under_odds
    if market.kind != BetType.MONEYLINE:
        if line is None:
            raise CannotGrade("closing odds unavailable")
        if abs(line - float(market.line)) > 1e-6:
            text = f"{line:g}"
            if market.kind == BetType.SPREAD:
                text = f"{line:+g}" if line else "PK"
            price = f" ({odds:+d})" if odds else ""
            return Closing(closing.provider, note=f"Closed {text}{price}")
    if odds is None:
        raise CannotGrade("closing odds unavailable")
    return Closing(closing.provider, odds)


def find_closing(
    bets: Iterable[Bet], found: dict[int, Found], live_scores: LiveScores
) -> dict[int, Closing | str]:
    """Look up closing odds for the bets without any, or the reason there are none."""
    results: dict[int, Closing | str] = {}
    markets = {}
    for bet in bets:
        if bet.closing_odds is not None or bet.id not in found:
            continue
        try:
            market = closing_market(bet, found[bet.id])
        except CannotGrade as exc:
            results[bet.id] = str(exc)
        else:
            markets[bet.id] = (market, league_key(bet), found[bet.id].game)
    odds = live_scores.closing_odds((league, game) for _, league, game in markets.values())
    for bet_id, (market, _, game) in markets.items():
        try:
            results[bet_id] = match_closing(market, game, odds[game])
        except CannotGrade as exc:
            results[bet_id] = str(exc)
    return results


@dataclass(frozen=True)
class Backfill:
    updated: list[tuple[Bet, Closing]]
    skipped: list[tuple[Bet, str]]  # With the reason


def fill_closing_odds(
    repository: BetRepository,
    live_scores: LiveScores,
    bets: Iterable[Bet],
    *,
    dry_run: bool = False,
) -> Backfill:
    """Save closing odds for the bets, settled or not, that have none."""
    bets = [bet for bet in bets if bet.closing_odds is None]
    results = find_closing(bets, live_scores.find(bets, settled=True), live_scores)
    outcome = Backfill([], [])
    for bet in bets:
        closing = results[bet.id]
        if isinstance(closing, str):
            outcome.skipped.append((bet, closing))
        elif closing.odds is None:
            outcome.skipped.append((bet, f"line moved: {closing.note}"))
        elif not dry_run and (
            # Fetching takes a moment, in which the bet may be edited.
            repository.get(bet.id) != bet
            or not repository.fill_closing_odds(bet.id, closing.odds)
        ):
            outcome.skipped.append((bet, "bet was changed meanwhile"))
        else:
            outcome.updated.append((bet, closing))
    return outcome


# --- Grading and settling several bets ---


def require_game(found: Found) -> Game:
    if found.game is None or found.problem:
        raise CannotGrade(found.problem or "no matching game on the bet's date")
    return found.game


def grade_found(bet: Bet, found: Found) -> Grade:
    """Grade a bet from its looked-up game, or raise CannotGrade."""
    return grade(bet, require_game(found))


def suggestions(bets: Iterable[Bet], found: dict[int, Found]) -> dict[int, Grade]:
    """Return the grades of the bets that have one."""
    grades = {}
    for bet in bets:
        if bet.id in found:
            try:
                grades[bet.id] = grade_found(bet, found[bet.id])
            except CannotGrade:
                pass
    return grades


@dataclass(frozen=True)
class Outcome:
    settled: list[tuple[Bet, Grade]]
    skipped: list[tuple[Bet, str]]  # With the reason
    closing: dict[int, Closing] = field(default_factory=dict)  # By settled bet's ID

    def closing_count(self) -> int:
        """Return how many settled bets got closing odds."""
        return sum(closing.odds is not None for closing in self.closing.values())

    def results(self) -> str:
        """Return the settled results, e.g. "2 won, 1 lost"."""
        counts = Counter(grade.result.value for _, grade in self.settled)
        return ", ".join(f"{counts[r]} {r}" for r in Result if counts[r])

    def reasons(self) -> str:
        """Return why bets were skipped, e.g. "2 game not finished, 1 pick is unclear"."""
        counts = Counter(reason for _, reason in self.skipped)
        return ", ".join(f"{count} {reason}" for reason, count in counts.most_common())


def auto_settle(
    repository: BetRepository,
    live_scores: LiveScores,
    bets: Iterable[Bet],
    *,
    dry_run: bool = False,
    expected: Result | None = None,
) -> Outcome:
    """Settle the pending bets that can be graded, unless it's a dry run.

    Closing odds are saved too for bets without any, if they can be found.

    Pass expected to settle only if the grade is still the one the user confirmed.
    """
    bets = [bet for bet in bets if bet.result == Result.PENDING]
    found = live_scores.find(bets)
    outcome = Outcome([], [])
    grades = {}
    reasons = {}
    for bet in bets:
        try:
            suggested = grade_found(bet, found[bet.id])
            if expected and suggested.result != expected:
                raise CannotGrade("score has changed")
            grades[bet.id] = suggested
        except CannotGrade as exc:
            reasons[bet.id] = str(exc)
    closings = find_closing((b for b in bets if b.id in grades), found, live_scores)
    for bet in bets:
        if bet.id in grades:
            closing = closings.get(bet.id)
            closing = closing if isinstance(closing, Closing) else None
            # Fetching takes a moment, in which the bet may be edited.
            if dry_run or (
                repository.get(bet.id) == bet
                and repository.settle_pending(
                    bet.id, grades[bet.id].result, closing.odds if closing else None
                )
            ):
                outcome.settled.append((bet, grades[bet.id]))
                if closing:
                    outcome.closing[bet.id] = closing
                continue
            reasons[bet.id] = "bet was changed meanwhile"
        outcome.skipped.append((bet, reasons[bet.id]))
    return outcome
