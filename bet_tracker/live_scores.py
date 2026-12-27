"""Best-effort games, live scores, and closing odds, from ESPN's public endpoints.

Only a league with a date or a game's ID is ever sent to ESPN. Every failure (offline, slow, or
unexpected data) means "no score" rather than an error.
"""

import json
import math
import re
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import urlopen

from bet_tracker.models import MAX_ODDS, Bet, Result

BASE_URL = "https://site.api.espn.com/apis/site/v2/sports"
CORE_URL = "https://sports.core.api.espn.com/v2/sports"
TIMEOUT_SECONDS = 4
CACHE_SECONDS = 60
REFRESH_SECONDS = 5  # The least time between fetches when asked to refresh
CLOSING_CACHE_SECONDS = 24 * 60 * 60  # Closing odds of finished games don't change
CLOSING_RETRY_SECONDS = 5 * 60  # For games in progress, or without closing odds yet


@dataclass(frozen=True)
class League:
    path: str
    period: str = ""  # Prefix for a period number, e.g. "Q" for Q3
    periods: int = 0  # Periods in regulation time
    college: bool = False
    group: int | None = None  # Asks for every college game, not only ranked teams

    @property
    def sport(self) -> str:
        return self.path.partition("/")[0].capitalize()


LEAGUES = {
    "NBA": League("basketball/nba", "Q", 4),
    "NFL": League("football/nfl", "Q", 4),
    "MLB": League("baseball/mlb"),
    "NHL": League("hockey/nhl", "P", 3),
    "NCAAB": League("basketball/mens-college-basketball", "H", 2, True, 50),
    "NCAAF": League("football/college-football", "Q", 4, True, 80),
}
LEAGUE_ALIASES = {
    "NCAAM": "NCAAB",
    "NCAAMB": "NCAAB",
    "CBB": "NCAAB",
    "NCAABASKETBALL": "NCAAB",
    "COLLEGEBASKETBALL": "NCAAB",
    "NCAAFB": "NCAAF",
    "CFB": "NCAAF",
    "NCAAFOOTBALL": "NCAAF",
    "COLLEGEFOOTBALL": "NCAAF",
}
# Common names that ESPN doesn't use, already normalized
TEAM_ALIASES = {
    "sixers": "76ers",
    "niners": "49ers",
    "cavs": "cavaliers",
    "mavs": "mavericks",
    "wolves": "timberwolves",
    "blazers": "trail blazers",
    "pats": "patriots",
    "bucs": "buccaneers",
    "dbacks": "diamondbacks",
    "d backs": "diamondbacks",
    "was": "wsh",
    "cws": "chw",
}


@dataclass(frozen=True)
class Team:
    abbreviation: str
    location: str
    nickname: str
    display_name: str
    short_name: str
    score: str


@dataclass(frozen=True)
class Odds:
    """A sportsbook's pre-game odds, as display text; None where not offered."""

    provider: str
    spread: str | None  # E.g. "MIN -7"
    total: str | None
    away_moneyline: str | None
    home_moneyline: str | None


@dataclass(frozen=True)
class ClosingOdds:
    """A sportsbook's last odds before a game began; None where not offered."""

    provider: str
    home_moneyline: int | None = None
    away_moneyline: int | None = None
    home_spread: float | None = None
    away_spread: float | None = None
    home_spread_odds: int | None = None
    away_spread_odds: int | None = None
    total: float | None = None
    over_odds: int | None = None
    under_odds: int | None = None


@dataclass(frozen=True)
class Game:
    home: Team
    away: Team
    start: datetime
    time_known: bool
    state: str  # "live", "scheduled", "final", or "other" (postponed, canceled)
    detail: str  # E.g. "Q3 4:12", "Final/OT", or "Postponed"
    neutral: bool = False  # Played at a neutral site
    odds: Odds | None = None  # Only for games that haven't started
    event_id: str = ""  # ESPN's IDs, blank if missing
    competition_id: str = ""


# --- Reading ESPN's data ---


def fetch_scoreboard(league: str, day: date) -> dict:
    """Download one league's scoreboard for one day."""
    info = LEAGUES[league]
    query = {"dates": f"{day:%Y%m%d}", "limit": 500}
    if info.group:
        query["groups"] = info.group
    url = f"{BASE_URL}/{info.path}/scoreboard?{urlencode(query)}"
    with urlopen(url, timeout=TIMEOUT_SECONDS) as response:
        return json.load(response)


def fetch_closing_odds(league: str, event_id: str, competition_id: str) -> dict:
    """Request a game's odds from every sportsbook ESPN lists."""
    sport, _, name = LEAGUES[league].path.partition("/")
    url = (
        f"{CORE_URL}/{sport}/leagues/{name}/events/{event_id}"
        f"/competitions/{competition_id}/odds"
    )
    with urlopen(url, timeout=TIMEOUT_SECONDS) as response:
        return json.load(response)


def dig(data: object, *keys: str) -> object:
    """Return a nested dict value, or None if any level is missing."""
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def to_number(value: object) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_moneyline(odds: dict, side: str) -> str | None:
    """Return "home" or "away" moneyline odds, e.g. "+260"."""
    price = dig(odds, "moneyline", side, "close", "odds")
    if price is None:  # An older layout
        price = dig(odds, f"{side}TeamOdds", "moneyLine")
    if str(price).upper() == "EVEN":
        return "+100"
    number = to_number(price)  # Not a number while betting is off
    return f"{number:+.0f}" if number and abs(number) >= 100 else None


def parse_spread(odds: dict, away: Team, home: Team) -> str | None:
    """Return the favorite and its spread, e.g. "MIN -7".

    ESPN's own summary, "details", isn't used as it holds the moneyline in some
    sports.
    """
    line = to_number(dig(odds, "pointSpread", "home", "close", "line"))
    if line is None:
        line = to_number(odds.get("spread"))
    if line is None:
        return None
    if line == 0:
        return "PK"
    favorite = home if line < 0 else away
    return f"{favorite.abbreviation} {-abs(line):g}"


def parse_odds(entries: object, away: Team, home: Team) -> Odds | None:
    """Return the first sportsbook's odds that have anything to show."""
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        total = to_number(entry.get("overUnder"))
        odds = Odds(
            provider=str(dig(entry, "provider", "name") or "Sportsbook"),
            spread=parse_spread(entry, away, home),
            total=f"{total:g}" if total else None,
            away_moneyline=parse_moneyline(entry, "away"),
            home_moneyline=parse_moneyline(entry, "home"),
        )
        if odds.spread or odds.total or odds.away_moneyline or odds.home_moneyline:
            return odds
    return None


def parse_price(value: object) -> int | None:
    """Return American odds, given as a value or as {"american": value}."""
    if isinstance(value, dict):
        value = value.get("american", value.get("odds"))
    if str(value).strip().upper() == "EVEN":
        return 100
    number = to_number(value)
    if number is None or not 100 <= abs(number) <= MAX_ODDS or number % 1:
        return None
    return int(number)


def parse_line(value: object) -> float | None:
    """Return a spread or total, given as a value or as {"american": value}."""
    if isinstance(value, dict):
        value = value.get("american", value.get("line"))
    text = str(value).strip().casefold()
    if text in ("pk", "pick", "even"):
        return 0.0
    number = to_number(re.sub(r"^[ou](?=\d)", "", text))  # Totals may be "o45.5"
    return number if number is not None and math.isfinite(number) else None


def parse_closing_total(entry: dict) -> dict[str, float | int | None]:
    """Return the total with its odds, always taken from the same place."""
    close = entry.get("close")
    over, under = (dig(entry, "total", side, "close") for side in ("over", "under"))
    for total, over_odds, under_odds in (
        (dig(close, "total"), dig(close, "over"), dig(close, "under")),
        (entry.get("overUnder"), entry.get("overOdds"), entry.get("underOdds")),
        (dig(over, "line") or entry.get("overUnder"), over, under),
    ):
        line = parse_line(total)
        prices = parse_price(over_odds), parse_price(under_odds)
        if line and any(prices):
            return {"total": line, "over_odds": prices[0], "under_odds": prices[1]}
    return {}


def parse_closing_odds(data: object) -> ClosingOdds | None:
    """Return DraftKings' closing odds, or else the first sportsbook's that has any.

    ESPN lists in-play odds as a separate "DraftKings - Live Odds", never used here.
    """
    items = dig(data, "items")
    books = []
    for entry in items if isinstance(items, list) else []:
        name = str(dig(entry, "provider", "name") or "")
        if name and "live" not in name.casefold():
            books.append((name, entry))
    books.sort(key=lambda book: book[0].casefold() != "draftkings")

    for name, entry in books:
        home, away = (dig(entry, f"{side}TeamOdds", "close") for side in ("home", "away"))
        # Other sportsbooks' top-level odds may be from any time.
        dated = any(isinstance(c, dict) for c in (home, away, entry.get("close")))
        if name.casefold() != "draftkings" and not dated:
            continue
        values = {
            "home_moneyline": parse_price(dig(home, "moneyLine")),
            "away_moneyline": parse_price(dig(away, "moneyLine")),
            **parse_closing_total(entry),
        }
        spreads = [parse_line(dig(side, "pointSpread")) for side in (home, away)]
        # Each side's spread must mirror the other's, if both are listed.
        if None in spreads or sum(spreads) == 0:
            values |= {
                "home_spread": spreads[0],
                "away_spread": spreads[1],
                "home_spread_odds": parse_price(dig(home, "spread")),
                "away_spread_odds": parse_price(dig(away, "spread")),
            }
        if any(value is not None for value in values.values()):
            return ClosingOdds(name, **values)
    return None


def parse_game(event: dict, league: str) -> Game:
    """Convert an ESPN event; raises if it lacks the expected fields."""
    competition = event["competitions"][0]
    teams = {
        side["homeAway"]: Team(
            abbreviation=side["team"]["abbreviation"],
            location=side["team"].get("location", ""),
            nickname=side["team"].get("name", ""),
            display_name=side["team"]["displayName"],
            short_name=side["team"].get("shortDisplayName", ""),
            score=str(side.get("score", "")),  # Never mistake a missing score for 0
        )
        for side in competition["competitors"]
    }
    status = competition["status"]
    kind = status["type"]
    detail = kind["shortDetail"]
    if kind["state"] == "in":
        state = "live"
        info, period = LEAGUES[league], status.get("period", 0)
        if kind["name"] == "STATUS_IN_PROGRESS" and 1 <= period <= info.periods:
            detail = f"{info.period}{period} {status['displayClock']}"
    elif kind["name"].startswith("STATUS_FINAL"):
        state = "final"
    elif kind["name"] == "STATUS_SCHEDULED":
        state = "scheduled"
    else:
        state = "other"
    return Game(
        home=teams["home"],
        away=teams["away"],
        start=datetime.fromisoformat(event["date"]),
        time_known=competition.get("timeValid", True),
        state=state,
        detail=detail,
        neutral=competition.get("neutralSite", False),
        odds=parse_odds(competition.get("odds"), teams["away"], teams["home"])
        if state == "scheduled"
        else None,
        event_id=str(event.get("id", "")),
        competition_id=str(competition.get("id", "")),
    )


def parse_scoreboard(data: dict, league: str) -> list[Game]:
    """Return the scoreboard's games, skipping any that can't be read."""
    games = []
    for event in data["events"]:
        try:
            games.append(parse_game(event, league))
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            continue
    return games


# --- Matching bets to games ---


def supported_league(league: str, sport: str = "") -> str | None:
    """Return a league's key in LEAGUES, or None if it isn't supported."""
    name = re.sub(r"[^A-Z]", "", league.upper())
    if name == "NCAA":  # Ambiguous without the sport
        name += re.sub(r"[^A-Z]", "", sport.upper())
    name = LEAGUE_ALIASES.get(name, name)
    return name if name in LEAGUES else None


def league_key(bet: Bet) -> str | None:
    return supported_league(bet.league, bet.sport)


def normalize(name: str) -> str:
    """Lowercase, drop accents, and turn punctuation into single spaces."""
    decomposed = unicodedata.normalize("NFKD", name.casefold())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", plain.replace("'", "")).split())


def event_teams(event: str) -> tuple[str, str] | None:
    """Split an event such as "Celtics vs Knicks" into its two team names."""
    for separator in (r"\s*@\s*|\s+(?:vs?\.?|versus|at)\s+", r"\s+[-–—]\s+|\s*/\s*"):
        sides = re.split(separator, event.strip(), flags=re.IGNORECASE)
        if len(sides) == 2 and all(sides):
            return sides[0], sides[1]
    return None


def side_names(side: str) -> set[str]:
    """Return the names a side might mean, with and without extra detail.

    "#5 Duke (Game 2)" gives "5 duke game 2" and "duke".
    """
    bare = re.sub(r"\s*(\(.*|,.*|:.*|\s[-–—]\s.*)$", "", side)
    bare = re.sub(r"^\s*(?:#|no\.?\s*)?\d+\s+", "", bare, flags=re.IGNORECASE)
    names = {normalize(side), normalize(bare)} - {""}
    return names | {TEAM_ALIASES[name] for name in names if name in TEAM_ALIASES}


def is_team(side: str, team: Team, college: bool) -> bool:
    """Return whether one side of a bet's event names this team."""
    return any(names_team(name, team, college) for name in side_names(side))


def names_team(name: str, team: Team, college: bool) -> bool:
    """Return whether an already normalized name is this team's, and nothing more."""
    abbreviation = normalize(team.abbreviation)
    location, nickname = normalize(team.location), normalize(team.nickname)
    known = {
        abbreviation,
        location,
        nickname,
        normalize(team.display_name),
        normalize(team.short_name),
    } - {""}

    def is_abbreviation(text: str) -> bool:
        # Sources differ on length, e.g. NYK or NY, GSW or GS, LA or LAL.
        return 2 <= len(text) <= 3 and (
            abbreviation.startswith(text) or text.startswith(abbreviation)
        )

    if name in known:
        return True
    if college:  # Too many similar names for looser matching
        return False
    if is_abbreviation(name):
        return True
    prefix = name.removesuffix(f" {nickname}")  # "LA Lakers", "NY Yankees"
    return bool(nickname) and prefix != name and is_abbreviation(prefix)


def matching_games(event: str, games: Iterable[Game], college: bool) -> list[Game]:
    """Return every game between the two teams an event names.

    There are several for a doubleheader, and none if the names are ambiguous.
    """
    sides = event_teams(event)
    if sides is None:
        return []
    first, second = sides
    matches = [
        game
        for game in games
        if (is_team(first, game.home, college) and is_team(second, game.away, college))
        or (is_team(first, game.away, college) and is_team(second, game.home, college))
    ]
    pairings = {
        frozenset((game.home.display_name, game.away.display_name)) for game in matches
    }
    return matches if len(pairings) == 1 else []


def find_game(event: str, games: Iterable[Game], college: bool = False) -> Game | None:
    """Return the game an event names, or None if there's no match or it's ambiguous."""
    matches = matching_games(event, games, college)
    # A doubleheader: prefer the game in progress, then the next, then the last.
    for state in ("live", "scheduled", "final", "other"):
        found = sorted((g for g in matches if g.state == state), key=lambda g: g.start)
        if found:
            return found[-1] if state == "final" else found[0]
    return None


def matchup(game: Game, games: list[Game], college: bool = False) -> str | None:
    """Return a short event name that find_game matches back to this game's teams.

    Returns None if no name does, such as while the teams are undecided.
    """
    home, away = game.home, game.away
    short = "location" if college else "nickname"  # Colleges share nicknames
    for name in (short, "display_name", "abbreviation"):
        event = (
            f"{getattr(away, name)} {'vs' if game.neutral else '@'} {getattr(home, name)}"
        )
        found = find_game(event, games, college)
        # Compare teams, as find_game may choose the other game of a doubleheader.
        if found and {found.home.display_name, found.away.display_name} == {
            home.display_name,
            away.display_name,
        }:
            return event
    return None


# --- Describing games ---


def score_text(game: Game) -> str:
    """Return the score with the leading team first, e.g. "BOS 84–79"."""
    home, away = game.home, game.away
    if home.score == away.score:
        return f"{away.abbreviation}–{home.abbreviation} {away.score}–{home.score}"
    try:
        home_leads = int(home.score) > int(away.score)
    except ValueError:
        home_leads = True
    leader, trailer = (home, away) if home_leads else (away, home)
    return f"{leader.abbreviation} {leader.score}–{trailer.score}"


def start_text(game: Game, day: date) -> str:
    """Return the local start time, with the date if it isn't the bet's date."""
    if not game.time_known:
        return "Start time TBD"
    start = game.start.astimezone()
    clock = f"{start.hour % 12 or 12}:{start:%M} {'AM' if start.hour < 12 else 'PM'}"
    prefix = "" if start.date() == day else f"{start:%b} {start.day}, "
    return f"Starts {prefix}{clock}"


def describe_game(game: Game, day: date) -> dict[str, str]:
    """Return a game's state, pill text, and longer description."""
    matchup = f"{game.away.display_name} at {game.home.display_name}"
    match game.state:
        case "live":
            text = f"LIVE · {score_text(game)} ({game.detail})"
        case "final":
            text = f"{game.detail.upper()} · {score_text(game)}"
        case "scheduled":
            text = start_text(game, day)
        case _:
            text = game.detail
    if game.state in ("live", "final"):
        matchup = (
            f"{game.away.display_name} {game.away.score}"
            f" at {game.home.display_name} {game.home.score}"
        )
    return {"state": game.state, "text": text, "title": matchup}


def describe_odds(game: Game) -> dict[str, str | None] | None:
    """Return a game's odds with a summary such as "Spread MIN -7 · Total 41.5"."""
    if (odds := game.odds) is None:
        return None
    moneylines = [
        f"{team.abbreviation} {price}"
        for team, price in (
            (game.away, odds.away_moneyline),
            (game.home, odds.home_moneyline),
        )
        if price
    ]
    parts = [
        odds.spread and f"Spread {odds.spread}",
        odds.total and f"Total {odds.total}",
        moneylines and f"ML {' / '.join(moneylines)}",
    ]
    return asdict(odds) | {"text": " · ".join(part for part in parts if part)}


@dataclass(frozen=True)
class Found:
    """The game a pending bet is on, for showing scores and for grading."""

    game: Game | None = None
    problem: str | None = None  # Why the bet can't be graded from this game


class LiveScores:
    """Looks up scores, remembering each league and date for a short time."""

    def __init__(
        self,
        fetch: Callable[[str, date], dict] = fetch_scoreboard,
        clock: Callable[[], float] = time.monotonic,
        fetch_closing: Callable[[str, str, str], dict] = fetch_closing_odds,
    ) -> None:
        self._fetch = fetch
        self._fetch_closing = fetch_closing
        self._clock = clock
        self._cache: dict[tuple[str, date], tuple[float, list[Game]]] = {}
        self._closing: dict[tuple[str, str, str], tuple[float, ClosingOdds | None]] = {}
        self._lock = threading.Lock()  # Flask serves requests on several threads

    def games(self, league: str, day: date) -> list[Game]:
        """Return a day's games, or an empty list if they can't be fetched."""
        return self._load(league, day) or []

    def _load(
        self, league: str, day: date, refresh: bool = False
    ) -> list[Game] | None:
        """Return a day's games, or None if they can't be fetched.

        To refresh is to fetch them again unless that was only just done.
        """
        key = (league, day)
        cached = None
        with self._lock:
            if key in self._cache:
                expires, games = self._cache[key]
                left = expires - self._clock()
                if left > (CACHE_SECONDS - REFRESH_SECONDS if refresh else 0):
                    return games
                cached = games if left > 0 else None
        try:
            games = parse_scoreboard(self._fetch(league, day), league)
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            return cached  # Failures aren't cached, so the next request tries again
        with self._lock:
            now = self._clock()
            self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
            self._cache[key] = (now + CACHE_SECONDS, games)
        return games

    def closing_odds(
        self, games: Iterable[tuple[str, Game]]
    ) -> dict[Game, ClosingOdds | None]:
        """Return the closing odds, if known, for games given with their league."""
        games = list(dict.fromkeys(games))
        if not games:
            return {}
        with ThreadPoolExecutor(max_workers=8) as pool:
            odds = pool.map(lambda item: self._load_closing(*item), games)
            return {game: found for (_, game), found in zip(games, odds)}

    def _load_closing(self, league: str, game: Game) -> ClosingOdds | None:
        key = (league, game.event_id, game.competition_id)
        if game.state not in ("live", "final") or not (
            re.fullmatch("[0-9]+", key[1]) and re.fullmatch("[0-9]+", key[2])
        ):
            return None
        with self._lock:
            expires, odds = self._closing.get(key, (0.0, None))
            if key in self._closing and self._clock() < expires:
                return odds
        try:
            odds = parse_closing_odds(self._fetch_closing(*key))
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            return None  # Not cached, so the next request tries again
        settled = game.state == "final" and odds is not None
        with self._lock:
            now = self._clock()
            self._closing = {k: v for k, v in self._closing.items() if v[0] > now}
            lifetime = CLOSING_CACHE_SECONDS if settled else CLOSING_RETRY_SECONDS
            self._closing[key] = (now + lifetime, odds)
        return odds

    def suggestions(self, league: str, day: date) -> list[dict]:
        """Return a day's games to choose from: live, then upcoming, then finished.

        Upcoming games also have "odds" when ESPN lists them.
        """
        games = self.games(league, day)
        order = ("live", "scheduled", "final", "other")
        choices = []
        for game in sorted(games, key=lambda g: (order.index(g.state), g.start)):
            if event := matchup(game, games, LEAGUES[league].college):
                description = describe_game(game, day)
                choices.append(
                    {
                        "matchup": event,
                        "away": game.away.display_name,
                        "home": game.home.display_name,
                        "start": game.start.isoformat(),
                        "state": game.state,
                        "status": description["text"],
                    }
                )
                if odds := describe_odds(game):
                    choices[-1]["odds"] = odds
        return choices

    def for_bets(self, bets: Iterable[Bet]) -> dict[int, dict[str, str]]:
        """Return a description of the game for each pending bet that matches one."""
        bets = list(bets)
        return self.describe(bets, self.find(bets))

    @staticmethod
    def describe(
        bets: Iterable[Bet], found: dict[int, Found]
    ) -> dict[int, dict[str, str]]:
        return {
            bet.id: describe_game(found[bet.id].game, bet.timestamp.date())
            for bet in bets
            if bet.id in found and found[bet.id].game
        }

    def find(
        self, bets: Iterable[Bet], *, refresh: bool = False, settled: bool = False
    ) -> dict[int, Found]:
        """Look up the game for every pending bet, and settled ones if asked.

        Asking for settled bets also double-checks bets on games in progress, as
        only pending bets are shown to the user before anything is saved.
        """
        found = {}
        keys = {}
        for bet in bets:
            if bet.result != Result.PENDING and not settled:
                continue
            if (league := league_key(bet)) is None:
                found[bet.id] = Found(problem="league not supported")
            elif event_teams(bet.event) is None:
                found[bet.id] = Found(problem="event doesn't name two teams")
            else:
                keys[bet.id] = (bet, (league, bet.timestamp.date()))

        boards = self._load_all((key for _, key in keys.values()), refresh)
        late = {}  # Bets logged after their game started
        for bet_id, (bet, (league, day)) in keys.items():
            if (games := boards[league, day]) is None:
                found[bet_id] = Found(problem="scores unavailable")
                continue
            college = LEAGUES[league].college
            matches = matching_games(bet.event, games, college)
            game = find_game(bet.event, games, college)
            problem = None
            if game is None:
                problem = "no matching game on the bet's date"
            elif len(matches) > 1:
                problem = "teams played more than once that day"
            elif bet.timestamp > game.start and (
                game.state == "final" or (settled and game.state == "live")
            ):
                late[bet_id] = (league, day + timedelta(days=1))
            found[bet_id] = Found(game, problem)

        # Such a bet may really be on the same teams' game the next day.
        boards = self._load_all(late.values())
        for bet_id, (league, day) in late.items():
            game = found[bet_id].game
            if (games := boards[league, day]) is None:
                found[bet_id] = Found(game, "scores unavailable")
                continue
            bet = keys[bet_id][0]
            matches = matching_games(bet.event, games, LEAGUES[league].college)
            if any(match.start != game.start for match in matches):
                problem = "logged after the game began, and the teams met again next day"
                found[bet_id] = Found(game, problem)
        return found

    def _load_all(
        self, keys: Iterable[tuple[str, date]], refresh: bool = False
    ) -> dict[tuple[str, date], list[Game] | None]:
        """Load several scoreboards at once."""
        keys = list(set(keys))
        if not keys:
            return {}
        with ThreadPoolExecutor(max_workers=8) as pool:
            return dict(zip(keys, pool.map(lambda key: self._load(*key, refresh), keys)))
