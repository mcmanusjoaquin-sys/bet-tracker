"""Local web UI built with Flask."""

import secrets
import sqlite3
from collections.abc import Iterable, Mapping
from datetime import datetime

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
from bet_tracker.models import (
    Bet,
    Result,
    now,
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


# Field name -> (label used in error messages, parser)
BET_FIELDS = {
    "sport": ("Sport", parse_text),
    "league": ("League", parse_text),
    "event": ("Event", parse_text),
    "pick": ("Pick", parse_text),
    "book": ("Book", parse_text),
    "line": ("Line", parse_text),
    "american_odds": ("Odds", parse_odds),
    "stake": ("Stake", parse_stake),
    "timestamp": ("Timestamp", lambda v: parse_timestamp(v) if v.strip() else now()),
    "result": ("Result", lambda v: parse_result(v or Result.PENDING)),
}


def picker_time(bet: Bet) -> datetime:
    """Return the bet's time as a date picker holds it: to the second, no offset."""
    return bet.timestamp.replace(tzinfo=None, microsecond=0)


def edit_fields(current: Bet) -> dict:
    """Return BET_FIELDS adjusted for editing: no blank defaults, plus closing odds."""

    def parse_edited_timestamp(value: str) -> datetime:
        timestamp = parse_timestamp(parse_text(value))
        # The picker drops the UTC offset, so keep the original time if unchanged.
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
        "american_odds": f"{bet.american_odds:+d}",
        "timestamp": picker_time(bet).isoformat(),
        "closing_odds": "" if closing is None else f"{closing:+d}",
    }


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
            values[name] = parse(form.get(name, ""))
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


def create_app(repository: BetRepository) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secrets.token_hex(),  # Signs one-time flash messages only
        # Stops other websites reaching the server through DNS rebinding.
        TRUSTED_HOSTS=["127.0.0.1", "localhost"],
    )
    app.jinja_env.filters.update(
        percent=format_percent, money=format_profit, clv=clv, profit=profit
    )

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
        return Response(to_csv(bets), mimetype="text/csv", headers=headers)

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
            books=distinct(bet.book for bet in all_bets),
            results=list(Result),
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
