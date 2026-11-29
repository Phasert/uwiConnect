import html

from fastapi import Request, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.dependencies.auth import AlumniDep, AuthDep
from app.services import boards, notifications
from app.services.board_auth import get_user
from app.services.observer import (
    CAMPAIGN_SENT,
    LISTING_PUBLISHED,
    MODERATION_EVENT_TYPES,
)
from app.utilities.flash import flash

from . import router, templates


def _moderator_names(listings) -> dict[int, str]:
    names = {}
    user_ids = (
        {listing.get("warned_by") for listing in listings}
        | {listing.get("removed_by") for listing in listings}
    )
    for user_id in user_ids:
        if user_id is None or user_id in names:
            continue
        user = get_user(user_id)
        names[user_id] = (
            (user.get("display_name") or user.get("email"))
            if user
            else f"Admin #{user_id}"
        )
    return names


def _submission_form_response(
    request: Request,
    user,
    *,
    form_kind: str = "job",
    form_data: dict[str, str] | None = None,
    form_error: str | None = None,
):
    return templates.TemplateResponse(
        request=request,
        name="alumni_submission_form.html",
        context={
            "user": user,
            "form_kind": form_kind,
            "form_data": form_data or {},
            "form_error": form_error,
        },
    )


@router.get("/app", response_class=HTMLResponse)
async def user_home_view(
    request: Request,
    user: AlumniDep,
    q: str | None = None,
    kind: str | None = None,
    faculty: str = "",
    department: str = "",
    page: int = 1,
    listing_id: int | None = None,
):
    department = department if faculty else ""
    kind = kind or ""
    filtered = boards.browse_published(
        q=q, faculty=faculty, department=department
    )
    listings = [
        listing for listing in filtered
        if not kind or listing["kind"] == kind
    ]
    total_results = len(listings)
    page_size = 9
    target_index = next(
        (index for index, row in enumerate(listings) if row["id"] == listing_id),
        None,
    ) if listing_id is not None else None
    if target_index is not None:
        page = target_index // page_size + 1
    page_count = max(1, (total_results + page_size - 1) // page_size)
    page = min(max(1, page), page_count)
    start = (page - 1) * page_size
    board_url = request.url_for("user_home_view").include_query_params(
        q=q or "", kind=kind, faculty=faculty, department=department
    )
    tabs_base = request.url_for("user_home_view").include_query_params(
        q=q or "", faculty=faculty, department=department
    )
    page_urls = [
        board_url.include_query_params(page=number)
        for number in range(1, page_count + 1)
    ]
    return templates.TemplateResponse(
        request=request,
        name="app.html",
        context={
            "user": user,
            "listings": listings[start : start + page_size],
            "opened_listing": listing_id if target_index is not None else None,
            "listing_unavailable": listing_id is not None and target_index is None,
            "q": q or "",
            "kind": kind,
            "faculty": faculty,
            "department": department,
            "page": page,
            "page_count": page_count,
            "page_urls": page_urls,
            "total_results": total_results,
            "all_count": len(filtered),
            "job_count": sum(1 for row in filtered if row["kind"] == "job"),
            "event_count": sum(1 for row in filtered if row["kind"] == "event"),
            "all_url": tabs_base.include_query_params(kind=""),
            "jobs_url": tabs_base.include_query_params(kind="job"),
            "events_url": tabs_base.include_query_params(kind="event"),
            "previous_url": board_url.include_query_params(page=page - 1),
            "next_url": board_url.include_query_params(page=page + 1),
        },
    )


@router.get("/app/dashboard", response_class=HTMLResponse)
async def user_dashboard_view(
    request: Request,
    user: AlumniDep,
    q: str = "",
    kind: str = "",
    listing_status: str = "",
    listing_id: int | None = None,
):
    keyword = q.strip().casefold()
    listings = [
        listing for listing in boards.list_by_author(user.id)
        if (not kind or listing["kind"] == kind)
        and (not listing_status or listing["status"] == listing_status)
        and (not keyword or any(
            keyword in (listing.get(field) or "").casefold()
            for field in ("title", "body")
        ))
    ]
    if listing_id is not None:
        listings = [row for row in listings if row["id"] == listing_id]
    return templates.TemplateResponse(
        request=request,
        name="alumni_dashboard.html",
        context={
            "user": user,
            "listings": listings,
            "opened_listing": listing_id,
            "q": q,
            "kind": kind,
            "listing_status": listing_status,
            "moderators": _moderator_names(listings),
        },
    )


@router.get("/notifications/{notification_id}", response_class=HTMLResponse)
async def notification_view(request: Request, notification_id: int, user: AuthDep):
    item = notifications.notification_for_user(user.id, notification_id)
    route = "admin_home_view" if user.role == "admin" else "user_home_view"
    if item and user.role == "alumni":
        if item.event_type == LISTING_PUBLISHED:
            listing_id = item.listing_id
            if listing_id is None:
                matches = [
                    row["id"] for row in boards.browse_published()
                    if item.message == f"New {row['kind']} on the board: {row['title']}"
                ]
                if len(matches) == 1:
                    listing_id = matches[0]
            if listing_id is not None:
                return RedirectResponse(
                    request.url_for(route).include_query_params(listing_id=listing_id)
                )
        if item.event_type in MODERATION_EVENT_TYPES and item.listing_id is not None:
            return RedirectResponse(
                request.url_for("user_dashboard_view").include_query_params(listing_id=item.listing_id)
            )
    if item and item.event_type in MODERATION_EVENT_TYPES and user.role == "alumni":
        route = "user_dashboard_view"
    if item and item.event_type == CAMPAIGN_SENT and user.role == "admin":
        route = "admin_campaigns_view"
    return templates.TemplateResponse(
        request=request,
        name="notification_detail.html",
        context={
            "user": user, "item": item, "back_url": request.url_for(route),
            "back_label": {
                "admin_home_view": "Admin dashboard",
                "admin_campaigns_view": "Campaigns",
                "user_dashboard_view": "My submissions",
                "user_home_view": "Alumni boards",
            }[route],
        },
        status_code=200 if item else 404,
    )


@router.get("/app/dashboard/submit", response_class=HTMLResponse)
async def submission_form_view(
    request: Request,
    user: AlumniDep,
):
    return _submission_form_response(request, user)


@router.post("/app/dashboard/submit", response_class=HTMLResponse)
async def submit_listing_action(
    request: Request,
    user: AlumniDep,
):
    form = await request.form()
    field_names = (
        "kind",
        "title",
        "body",
        "location",
        "category",
        "company_name",
        "application_instructions",
        "application_deadline",
        "faculty",
        "department",
        "event_date",
        "event_time",
        "registration_information",
        "terms_agreed",
    )
    values = {name: str(form.get(name, "") or "") for name in field_names}
    kind = values["kind"]
    terms_agreed = values["terms_agreed"] == "yes"

    if kind == "event":
        detail_names = (
            "event_date",
            "event_time",
            "location",
            "category",
            "registration_information",
        )
    else:
        detail_names = (
            "company_name",
            "location",
            "application_instructions",
            "application_deadline",
            "faculty",
            "department",
            "category",
        )
    details = {name: values[name] for name in detail_names}

    result = boards.submit_listing(
        user.id,
        kind=kind,
        title=values["title"],
        body=values["body"],
        terms_agreed=terms_agreed,
        **details,
    )
    if not result.get("ok"):
        return _submission_form_response(
            request,
            user,
            form_kind=kind,
            form_data={name: html.escape(value) for name, value in values.items()},
            form_error=result.get("error", "The listing could not be submitted."),
        )

    flash(
        request,
        "Listing submitted for review. It is pending until an admin approves it.",
        "success",
    )
    return RedirectResponse(
        url=request.url_for("user_dashboard_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )
