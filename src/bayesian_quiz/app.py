"""FastAPI application for Bayesian Quiz."""

import asyncio
import hashlib
import io
import json
import logging
import math
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from typing import Annotated
from uuid import uuid4

import markupsafe
import qrcode
from fastapi import Cookie, Depends, FastAPI, Form, HTTPException, Request, status
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .questions import _SAFE_SLUG, list_quizzes
from .state import (
    GRACE_PERIOD_SECONDS,
    LOGNORMAL,
    QUESTION_DURATION_SECONDS,
    GameManager,
    GamePhase,
    games,
    get_or_create_game,
)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    yield
    for gm in games.values():
        await gm.shutdown()


logger = logging.getLogger(__name__)

app = FastAPI(title="Bayesian Quiz", lifespan=_lifespan)

_basic = HTTPBasic()
QUIZMASTER_USER = os.environ.get("QUIZMASTER_USER", "quizmaster")


def _load_quizmaster_pass() -> str:
    pw = os.environ.get("QUIZMASTER_PASS")
    if pw:
        return pw
    pass_file = os.environ.get("QUIZMASTER_PASS_FILE")
    if pass_file:
        return Path(pass_file).read_text().rstrip("\n")
    raise RuntimeError("QUIZMASTER_PASS or QUIZMASTER_PASS_FILE must be set")


QUIZMASTER_PASS = _load_quizmaster_pass()


def _require_quizmaster(credentials: Annotated[HTTPBasicCredentials, Depends(_basic)]):
    user_ok = secrets.compare_digest(credentials.username.encode(), QUIZMASTER_USER.encode())
    pass_ok = secrets.compare_digest(credentials.password.encode(), QUIZMASTER_PASS.encode())
    if not (user_ok and pass_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )


TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=TEMPLATES_DIR)


def _fmt_number(value: float) -> str:
    if value.is_integer():
        return f"{int(value):,}".replace(",", "\u202f")
    return f"{value:,.2f}".replace(",", "\u202f")


templates.env.filters["fmt_number"] = _fmt_number


def _fmt_answer(value: float) -> str:
    """Exact-but-tidy formatting for the revealed answer headline."""
    if value == int(value):
        return f"{int(value):,}".replace(",", " ")
    if abs(value) >= 1:
        return f"{value:,.2f}".replace(",", " ").rstrip("0").rstrip(".")
    return _fmt_input(float(f"{value:.3g}"))  # never "7.5e-06"


templates.env.filters["fmt_answer"] = _fmt_answer


def _fmt_compact(value: float) -> str:
    """Compact numeric formatting for dense score tables (3T, 1.07B, 21.9, 0.002)."""
    if value == 0:
        return "0.0"
    a = abs(value)
    if a >= 99995:  # rounds to >= 100k at 3 significant digits
        # Round to 3 significant digits BEFORE picking the tier, so 999,999
        # becomes 1M, not 1000k.
        for divisor, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "k")):
            rounded = float(f"{value / divisor:.3g}")
            if 1 <= abs(rounded) < 1000:
                return f"{rounded:g}{suffix}"
        return f"{float(f'{value / 1e12:.3g}'):g}T"  # 1000T and up
    if a >= 1:
        return f"{value:,.1f}".replace(",", " ")
    return f"{float(f'{value:.3g}'):g}"


templates.env.filters["fmt_compact"] = _fmt_compact


_MARKS = {"*": "\x01", "+": "\x02", "`": "\x03"}


def _fmt_input(value: float) -> str:
    """A number as a player would type it: shortest exact form, no exponent, no ".0"."""
    if value == int(value) and abs(value) < 1e16:  # above that, repr() has no ".0"
        return str(int(value))
    return format(Decimal(repr(value)), "f")


templates.env.filters["fmt_input"] = _fmt_input


def _fmt_estimate(estimate) -> str:
    """An estimate as text: "35 ± 5" (normal) or "5 000 \u00d7\u00f7 3" (lognormal)."""
    get = estimate.get if isinstance(estimate, dict) else lambda key: getattr(estimate, key)
    mu = _fmt_compact(get("mu")).removesuffix(".0")
    sigma = get("sigma")
    if get("dist") != LOGNORMAL:
        return f"{mu} ± {_fmt_compact(sigma).removesuffix('.0')}"
    if sigma >= 1000:
        factor = _fmt_compact(sigma).removesuffix(".0")
    elif sigma >= 1.01:
        factor = f"{sigma:.3g}"
    else:
        factor = f"{sigma:g}"  # three digits would turn 1.004 into a meaningless 1
    return f"{mu} \u00d7\u00f7 {factor}"


templates.env.filters["fmt_estimate"] = _fmt_estimate


_PLAIN_NUMBER = re.compile(r"[+-]?([0-9]+([.,][0-9]*)?|[.,][0-9]+)([eE][+-]?[0-9]+)?")


def _parse_number(text: str, name: str) -> float:
    """Read a number the way people type or paste one on a phone.

    Accepts a decimal comma or point, any kind of space (as a thousands separator or
    around the number) and the Unicode minus. A lone comma is always the decimal
    separator. Raises ValueError, naming the field for the player, for anything else.
    """
    compact = re.sub(r"\s+", "", text).replace("\u2212", "-")
    if _PLAIN_NUMBER.fullmatch(compact):
        value = float(compact.replace(",", "."))
        if math.isfinite(value):
            return value
    raise ValueError(f"{name} must be a number")


def _mini_markup(text: str) -> markupsafe.Markup:
    escaped = str(markupsafe.escape(text))
    escaped = re.sub(r"\\([*+`])", lambda m: _MARKS[m.group(1)], escaped)
    result = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    result = re.sub(r"\+([^+]+)\+", r"<strong>\1</strong>", result)
    result = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", result)
    result = result.replace("&lt;br&gt;", "<br>")
    for char, placeholder in _MARKS.items():
        result = result.replace(placeholder, char)
    return markupsafe.Markup(result)


templates.env.filters["mini_markup"] = _mini_markup

# Exposes the server's wall-clock time to templates so countdown scripts can
# correct for client clock skew (see data-server-now in the question_active
# fragments).
templates.env.globals["server_now"] = time.time

STATIC_DIR = Path(__file__).parent / "static"

# Identifies this server process. Sent in the SSE "connected" event so a page
# left open across a deploy (projector on the venue screen, players' phones)
# notices the restart and reloads itself — otherwise it keeps running the old
# cached JavaScript against fragments rendered by the new server.
BOOT_ID = uuid4().hex[:12]

# Content-hashed static URLs: /static/foo.js?v=<hash> changes whenever the
# file does, so browsers can never pair a stale cached asset with fresh HTML.
_static_versions: dict[str, str] = {}


def _static_url(name: str) -> str:
    version = _static_versions.get(name)
    if version is None:
        version = hashlib.sha256((STATIC_DIR / name).read_bytes()).hexdigest()[:10]
        _static_versions[name] = version
    return f"/static/{name}?v={version}"


templates.env.globals["static_url"] = _static_url
templates.env.globals["boot_id"] = BOOT_ID

# How many final-standings places count as winners (get prizes / highlights).
# Hard-coded for now; intended to become a per-quiz option later.
templates.env.globals["n_winners"] = 5


class _RevalidatedStaticFiles(StaticFiles):
    """Static files that browsers must revalidate (cheap ETag 304s) instead of
    trusting heuristic freshness — a stale dist-chart.js breaks the charts."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response

_ICON_CACHE_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable"}


@app.get("/favicon.ico")
async def favicon():
    return FileResponse(
        STATIC_DIR / "favicon.ico",
        media_type="image/x-icon",
        headers=_ICON_CACHE_HEADERS,
    )


@app.get("/icon.svg")
async def icon_svg():
    return FileResponse(
        STATIC_DIR / "icon.svg",
        media_type="image/svg+xml",
        headers=_ICON_CACHE_HEADERS,
    )


@app.get("/apple-touch-icon.png")
async def apple_touch_icon():
    return FileResponse(
        STATIC_DIR / "apple-touch-icon.png",
        media_type="image/png",
        headers=_ICON_CACHE_HEADERS,
    )


app.mount("/static", _RevalidatedStaticFiles(directory=STATIC_DIR), name="static")

MOCKUPS_DIR = Path(__file__).parent.parent.parent / "mockups"
if MOCKUPS_DIR.exists():
    app.mount("/mockups", StaticFiles(directory=MOCKUPS_DIR, html=True), name="mockups")


def _get_slug(request: Request) -> str | None:
    """Extract slug from query string: the first key with an empty value (?sample).

    Normalized to lowercase and validated so that /play?Sample and /play?sample
    map to the same game, and invalid slugs are rejected up front.
    """
    for key, value in request.query_params.items():
        if value == "":
            slug = key.lower()
            if _SAFE_SLUG.match(slug):
                return slug
            return None
    return None


class _BadSlug(Exception):
    pass


class _BadQuizFile(Exception):
    """The quiz file exists but cannot be parsed."""


def _get_game(request: Request) -> tuple[str, GameManager]:
    slug = _get_slug(request)
    if not slug:
        raise _BadSlug("Missing quiz slug")
    try:
        return slug, get_or_create_game(slug)
    except FileNotFoundError:
        raise _BadSlug(f"Quiz not found: {slug}") from None
    except ValueError as exc:
        logger.error("Quiz file %r cannot be parsed: %s", slug, exc)
        raise _BadQuizFile(slug) from None


@app.exception_handler(_BadSlug)
async def _bad_slug_handler(request: Request, exc: _BadSlug):
    return RedirectResponse(url="/", status_code=302)


@app.exception_handler(_BadQuizFile)
async def _bad_quiz_file_handler(request: Request, exc: _BadQuizFile):
    # Players and the projector must never see the parse error: it can quote the file.
    return PlainTextResponse(
        "This quiz cannot be loaded: its question file has an error.\n"
        "Organiser: run `just check-quiz <code>` to see what is wrong.\n",
        status_code=503,
    )


# --- SSE Endpoint ---


def _sse_message(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


_QUESTION_VISIBLE_PHASES = frozenset(
    {
        GamePhase.QUESTION_ACTIVE,
        GamePhase.SHOW_DISTRIBUTION,
        GamePhase.REVEAL_ANSWER,
        GamePhase.QUESTION_SCORES,
    }
)


def _serialize_state(game: GameManager) -> dict:
    state = game.state
    question = state.current_question
    return {
        "phase": state.phase.value,
        "current_question_index": state.current_question_index,
        "total_questions": len(state.questions),
        "participant_count": len(state.participants),
        "estimate_count": len(state.get_current_estimates()),
        "question_deadline": state.question_deadline,
        "question": (
            {
                "text": question.text,
                "unit": question.unit,
                "label": state.question_label(),
                "distribution": question.distribution,
                "practice": question.practice,
            }
            if question and state.phase in _QUESTION_VISIBLE_PHASES
            else None
        ),
    }


@app.get("/events")
async def events(request: Request):
    _slug, game = _get_game(request)
    try:
        queue = game.subscribe()
    except ConnectionError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Too many active connections",
        ) from None

    async def event_generator():
        try:
            yield "retry: 500\n"
            yield _sse_message(
                "connected",
                json.dumps({"phase": game.state.phase.value, "boot": BOOT_ID}),
            )

            while not game._shutting_down:
                if await request.is_disconnected():
                    break

                try:
                    event = await asyncio.wait_for(queue.get(), timeout=5.0)
                    if event is None:
                        break
                    yield _sse_message(event, json.dumps(_serialize_state(game)))
                except TimeoutError:
                    yield ": keepalive\n\n"

        finally:
            game.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


# --- Page Routes ---


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    slug = _get_slug(request)
    if slug:
        return RedirectResponse(url=f"/play?{slug}", status_code=302)
    return templates.TemplateResponse(request, "index.html", {})


@app.get("/projector", response_class=HTMLResponse)
async def projector(request: Request):
    slug, game = _get_game(request)
    return templates.TemplateResponse(
        request, "projector.html", {"game": game.state, "slug": slug, "join_domain": JOIN_DOMAIN}
    )


@app.get("/play", response_class=HTMLResponse)
async def participant(
    request: Request, participant_id: Annotated[str | None, Cookie()] = None
):
    slug, game = _get_game(request)
    p = None
    if participant_id:
        p = game.state.participants.get(participant_id)

    return templates.TemplateResponse(
        request,
        "participant.html",
        {"game": game.state, "participant": p, "slug": slug},
    )


@app.get("/control", response_class=HTMLResponse, dependencies=[Depends(_require_quizmaster)])
async def quizmaster(request: Request):
    slug = _get_slug(request)
    if not slug:
        return templates.TemplateResponse(
            request, "control_pick.html", {"quizzes": list_quizzes()}
        )
    try:
        game = get_or_create_game(slug)
    except FileNotFoundError:
        return templates.TemplateResponse(
            request,
            "control_pick.html",
            {"quizzes": list_quizzes(), "error": f"Quiz not found: {slug}"},
        )
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "control_pick.html",
            {
                "quizzes": list_quizzes(),
                "error": f"Quiz file {slug} has an error: {exc}. "
                f"Run `just check-quiz {slug}` for the full list.",
            },
        )
    return templates.TemplateResponse(
        request,
        "quizmaster.html",
        {"game": game.state, "slug": slug},
    )


# --- HTMX Fragment Routes ---


@app.get("/fragments/projector", response_class=HTMLResponse)
async def fragment_projector(request: Request):
    slug, game = _get_game(request)
    return templates.TemplateResponse(
        request,
        "fragments/projector.html",
        {"game": game.state, "slug": slug, "join_domain": JOIN_DOMAIN},
    )


@app.get("/fragments/estimate-count", response_class=HTMLResponse)
async def fragment_estimate_count(request: Request):
    _slug, game = _get_game(request)
    s = game.state
    n = len(s.get_current_estimates())
    total = len(s.participants)
    return HTMLResponse(
        f'<span class="font-mono text-2xl font-bold text-emerald-600">{n}</span>'
        f" / {total} answered"
    )


@app.get("/fragments/player-count", response_class=HTMLResponse)
async def fragment_player_count(request: Request):
    _slug, game = _get_game(request)
    n = len(game.state.participants)
    return HTMLResponse(
        f'<span class="font-mono text-[4.5vmin] font-bold text-indigo-600">{n}</span>'
        f" players joined"
    )


@app.get("/fragments/nickname-arena", response_class=HTMLResponse)
async def fragment_nickname_arena(request: Request):
    slug, game = _get_game(request)
    return templates.TemplateResponse(
        request,
        "fragments/nickname_arena.html",
        {"game": game.state, "slug": slug},
    )


@app.get("/fragments/participant", response_class=HTMLResponse)
async def fragment_participant(
    request: Request, participant_id: Annotated[str | None, Cookie()] = None
):
    slug, game = _get_game(request)
    p = None
    if participant_id:
        p = game.state.participants.get(participant_id)

    return templates.TemplateResponse(
        request,
        "fragments/participant.html",
        {"game": game.state, "participant": p, "slug": slug},
    )


@app.get(
    "/fragments/quizmaster",
    response_class=HTMLResponse,
    dependencies=[Depends(_require_quizmaster)],
)
async def fragment_quizmaster(request: Request):
    slug, game = _get_game(request)
    return templates.TemplateResponse(
        request,
        "fragments/quizmaster.html",
        {"game": game.state, "slug": slug},
    )


# --- API Routes ---


@app.post("/api/register", response_class=HTMLResponse)
async def register(
    request: Request,
    nickname: Annotated[str, Form()],
):
    slug, game = _get_game(request)
    participant_id = str(uuid4())
    try:
        p = await game.add_participant(participant_id, nickname)
    except ValueError as e:
        return templates.TemplateResponse(
            request,
            "fragments/participant.html",
            {"game": game.state, "participant": None, "error": str(e), "slug": slug},
        )
    response = templates.TemplateResponse(
        request,
        "fragments/participant.html",
        {"game": game.state, "participant": p, "slug": slug},
    )
    response.set_cookie(key="participant_id", value=participant_id, httponly=True, samesite="lax")
    return response


@app.post("/api/estimate", response_class=HTMLResponse)
async def submit_estimate(
    request: Request,
    mu: Annotated[str, Form()] = "",
    sigma: Annotated[str, Form()] = "",
    participant_id: Annotated[str | None, Cookie()] = None,
):
    slug, game = _get_game(request)
    if not participant_id:
        return HTMLResponse("<p>Not registered</p>", status_code=401)

    p = game.state.participants.get(participant_id)
    if not p:
        return HTMLResponse("<p>Participant not found</p>", status_code=404)

    try:
        question = game.state.current_question
        lognormal = question is not None and question.distribution == LOGNORMAL
        await game.submit_estimate(
            participant_id,
            _parse_number(mu, "Best guess" if lognormal else "Estimate"),
            _parse_number(sigma, "Factor" if lognormal else "Uncertainty"),
        )
    except ValueError as e:
        return HTMLResponse(f"<p>{e}</p>", status_code=400)
    return templates.TemplateResponse(
        request,
        "fragments/participant.html",
        {"game": game.state, "participant": p, "slug": slug},
    )


def _schedule_auto_advance(game: GameManager) -> None:
    if game._auto_advance_task and not game._auto_advance_task.done():
        game._auto_advance_task.cancel()

    async def _auto_advance(question_index: int) -> None:
        await asyncio.sleep(QUESTION_DURATION_SECONDS + GRACE_PERIOD_SECONDS)
        if (
            game.state.phase == GamePhase.QUESTION_ACTIVE
            and game.state.current_question_index == question_index
        ):
            await game.advance_phase()

    game._auto_advance_task = asyncio.create_task(
        _auto_advance(game.state.current_question_index)
    )


@app.post("/api/advance", dependencies=[Depends(_require_quizmaster)])
async def advance(
    request: Request,
    from_phase: Annotated[str | None, Form()] = None,
    from_slide: Annotated[int | None, Form()] = None,
):
    _slug, game = _get_game(request)
    # Idempotency guard: a stale click (double-click, or a manual click racing
    # the auto-advance) carries the phase/slide it was rendered for. If that no
    # longer matches the live state, the advance already happened — no-op.
    if from_phase is not None and from_phase != game.state.phase.value:
        return {"phase": game.state.phase.value}
    if (
        from_slide is not None
        and game.state.phase == GamePhase.INTRO
        and from_slide != game.state.intro_slide
    ):
        return {"phase": game.state.phase.value}
    await game.advance_phase()
    if game.state.phase == GamePhase.QUESTION_ACTIVE:
        _schedule_auto_advance(game)
    return {"phase": game.state.phase.value}


@app.post("/api/start-quiz", dependencies=[Depends(_require_quizmaster)])
async def start_quiz(request: Request):
    _slug, game = _get_game(request)
    await game.start_quiz()
    if game.state.phase == GamePhase.QUESTION_ACTIVE:
        _schedule_auto_advance(game)
    return {"phase": game.state.phase.value}


@app.post("/api/back", dependencies=[Depends(_require_quizmaster)])
async def back(request: Request):
    _slug, game = _get_game(request)
    await game.back_slide()
    return {"phase": game.state.phase.value, "intro_slide": game.state.intro_slide}


@app.post("/api/reset", dependencies=[Depends(_require_quizmaster)])
async def reset(request: Request):
    _slug, game = _get_game(request)
    await game.reset()
    return {"status": "reset"}


JOIN_DOMAIN = (
    os.environ.get("JOIN_DOMAIN")
    or os.environ.get("RAILWAY_PUBLIC_DOMAIN")
    or "pydata.win"
)


@app.get("/api/qr")
async def qr_code(request: Request):
    slug = _get_slug(request)
    if not slug:
        return Response(status_code=404)
    url = f"https://{JOIN_DOMAIN}/?{slug}"
    img = qrcode.make(url, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(content=buf.getvalue(), media_type="image/png")


# --- Dev server entry point ---


def main() -> None:
    import uvicorn

    uvicorn.run(
        "bayesian_quiz.app:app",
        host="127.0.0.1",
        port=8000,
        reload=True,
    )
