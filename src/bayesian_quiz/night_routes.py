"""Routes for recorded nights. Imported at the end of app.py, which registers them."""

from typing import Annotated

from fastapi import Depends, Form, Request

from . import calibration, nights
from .app import _get_game, _require_quizmaster, app, templates

# The END screens draw the reports from these (the statistics live in calibration.py).
templates.env.globals["room_report_view"] = calibration.room_view_from_state
templates.env.globals["personal_report_view"] = calibration.personal_view_from_state

_TRUE = {"1", "true", "yes", "on"}


def screen_stamp(state) -> str:
    """Names the screen a page shows: it changes whenever the pages are told to redraw."""
    return (f"{state.phase.value}-{state.current_question_index}-{state.intro_slide}"
            f"-{int(state.show_report)}")


templates.env.globals["screen_stamp"] = screen_stamp


@app.get("/api/stamp")
async def stamp(request: Request):
    """Which screen is live now. A page asks when its event stream (re)connects, and fetches
    the screen again if a change slipped past it (see static/draft-keeper.js)."""
    _slug, game = _get_game(request)
    return {"stamp": screen_stamp(game.state)}


@app.get("/api/night", dependencies=[Depends(_require_quizmaster)])
async def night(request: Request):
    """The live game as a night file (``bayesian-quiz-night/1``): answers included."""
    _slug, game = _get_game(request)
    return nights.export_game(game)


@app.post("/api/show-report", dependencies=[Depends(_require_quizmaster)])
async def show_report(request: Request, show: Annotated[str, Form()] = "1"):
    """Turn the room report on the projector on (``show=1``) or off (``show=0``).

    It only has an effect at the end of the game.
    """
    _slug, game = _get_game(request)
    shown = await nights.set_show_report(game, show.strip().lower() in _TRUE)
    return {"phase": game.state.phase.value, "show_report": shown}


@app.get("/api/report", dependencies=[Depends(_require_quizmaster)])
async def report(request: Request):
    """The calibration report (``bayesian-quiz-report/1``) of the live game."""
    _slug, game = _get_game(request)
    return calibration.report_from_night(nights.export_game(game))
