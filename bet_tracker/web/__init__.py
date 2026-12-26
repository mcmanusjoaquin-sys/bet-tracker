"""Local web UI built with Flask."""

import secrets
import sqlite3
from collections.abc import Iterable, Mapping

from flask import Flask, abort, flash, redirect, render_template, request, url_for

from bet_tracker.formatting import format_percent, format_profit
from bet_tracker.models import (
    Bet,
    Result,
    now,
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


def parse_bet_form(form: Mapping[str, str]) -> tuple[Bet | None, dict[str, str]]:
    """Return the bet, or None along with an error message per invalid field."""
    values, errors = {}, {}
    for name, (label, parse) in BET_FIELDS.items():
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
    odds = form.get("closing_odds", "").strip()
    try:
        return result, parse_odds(odds) if odds else None
    except ValueError as exc:
        raise ValueError(f"Closing odds {exc}.") from None


def distinct(values: Iterable[str]) -> list[str]:
    """Return sorted values, treating those that differ only by case as one."""
    return sorted({value.casefold(): value for value in values}.values(), key=str.casefold)


def active_filters() -> dict[str, str]:
    """Return the filters set in the query string."""
    filters = {
        name: value
        for name in ("sport", "book", "result")
        if (value := request.args.get(name, "").strip())
    }
    if filters.get("result") not in list(Result):
        filters.pop("result", None)
    return filters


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
        bets = filter_bets(
            all_bets,
            sport=filters.get("sport"),
            book=filters.get("book"),
            result=Result(filters["result"]) if "result" in filters else None,
        )
        page = render_template(
            "index.html",
            bets=bets[::-1],
            bet_count=len(all_bets),
            summary=summarize(bets),
            filters=filters,
            sports=distinct(bet.sport for bet in all_bets),
            books=distinct(bet.book for bet in all_bets),
            results=list(Result),
            **{"form": {}, "errors": {}, "row_error": None} | context,
        )
        return page, status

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
        bet = repository.get(bet_id)
        if bet is None:
            abort(404)
        try:
            result, closing_odds = parse_settle_form(request.form, bet)
        except ValueError as exc:
            row_error = {"id": bet_id, "message": str(exc), "form": request.form}
            return dashboard(400, row_error=row_error)
        # The row shows the saved closing odds, so a blank field means remove them.
        bet = repository.settle(bet_id, result, closing_odds, keep_closing_odds=False)
        flash(f"Updated bet #{bet.id}: {bet.result.value}.")
        return redirect(url_for("index", **active_filters()), 303)

    return app
