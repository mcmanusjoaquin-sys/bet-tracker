"""Local web UI built with Flask."""

import secrets
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import asdict
from datetime import date, datetime

from flask import (
    Flask,
    Response,
    abort,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)

from bet_tracker.csv_export import to_csv
from bet_tracker.formatting import format_percent, format_profit
from bet_tracker.grader import Closing, auto_settle, find_closing, suggestions
from bet_tracker.live_scores import LEAGUES, LiveScores, supported_league
from bet_tracker.models import (
    Bet,
    BetType,
    Result,
    default_line,
    now,
    parse_bet_type,
    parse_closing_odds,
    parse_odds,
    parse_stake,
    parse_text,
    parse_timestamp,
)
from bet_tracker.repository import BetRepository
from bet_tracker.stats import clv, filter_bets, profit, summarize


def parse_result(value: str) -> Result:
    try:
        return Result(value)
    except ValueError:
        raise ValueError("must be pending, won, lost, or push") from None


# Sent by the add form's sport and league menus when their text field applies
OTHER = "__other__"

# Suggested until there are bets to take sportsbooks from
DEFAULT_BOOKS = ["DraftKings", "FanDuel", "BetMGM", "Caesars", "bet365", "Fanatics"]


def as_date(value: str) -> date | None:
    """Return the date if the value has no time part, otherwise None."""
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def parse_new_timestamp(value: str) -> datetime:
    """Parse a new bet's date or full timestamp.

    Blank or today's date means now, which keeps today's bets in the order they
    were added. Any other date on its own means midnight.
    """
    if not value.strip() or as_date(value) == date.today():
        return now()
    return parse_timestamp(value)


# Field name -> (label used in error messages, parser)
BET_FIELDS = {
    "bet_type": ("Bet type", parse_bet_type),
    "sport": ("Sport", parse_text),
    "league": ("League", parse_text),
    "event": ("Event", parse_text),
    "pick": ("Pick", parse_text),
    "book": ("Book", parse_text),
    "line": ("Line", parse_text),
    "american_odds": ("Odds", parse_odds),
    "stake": ("Stake", parse_stake),
    "timestamp": ("Timestamp", parse_new_timestamp),
    "result": ("Result", lambda v: parse_result(v or Result.PENDING)),
}


def picker_time(bet: Bet) -> datetime:
    """Return the bet's time as the edit form holds it: to the second, no offset."""
    return bet.timestamp.replace(tzinfo=None, microsecond=0)


def edit_fields(current: Bet) -> dict:
    """Return BET_FIELDS adjusted for editing: no blank defaults, plus closing odds."""

    def parse_edited_timestamp(value: str) -> datetime:
        if as_date(value) == current.timestamp.date():
            return current.timestamp
        timestamp = parse_timestamp(parse_text(value))
        # The form drops the UTC offset, so keep the original time if unchanged.
        if timestamp == parse_timestamp(picker_time(current)):
            return current.timestamp
        return timestamp

    return BET_FIELDS | {
        "timestamp": ("Timestamp", parse_edited_timestamp),
        "result": ("Result", parse_result),
        "closing_odds": ("Closing odds", parse_closing_odds),
    }


def edit_form_values(bet: Bet) -> dict[str, str]:
    """Return the values that prefill the edit form."""
    closing = bet.closing_odds
    return {
        **{name: str(getattr(bet, name)) for name in BET_FIELDS},
        "bet_type": bet.bet_type or "",
        "american_odds": f"{bet.american_odds:+d}",
        "timestamp": picker_time(bet).isoformat(),
        "date": bet.timestamp.date().isoformat(),
        "closing_odds": "" if closing is None else f"{closing:+d}",
    }


def submitted_timestamp(form: Mapping[str, str]) -> str:
    """Return the timestamp to parse, applying the edit form's date field if sent.

    That form shows only the date and carries the time in a hidden field, so that
    changing the date keeps the time.
    """
    timestamp = form.get("timestamp", "")
    if "date" not in form:
        return timestamp
    day = form["date"].strip()
    _, separator, time = timestamp.partition("T")
    return f"{day}{separator}{time}" if day else ""


def parse_bet_form(
    form: Mapping[str, str], current: Bet | None = None
) -> tuple[Bet | None, dict[str, str]]:
    """Return the bet, or None along with an error message per invalid field.

    Pass the current bet when editing one.
    """
    values, errors = {}, {}
    if current:
        values = {"id": current.id, "archived": current.archived}
    fields = edit_fields(current) if current else BET_FIELDS
    for name, (label, parse) in fields.items():
        try:
            value = form.get(name, "")
            if name == "timestamp":
                value = submitted_timestamp(form)
            elif name in ("sport", "league") and value == OTHER:
                value = form.get(f"{name}_other", "")
            elif name == "bet_type" and current and name not in form:
                value = current.bet_type
            elif name == "line":
                value = default_line(value, values.get("bet_type"))
            values[name] = parse(value)
        except ValueError as exc:
            errors[name] = f"{label} {exc}."
    return (None if errors else Bet(**values)), errors


def parse_settle_form(
    form: Mapping[str, str], bet: Bet
) -> tuple[Result, int | None]:
    """Validate a row's result and closing odds, raising ValueError if invalid."""
    try:
        result = parse_result(form.get("result", ""))
        if result == Result.PENDING != bet.result:
            raise ValueError
    except ValueError:
        raise ValueError("Result must be won, lost, or push.") from None
    try:
        return result, parse_closing_odds(form.get("closing_odds", ""))
    except ValueError as exc:
        raise ValueError(f"Closing odds {exc}.") from None


def distinct(values: Iterable[str]) -> list[str]:
    """Return sorted values, treating those that differ only by case as one."""
    return sorted({value.casefold(): value for value in values}.values(), key=str.casefold)


def sport_menu(bets: Iterable[Bet]) -> dict[str, list[str]]:
    """Return leagues by sport: the supported ones, then others already used."""
    menu: dict[str, list[str]] = {}

    def add(sport: str, league: str) -> None:
        known = {name.casefold(): name for name in menu}
        leagues = menu.setdefault(known.get(sport.casefold(), sport), [])
        if league.casefold() not in map(str.casefold, leagues):
            leagues.append(league)

    for league, info in LEAGUES.items():
        add(info.sport, league)
    for bet in bets:
        add(bet.sport, bet.league)
    return menu


# The "show" filter's options -> filter_bets' archived argument
SHOW_OPTIONS = {"active": False, "archived": True, "all": None}


def active_filters() -> dict[str, str]:
    """Return the filters set in the query string, leaving out defaults."""
    filters = {
        name: value
        for name in ("sport", "book", "result", "show")
        if (value := request.args.get(name, "").strip())
    }
    if filters.get("result") not in list(Result):
        filters.pop("result", None)
    if filters.get("show") not in ("archived", "all"):
        filters.pop("show", None)
    return filters


def apply_filters(bets: Iterable[Bet], filters: Mapping[str, str]) -> list[Bet]:
    return filter_bets(
        bets,
        sport=filters.get("sport"),
        book=filters.get("book"),
        result=Result(filters["result"]) if "result" in filters else None,
        archived=SHOW_OPTIONS[filters.get("show", "active")],
    )


def create_app(
    repository: BetRepository, live_scores: LiveScores | None = None
) -> Flask:
    live_scores = live_scores or LiveScores()
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secrets.token_hex(),  # Signs one-time flash messages only
        # Stops other websites reaching the server through DNS rebinding.
        TRUSTED_HOSTS=["127.0.0.1", "localhost"],
    )
    app.jinja_env.filters.update(
        percent=format_percent, money=format_profit, clv=clv, profit=profit
    )

    app.jinja_env.globals["bet_types"] = list(BetType)

    def dashboard(status: int = 200, **context) -> tuple[str, int]:
        filters = active_filters()
        all_bets = repository.list_all()
        bets = apply_filters(all_bets, filters)
        page = render_template(
            "index.html",
            bets=bets[::-1],
            bet_count=len(all_bets),
            summary=summarize(bets),
            filters=filters,
            sports=distinct(bet.sport for bet in all_bets),
            books=distinct(bet.book for bet in all_bets),
            results=list(Result),
            show_options=list(SHOW_OPTIONS),
            sport_menu=sport_menu(all_bets),
            supported_league=supported_league,
            other=OTHER,
            book_suggestions=repository.distinct_books() or DEFAULT_BOOKS,
            today=date.today().isoformat(),
            **{"form": {}, "errors": {}, "row_error": None} | context,
        )
        return page, status

    def get_or_404(bet_id: int) -> Bet:
        return repository.get(bet_id) or abort(404)

    @app.before_request
    def reject_cross_site_posts() -> None:
        """Stop other websites from submitting forms to this server."""
        origin = request.headers.get("Origin")
        if request.method == "POST" and origin is not None:
            if origin != request.host_url.rstrip("/"):
                abort(403)

    @app.errorhandler(sqlite3.Error)
    def database_error(exc: sqlite3.Error) -> tuple[str, int]:
        return render_template("error.html", message=f"Database error: {exc}"), 500

    @app.get("/")
    def index():
        return dashboard()

    @app.get("/bets.csv")
    def export_csv():
        bets = apply_filters(repository.list_all(), active_filters())
        headers = {"Content-Disposition": 'attachment; filename="bets.csv"'}
        return Response(to_csv(bets, bet_type=True), mimetype="text/csv", headers=headers)

    @app.get("/api/live-scores")
    def live_scores_api():
        """Return scores by bet ID for the pending bets matching the filters.

        Finished games also have a suggested "grade" when the bet is clear. This
        only suggests: nothing is settled until the user confirms it. Bets without
        closing odds have "closing" if the game has started and they are known.
        With refresh=1, scores are fetched again rather than taken from the cache.
        """
        bets = apply_filters(repository.list_all(), active_filters())
        refresh = request.args.get("refresh") == "1"
        found = live_scores.find(bets, refresh=refresh)
        scores = live_scores.describe(bets, found)
        for bet_id, grade in suggestions(bets, found).items():
            scores[bet_id]["grade"] = {"result": grade.result, "reason": grade.reason}
        for bet_id, closing in find_closing(bets, found, live_scores).items():
            if isinstance(closing, Closing) and bet_id in scores:
                scores[bet_id]["closing"] = asdict(closing)
        return {"scores": scores}

    @app.get("/api/games")
    def games_api():
        """Return a league's games on a date, for the add form to suggest."""
        league = supported_league(request.args.get("league", ""))
        day = as_date(request.args.get("date", ""))
        if league is None:
            return {"games": [], "error": "Unsupported league."}, 400
        if day is None:
            return {"games": [], "error": "Date must be YYYY-MM-DD."}, 400
        return {"games": live_scores.suggestions(league, day)}

    @app.post("/bets")
    def add_bet():
        bet, errors = parse_bet_form(request.form)
        if bet is None:
            return dashboard(400, form=request.form, errors=errors)
        flash(f"Saved bet #{repository.add(bet)}.")
        # Drop any filters so that the new bet is visible.
        return redirect(url_for("index"), 303)

    @app.post("/bets/<int:bet_id>/settle")
    def settle_bet(bet_id: int):
        bet = get_or_404(bet_id)
        try:
            result, closing_odds = parse_settle_form(request.form, bet)
        except ValueError as exc:
            row_error = {"id": bet_id, "message": str(exc), "form": request.form}
            return dashboard(400, row_error=row_error)
        # The row shows the saved closing odds, so a blank field means remove them.
        bet = repository.settle(bet_id, result, closing_odds, keep_closing_odds=False)
        flash(f"Updated bet #{bet.id}: {bet.result.value}.")
        return redirect(url_for("index", **active_filters()), 303)

    @app.post("/bets/<int:bet_id>/confirm-grade")
    def confirm_grade(bet_id: int):
        """Settle a bet with its suggested grade, worked out again here."""
        bet = get_or_404(bet_id)
        try:
            expected = parse_result(request.form.get("result", ""))
        except ValueError:
            abort(400)
        if bet.result != Result.PENDING:
            flash(f"Bet #{bet_id} was already settled: {bet.result.value}.")
        else:
            outcome = auto_settle(repository, live_scores, [bet], expected=expected)
            for _, grade in outcome.settled:
                message = f"Settled bet #{bet_id}: {grade.result.value}. {grade.reason}."
                if closing := outcome.closing.get(bet_id):
                    message += (
                        f" Saved {closing}."
                        if closing.odds
                        else f" {closing}, so no closing odds were saved."
                    )
                flash(message)
            for _, reason in outcome.skipped:
                flash(f"Bet #{bet_id} was not settled: {reason}.")
        return redirect(url_for("index", **active_filters()), 303)

    @app.post("/bets/auto-settle")
    def auto_settle_bets():
        """Settle every clearly gradable, finished bet matching the filters."""
        bets = apply_filters(repository.list_all(), active_filters())
        outcome = auto_settle(repository, live_scores, bets)
        settled, skipped = len(outcome.settled), len(outcome.skipped)
        message = f"Auto-settled {settled} {'bet' if settled == 1 else 'bets'}"
        message += f" ({outcome.results()})" if settled else ""
        if count := outcome.closing_count():
            message += f", {count} with closing odds from ESPN"
        message += f". Skipped {skipped}"
        message += f" ({outcome.reasons()})" if skipped else ""
        flash(f"{message}.")
        return redirect(url_for("index", **active_filters()), 303)

    @app.route("/bets/<int:bet_id>/edit", methods=["GET", "POST"])
    def edit_bet(bet_id: int):
        current = get_or_404(bet_id)
        form, errors = edit_form_values(current), {}
        if request.method == "POST":
            form = request.form
            bet, errors = parse_bet_form(form, current)
            if bet is not None:
                if not repository.update_bet(bet):
                    abort(404)
                flash(f"Updated bet #{bet_id}.")
                return redirect(url_for("index", **active_filters()), 303)
        all_bets = repository.list_all()
        page = render_template(
            "edit.html",
            bet=current,
            form=form,
            errors=errors,
            filters=active_filters(),
            sports=distinct(bet.sport for bet in all_bets),
            book_suggestions=repository.distinct_books() or DEFAULT_BOOKS,
            results=list(Result),
            leagues=list(LEAGUES),
        )
        return page, 400 if errors else 200

    @app.post("/bets/<int:bet_id>/archive", defaults={"archived": True})
    @app.post("/bets/<int:bet_id>/unarchive", defaults={"archived": False})
    def set_archived(bet_id: int, archived: bool):
        if not repository.set_archived(bet_id, archived):
            abort(404)
        flash(f"{'Archived' if archived else 'Unarchived'} bet #{bet_id}.")
        return redirect(url_for("index", **active_filters()), 303)

    @app.post("/bets/<int:bet_id>/delete")
    def delete_bet(bet_id: int):
        if not repository.delete_bet(bet_id):
            abort(404)
        flash(f"Deleted bet #{bet_id}.")
        return redirect(url_for("index", **active_filters()), 303)

    return app
