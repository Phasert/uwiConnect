from fastapi import Request
from fastapi.responses import HTMLResponse

from app.dependencies.auth import IsUserLoggedIn, get_current_user, is_admin, is_alumni
from app.dependencies.session import SessionDep

from . import router, templates

SAMPLE_BOARD_CARDS = (
    {
        "kind": "Job",
        "title": "Junior Software Developer",
        "organisation": "Example Technology Ltd.",
        "location": "St. Augustine",
        "description": "Build your experience developing web applications with a collaborative team.",
    },
    {
        "kind": "Event",
        "title": "Alumni Career Networking Evening",
        "organisation": None,
        "location": "UWI St. Augustine",
        "description": "Connect with fellow alumni and explore career opportunities.",
    },
)


@router.get("/", response_class=HTMLResponse, name="index_view")
async def index_view(
    request: Request,
    user_logged_in: IsUserLoggedIn,
    db: SessionDep,
):
    app_home = request.url_for("login_view")
    admin_link = False
    alumni_link = False
    featured_access = False
    if user_logged_in:
        user = await get_current_user(request, db)
        admin_link = await is_admin(user)
        alumni_link = await is_alumni(user)
        featured_access = alumni_link
        if admin_link:
            app_home = request.url_for("admin_home_view")
        else:
            app_home = request.url_for("user_home_view")

    return templates.TemplateResponse(
        request=request,
        name="landing.html",
        context={
            "user_logged_in": user_logged_in,
            "app_home": app_home,
            "is_admin": admin_link,
            "is_alumni": alumni_link,
            "featured_access": featured_access,
            "sample_board_cards": SAMPLE_BOARD_CARDS,
        },
    )
