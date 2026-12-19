"""Serve the pages over HTTP, so a phone can read them.

The advice and dashboard pages read saved data. The two POST routes append
manual lock answers and weekly result confirmations.

**It never touches the filesystem**, which is the point of writing this rather
than reaching for `python -m http.server`. Pointed at this project's directory
that would publish `data/lockin.db` — the whole season, 27MB — plus `snapshots/`
and the source, with directory listing on. A server that cannot open a file
cannot be talked into opening the wrong one, so this one holds no document root
and has no path handling to get wrong.

**Rendered per request, not served from disk.** `lockin.advice` is a reader: two
SQL queries and some string formatting, no Monte Carlo. Regenerating on every
request is therefore free, and it removes the failure this whole area keeps
producing — a page that is quietly older than the data behind it. The cron still
writes `advice.html` for anyone who wants a file, but the served copy cannot go
stale relative to the last digest.

Pages render on a read-only connection. Writers validate the submitted
form against this roster's database and never create tables.

The ledger exists because Sleeper's matchup poll cannot show a lock, so the
manager's own answer is the only record of what is banked, and the page is where
he answers.

**On exposure.** The default binds all interfaces, because "reachable from my
phone" is the entire reason this exists and a loopback default would be a
command that does nothing. That means the LAN, and it means Tailscale if the
interface is up — which is the intended way to reach it from outside the house.
It also means anyone who can route to the host can read your lineup, and record
a lock answer or weekly score. There is no authentication here and adding
a password field would only imply more safety than it delivers; the right
boundary is the network, so do not port-forward it. What the write route does
check is what a hostile *page* could exploit from your own phone's browser: a
form posted from another site is refused by its Origin, and the body is small,
form-encoded, and validated against the database before anything is written. The
command prints what it is reachable on, every time, rather than leaving that to
be discovered.
"""

from __future__ import annotations

import html
import json
import socket
from collections.abc import Callable
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from lockin import advice as advice_mod
from lockin import clock, results
from lockin import dashboard as dashboard_mod
from lockin import ledger as ledger_mod
from lockin.decision_state import table_exists
from lockin.store.db import connect, connect_readonly, now_iso

PORT = 8080

NOT_FOUND = """<!doctype html>
<meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Lock-in</title>
<style>body{font:16px/1.5 -apple-system,system-ui,sans-serif;max-width:34rem;
margin:3rem auto;padding:0 1rem;color-scheme:light dark}a{display:block;margin:.4rem 0}</style>
<h1>Lock-in</h1>
<p>Two pages:</p>
<a href="/">What to do &mdash; tonight's calls and standing rules</a>
<a href="/dashboard">Who decided well &mdash; last season</a>
"""


@dataclass(frozen=True, slots=True)
class Sources:
    """Where each page reads from. Two databases, on purpose.

    Seasons cannot share a database — `weekly_matchups` has no season column, so
    the newer one silently hides the older (day-one.md step 2). But manager
    scorecards are *retrospective*: they describe a season that has finished, so
    in-season the only ones worth showing come from last year's database while
    tonight's advice comes from this year's.

    Without this the served dashboard reads "No scorecards yet" for an entire
    season, which is true and useless.
    """

    advice_db: Path
    dashboard_db: Path
    roster_id: int
    season: str | None = None
    """Whose calendar says when a week is over. Without it no answer is taken."""
    today: Callable[[], str] = clock.today_iso
    """Today's date in the schedule's timezone; a test pins it."""
    ledger: bool = True


def _advice_page(src: Sources) -> str:
    conn = connect_readonly(src.advice_db)
    try:
        report = advice_mod.latest_run(conn, src.roster_id)
        today = src.today()
        week = ledger_mod.current_week(conn, src.season, today)
        live_page = report is not None and not report.retrospective and week == report.week
        options = (
            ledger_mod.reportable_games(conn, src.season, src.roster_id, week, today, now_iso())
            if live_page
            else ()
        )
        if live_page and report.decision_state and not report.outdated:
            state = report.decision_state
            # Returning to a starting slot cannot restore a forfeited score.
            for status in state.statuses:
                if conn.execute(
                    """SELECT 1 FROM weekly_matchup_teams t
                    WHERE t.week=? AND t.roster_id=? AND t.poll_complete=1 AND t.observed_at>=?
                    AND NOT EXISTS (
                        SELECT 1 FROM weekly_matchups m
                        WHERE m.week=t.week AND m.roster_id=t.roster_id
                        AND m.observed_at=t.observed_at AND m.sleeper_id=? AND m.is_starter=1
                    ) LIMIT 1""",
                    (week, src.roster_id, state.read_at, status.sleeper_id),
                ).fetchone():
                    report = replace(report, outdated=True)
                    break
        page = advice_mod.render(
            report,
            interactive=live_page,
            ledger_enabled=src.ledger,
            today=today,
            report_options=options,
            confirm_starts=table_exists(conn, "start_confirmations"),
        )
        if report and not report.retrospective:
            page += results.forms(conn, src.season, src.roster_id, src.today())
            if not report.outdated and report.as_of == src.today():
                page += preview(conn, report.run_id)
        return page
    finally:
        conn.close()


def preview(conn, run_id):
    """Only opt-in shadow runs have a preview. Never attach ledger buttons."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='strategy_experiments'").fetchone():
        return ""
    try:
        record = {
            key: json.loads(value)
            for key, value in conn.execute(
                "SELECT experiment,payload FROM strategy_experiments WHERE run_id=?", (run_id,)
            )
        }
        if "strategy" not in record:
            return ""
        from lockin.strategy import render

        return (
            "<details><summary>Research preview · excluded from live advice</summary>"
            '<pre style="white-space:pre-wrap">' + html.escape(render(record)) + "</pre></details>"
        )
    except Exception:
        return "<p>Research preview unavailable.</p>"


MAX_BODY = 1024
"""Bytes. Four short form fields; anything bigger is not from the page."""

FIELDS = ("run_id", "sleeper_id", "game_day", "decision")


class Refused(Exception):
    """A request the ledger route will not act on, with the status to send."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def same_origin(headers, host: str | None) -> bool:
    """Whether a POST came from a page this server served.

    Browsers send `Origin` on a form POST, and `Sec-Fetch-Site` where they
    support it. A form on another site, opened in the same phone browser that
    can reach this host, sends its own origin and is refused. With neither
    header (a script, not a browser) the `Referer` must match instead.
    """
    if not host:
        return False
    site = headers.get("Sec-Fetch-Site")
    if site is not None and site not in ("same-origin", "none"):
        return False
    origin = headers.get("Origin") or headers.get("Referer")
    if not origin or origin == "null":
        return False
    return urlsplit(origin).netloc == host


def parse_answer(body: bytes) -> dict[str, str]:
    try:
        form = parse_qs(body.decode("ascii"), keep_blank_values=True, strict_parsing=True)
    except (UnicodeDecodeError, ValueError) as exc:
        raise Refused(400, "malformed form") from exc
    if set(form) != set(FIELDS) or any(len(v) != 1 for v in form.values()):
        raise Refused(400, "expected exactly run_id, sleeper_id, game_day and decision")
    out = {k: v[0] for k, v in form.items()}
    if out["decision"] not in ledger_mod.DECISIONS:
        raise Refused(400, "decision must be LOCK, PASS or UNDO")
    if not out["game_day"].isdigit():
        raise Refused(400, "game_day must be a day number")
    return out


def record_result(src, body):
    try:
        form = parse_qs(body.decode("ascii"), keep_blank_values=True, strict_parsing=True)
        form.setdefault("notes", [""])
        keys = {"week", "mine", "theirs", "notes"}
        if set(form) not in (keys, keys | {"override"}) or any(len(x) != 1 for x in form.values()):
            raise ValueError
        if "override" in form and form["override"] != ["1"]:
            raise ValueError
        conn = connect(src.advice_db, create=False)
        try:
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='weekly_results'"
            ).fetchone():
                raise Refused(503, "run lockin digest first")
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                results.append(
                    conn,
                    src.season,
                    src.roster_id,
                    src.today(),
                    int(form["week"][0]),
                    float(form["mine"][0]),
                    float(form["theirs"][0]),
                    "override" in form,
                    form["notes"][0],
                )
        finally:
            conn.close()
    except ValueError as exc:
        raise Refused(400, "invalid result or week") from exc


def record_game_report(src: Sources, body: bytes) -> None:
    try:
        form = parse_qs(body.decode("ascii"), keep_blank_values=True, strict_parsing=True)
        if set(form) != {"week", "sleeper_id", "game_day", "receipt", "decision", "confirm"}:
            raise ValueError
        if any(len(v) != 1 for v in form.values()):
            raise ValueError
        fields = {k: v[0] for k, v in form.items()}
        action = fields["decision"]
        if (
            fields["confirm"] != "1"
            or action not in ("LOCK", "CORRECT", "UNDO", "STARTED", "BENCHED")
            or not fields["week"].isascii()
            or not fields["week"].isdigit()
            or not fields["game_day"].isascii()
            or not fields["game_day"].isdigit()
            or not 0 < len(fields["sleeper_id"]) <= 64
            or len(fields["receipt"]) != 24
        ):
            raise ValueError
        week, day = int(fields["week"]), int(fields["game_day"])
        if not (1 <= week <= 25 and 1 <= day <= 3652059):
            raise ValueError
    except ValueError as exc:
        raise Refused(400, "expected one confirmed game and a valid operation") from exc
    conn = connect(src.advice_db, create=False)
    try:
        if not ledger_mod.has_table(conn) or (
            action in ("STARTED", "BENCHED") and not table_exists(conn, "start_confirmations")
        ):
            raise Refused(503, "run lockin digest once to apply the schema")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if action in ("LOCK", "CORRECT", "UNDO"):
                run = advice_mod.latest_run(conn, src.roster_id)
                if (
                    not src.ledger
                    or not run
                    or run.retrospective
                    or run.week != week
                    or not run.ledger
                ):
                    raise Refused(409, "Lock reporting requires a current ledger digest.")
            ledger_mod.record_report(
                conn,
                src.season,
                src.roster_id,
                week,
                src.today(),
                fields["sleeper_id"],
                day,
                fields["receipt"],
                action,
                before=now_iso(),
            )
    except ledger_mod.NotACall as exc:
        raise Refused(400, str(exc)) from None
    finally:
        conn.close()


def record_answer(src: Sources, answer: dict[str, str]) -> None:
    """Append one answer, if the database says it answers an open call."""
    if not src.ledger:
        raise Refused(409, "Lock reporting is disabled.")
    conn = connect(src.advice_db, create=False)
    try:
        if not ledger_mod.has_table(conn):
            # Creating it here would make this a server that creates tables.
            raise Refused(503, "no lock_ledger table yet; run `lockin digest` once")
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                pid, day, action = answer["sleeper_id"], int(answer["game_day"]), answer["decision"]
                week = ledger_mod.open_call(
                    conn,
                    src.roster_id,
                    answer["run_id"],
                    pid,
                    day,
                    season=src.season,
                    today=src.today(),
                )
                standing = ledger_mod.answers(conn, week, src.roster_id)
                locked = [
                    a
                    for (p, _), a in standing.items()
                    if p == pid and a.decision == ledger_mod.LOCK
                ]
                for previous in locked:
                    if previous.game_day == day and previous.run_id is None:
                        raise ledger_mod.NotACall(
                            "Use the weekly record to correct the reported lock."
                        )
                    if action == ledger_mod.LOCK and previous.game_day != day:
                        raise ledger_mod.NotACall(
                            "Correct the existing lock before recording a different game."
                        )
                ledger_mod.record(
                    conn,
                    week=week,
                    roster_id=src.roster_id,
                    sleeper_id=pid,
                    game_day=day,
                    decision=action,
                    run_id=answer["run_id"],
                    source="page",
                )
        except ledger_mod.NotACall as exc:
            raise Refused(400, str(exc)) from None
    finally:
        conn.close()


def _dashboard_page(src: Sources) -> str:
    conn = connect_readonly(src.dashboard_db)
    try:
        rows = dashboard_mod.load(conn, dashboard_mod.labels(conn))
        return dashboard_mod.render(rows, stamp=dashboard_mod.computed_at(conn))
    finally:
        conn.close()


ROUTES: dict[str, Callable[[Sources], str]] = {
    "/": _advice_page,
    "/dashboard": _dashboard_page,
}


class Handler(BaseHTTPRequestHandler):
    """Route-table only. No path is ever turned into a filename."""

    sources: Sources
    quiet: bool = False

    server_version = "lockin"
    sys_version = ""

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
        route = self.path.split("?", 1)[0].rstrip("/") or "/"
        render = ROUTES.get(route)
        if render is None:
            self._respond(404, NOT_FOUND)
            return
        try:
            body = render(self.sources)
        except Exception as exc:  # noqa: BLE001
            # A traceback in an HTTP response tells whoever is reading it the
            # filesystem layout. Log it locally, return something bland.
            self.log_error("%s rendering %s: %s", type(exc).__name__, route, exc)
            self._respond(500, "<!doctype html><meta charset=utf-8><p>Failed to render.")
            return
        self._respond(200, body)

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_POST(self) -> None:  # noqa: N802
        route = self.path.split("?", 1)[0].rstrip("/") or "/"
        if route not in (advice_mod.LEDGER_ROUTE, advice_mod.GAME_REPORT_ROUTE, "/result"):
            self._respond(404, NOT_FOUND)
            return
        try:
            self._answer(route)
        except Refused as exc:
            self.log_error("ledger refused (%d): %s", exc.status, exc)
            self._respond(
                exc.status,
                f"<!doctype html><meta charset=utf-8><p>Not recorded: {html.escape(str(exc))}",
            )
            return
        except Exception as exc:  # noqa: BLE001
            self.log_error("%s recording an answer: %s", type(exc).__name__, exc)
            self._respond(500, "<!doctype html><meta charset=utf-8><p>Failed to record.")
            return
        # Post/redirect/get: back to the page, so a refresh cannot post twice.
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _answer(self, route) -> None:
        if not same_origin(self.headers, self.headers.get("Host")):
            raise Refused(403, "not posted from this server's page")
        kind = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if kind != "application/x-www-form-urlencoded":
            raise Refused(415, "expected a form")
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            raise Refused(411, "Content-Length required") from None
        if length < 0 or length > MAX_BODY:
            raise Refused(413, "too large")
        body = self.rfile.read(length)
        if route == "/result":
            record_result(self.sources, body)
        elif route == advice_mod.GAME_REPORT_ROUTE:
            record_game_report(self.sources, body)
        else:
            record_answer(self.sources, parse_answer(body))

    def _respond(self, status: int, body: str) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        # The whole point is freshness; a cached copy of a stale digest is the
        # failure this page exists to prevent.
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def log_request(self, code="-", size="-") -> None:
        # Quiet drops the per-request access line only. `log_error` reaches
        # `log_message` without passing through here, so a refused answer or a
        # page that failed to render is still logged.
        if not self.quiet:
            super().log_request(code, size)


def build_server(
    db_path: Path,
    roster_id: int,
    *,
    dashboard_db: Path | None = None,
    host: str = "0.0.0.0",
    port: int = PORT,
    quiet: bool = False,
    season: str | None = None,
    today: Callable[[], str] | None = None,
    ledger: bool = True,
) -> ThreadingHTTPServer:
    """A server bound and ready, not yet running.

    Returned rather than started so the caller decides — the CLI calls
    `serve_forever`, the tests run it in a thread and shut it down.

    ``dashboard_db`` defaults to ``db_path``, which is right out of season and
    wrong during one: see :class:`Sources`.
    """
    sources = Sources(
        advice_db=db_path,
        dashboard_db=dashboard_db or db_path,
        roster_id=roster_id,
        season=season,
        today=today or clock.today_iso,
        ledger=ledger,
    )
    bound = type("BoundHandler", (Handler,), {"sources": sources, "quiet": quiet})
    return ThreadingHTTPServer((host, port), bound)


def reachable_addresses(port: int) -> list[str]:
    """URLs this host is likely reachable on, for printing at startup.

    Best effort and explicitly so: enumerating interfaces portably needs a
    dependency this project will not take for one line of output. A Tailscale
    address shows up here when the interface is up, which is the case worth
    seeing.
    """
    urls = [f"http://127.0.0.1:{port}"]
    try:
        hostname = socket.gethostname()
        _, _, addresses = socket.gethostbyname_ex(hostname)
        urls += [f"http://{a}:{port}" for a in addresses if not a.startswith("127.")]
        urls.append(f"http://{hostname}:{port}")
    except OSError:
        pass
    return list(dict.fromkeys(urls))
