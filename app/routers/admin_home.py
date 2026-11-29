from datetime import datetime, timezone
from urllib.parse import urlencode

from fastapi import Form, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.dependencies.auth import AdminDep
from app.services import boards, campaigns
from app.services.board_auth import get_user
from app.utilities.flash import flash

from . import router, templates


def _user_names(user_ids) -> dict[int, str]:
    names = {}
    for user_id in user_ids:
        if user_id is None or user_id in names:
            continue
        user = get_user(user_id)
        names[user_id] = (
            (user.get("display_name") or user.get("email"))
            if user
            else f"User #{user_id}"
        )
    return names


def _author_names(listings):
    return _user_names(listing.get("author_id") for listing in listings)


PENDING_PREVIEW_LIMIT = 5


def _pending_preview():
    return boards.list_pending(sort="created_desc", limit=PENDING_PREVIEW_LIMIT)


LISTING_SORT_OPTIONS = {"created_desc", "created_asc", "title_asc", "title_desc"}
REVISION_SORT_OPTIONS = {"requested_desc", "requested_asc", "title_asc", "title_desc"}
CAMPAIGN_SORT_OPTIONS = {"created_desc", "created_asc", "subject_asc", "subject_desc"}
LISTING_KIND_OPTIONS = {"", "job", "event"}
LISTING_STATUS_OPTIONS = {"published", "pending", "rejected", "removed"}
CAMPAIGN_STATUS_OPTIONS = {"", "draft", "scheduled", "sending", "sent"}
ADMIN_LISTING_PAGE_SIZE = 10


def _normalize_q(value: str | None) -> str:
    return (value or "").strip()


def _moderation_date(value: str | None) -> str:
    if not value:
        return ""
    try:
        submitted = datetime.fromisoformat(value)
    except ValueError:
        return value
    if submitted.tzinfo is None:
        submitted = submitted.replace(tzinfo=timezone.utc)
    local = submitted.astimezone(boards.TRINIDAD_TIMEZONE)
    period = "a.m." if local.hour < 12 else "p.m."
    return f"{local.day} {local:%b %Y}, {local.hour % 12 or 12}:{local:%M} {period}"


def _normalize_choice(value: str | None, allowed: set[str], default: str = "") -> str:
    return value if value in allowed else default


def _listing_filter_state(request: Request, sort_options: set[str], default_sort: str):
    query = request.query_params
    filters = {
        "q": _normalize_q(query.get("q")),
        "kind": _normalize_choice(query.get("kind"), LISTING_KIND_OPTIONS),
        "sort": _normalize_choice(query.get("sort"), sort_options, default_sort),
    }
    page = query.get("page", "")
    if page.isascii() and page.isdecimal() and len(page) <= 9 and int(page) > 1:
        filters["page"] = str(int(page))
    return filters


def _review_page(rows, filters):
    page_count = max(1, (len(rows) + 7) // 8)
    page = min(int(filters.get("page", "1")), page_count)
    start = (page - 1) * 8
    query = {key: value for key, value in filters.items() if key != "page"}
    return rows[start : start + 8], {
        "review_page": True,
        "page": page,
        "page_count": page_count,
        "result_count": len(rows),
        "filter_query": _filter_query({**query, "page": str(page)} if page > 1 else query),
        "previous_query": _filter_query({**query, "page": str(page - 1)}),
        "next_query": _filter_query({**query, "page": str(page + 1)}),
    }


def _campaign_filter_state(request: Request):
    query = request.query_params
    return {
        "q": _normalize_q(query.get("q")),
        "status": _normalize_choice(query.get("status"), CAMPAIGN_STATUS_OPTIONS),
        "sort": _normalize_choice(query.get("sort"), CAMPAIGN_SORT_OPTIONS, "created_desc"),
    }


def _admin_listing_filter_state(request: Request) -> dict[str, str]:
    query = request.query_params
    requested_status = query.get("listing_status") or query.get("status")
    return {
        "q": _normalize_q(query.get("q")),
        "kind": _normalize_choice(query.get("kind"), LISTING_KIND_OPTIONS),
        "listing_status": _normalize_choice(
            requested_status, LISTING_STATUS_OPTIONS, "published"
        ),
    }


def _page_number(value: str | None) -> int:
    try:
        return max(1, int(value or 1))
    except (TypeError, ValueError):
        return 1


def _filter_query(filters: dict[str, str]) -> str:
    params = [(key, value) for key, value in filters.items() if value]
    return f"?{urlencode(params)}" if params else ""


def _render(request, user, template_name, context=None, *, status_code: int = 200):
    return templates.TemplateResponse(
        request=request,
        name=template_name,
        context={"user": user, **(context or {})},
        status_code=status_code,
    )


def _redirect(request, route_name, filters: dict[str, str] | None = None):
    url = request.url_for(route_name)
    if filters:
        query = _filter_query(filters)
        if query:
            url = f"{url}{query}"
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


def _review_result(request, route_name, filters, result, success, fallback):
    ok = result.get("ok")
    message = success if ok else result.get("error", fallback)
    redirect = _redirect(request, route_name, filters)
    if request.headers.get("accept") == "application/json":
        if not ok:
            return JSONResponse({"detail": message}, status_code=400)
        flash(request, message, "success")
        return JSONResponse({"redirect": redirect.headers["location"] + "#reviewHeading"})
    flash(request, message, "success" if ok else "danger")
    return redirect


def _campaign_created_id(request: Request) -> int | None:
    try:
        created_id = int(request.query_params.get("created") or 0)
    except (TypeError, ValueError):
        return None
    return created_id if created_id > 0 else None


CAMPAIGN_FORM_DEFAULTS = {
    "subject": "",
    "body": "",
    "audience_type": "all",
    "faculty": "",
    "department": "",
    "campaign_action": "draft",
    "scheduled_at": "",
    "schedule_at_local": "",
}


def _campaign_form_context(
    form_values: dict[str, str] | None = None, form_error: str | None = None
) -> dict:
    return {
        "audience_options": campaigns.audience_options(),
        "form_values": {**CAMPAIGN_FORM_DEFAULTS, **(form_values or {})},
        "form_error": form_error,
    }


def _campaign_redirect(
    request: Request, filters: dict[str, str], created_id: int | None = None
) -> RedirectResponse:
    query_filters = {**filters}
    if created_id is not None:
        query_filters["created"] = str(created_id)
    query = _filter_query(query_filters)
    url = request.url_for("admin_campaigns_view")
    return RedirectResponse(
        url=f"{url}{query}" if query else url,
        status_code=status.HTTP_303_SEE_OTHER,
    )


def _admin_listing_rows(listing_status: str) -> list[dict]:
    if listing_status == "pending":
        return boards.list_pending()
    if listing_status == "rejected":
        return boards.list_rejected()
    if listing_status == "removed":
        return boards.list_removed()
    return boards.list_published()


def _sort_listings(rows: list[dict]) -> list[dict]:
    return sorted(
        rows,
        key=lambda row: (row.get("created_at") or "", row.get("id") or 0),
        reverse=True,
    )


def _filter_admin_listings(rows: list[dict], filters: dict[str, str]) -> list[dict]:
    keyword = filters["q"].casefold()
    return [
        row for row in rows
        if (not filters["kind"] or row.get("kind") == filters["kind"])
        and (not keyword or keyword in (row.get("title") or "").casefold())
    ]


def _admin_listing_page_url(
    request: Request, filters: dict[str, str], page_number: int
) -> str:
    page_filters = {**filters, "page": str(page_number)}
    return f"{request.url_for('admin_listings_view')}{_filter_query(page_filters)}"


@router.get("/admin", response_class=HTMLResponse)
async def admin_home_view(request: Request, user: AdminDep):
    pending_preview = _pending_preview()
    campaign_summary = campaigns.campaign_summary()

    return _render(
        request,
        user,
        "admin.html",
        {
            "pending_count": boards.count_pending(),
            "deletion_count": boards.count_deletion_requests(user.id),
            "revision_count": boards.count_revision_requests(user.id),
            "published_count": boards.count_published(),
            "campaign_summary": campaign_summary,
            "pending_preview": pending_preview,
            "pending_preview_authors": _author_names(pending_preview),
        },
    )


@router.get("/admin/listings", response_class=HTMLResponse)
async def admin_listings_view(request: Request, user: AdminDep):
    filters = _admin_listing_filter_state(request)
    rows = _sort_listings(_admin_listing_rows(filters["listing_status"]))
    matching_rows = _filter_admin_listings(rows, filters)
    result_count = len(matching_rows)
    page_count = max(
        1,
        (result_count + ADMIN_LISTING_PAGE_SIZE - 1) // ADMIN_LISTING_PAGE_SIZE,
    )
    page = min(_page_number(request.query_params.get("page")), page_count)
    start = (page - 1) * ADMIN_LISTING_PAGE_SIZE
    listings = matching_rows[start : start + ADMIN_LISTING_PAGE_SIZE]
    page_urls = [
        _admin_listing_page_url(request, filters, number)
        for number in range(1, page_count + 1)
    ]

    return _render(
        request,
        user,
        "admin/listings.html",
        {
            "listings": listings,
            "authors": _author_names(listings),
            "moderators": _user_names(
                {listing.get("warned_by") for listing in listings}
                | {listing.get("removed_by") for listing in listings}
            ),
            "filters": filters,
            "result_count": result_count,
            "filter_query": _filter_query(filters),
            "action_query": _filter_query({**filters, "page": str(page)}),
            "page": page,
            "page_count": page_count,
            "page_urls": page_urls,
            "previous_url": page_urls[page - 2] if page > 1 else None,
            "next_url": page_urls[page] if page < page_count else None,
        },
    )


@router.get("/admin/moderation", response_class=HTMLResponse)
async def admin_moderation_view(request: Request, user: AdminDep):
    filters = _listing_filter_state(request, LISTING_SORT_OPTIONS, "created_desc")
    pending, paging = _review_page(
        boards.list_pending(q=filters["q"], kind=filters["kind"], sort=filters["sort"]), filters
    )
    if int(filters.get("page", "1")) > paging["page"]:
        return RedirectResponse(str(request.url_for("admin_moderation_view")) + paging["filter_query"] + "#reviewHeading")

    return _render(
        request,
        user,
        "admin/moderation.html",
        {
            "pending_listings": pending,
            "submitted_dates": {row["id"]: _moderation_date(row.get("created_at")) for row in pending},
            "authors": _author_names(pending),
            "filters": filters,
            **paging,
        },
    )


@router.get("/admin/revisions", response_class=HTMLResponse)
async def admin_revisions_view(request: Request, user: AdminDep):
    filters = _listing_filter_state(request, REVISION_SORT_OPTIONS, "requested_desc")
    result = boards.list_revision_requests(user.id, q=filters["q"], kind=filters["kind"], sort=filters["sort"])
    revision_requests, paging = _review_page(result.get("revision_requests", []), filters)
    if int(filters.get("page", "1")) > paging["page"]:
        return RedirectResponse(str(request.url_for("admin_revisions_view")) + paging["filter_query"] + "#reviewHeading")

    return _render(
        request,
        user,
        "admin/revisions.html",
        {
            "revision_requests": revision_requests,
            "authors": _author_names([item["original"] for item in revision_requests]),
            "filters": filters,
            **paging,
        },
    )


@router.get("/admin/deletions", response_class=HTMLResponse)
async def admin_deletions_view(request: Request, user: AdminDep):
    filters = _listing_filter_state(request, LISTING_SORT_OPTIONS, "created_desc")
    result = boards.list_deletion_requests(user.id, q=filters["q"], kind=filters["kind"], sort=filters["sort"])
    deletion_requests, paging = _review_page(result.get("listings", []), filters)
    if int(filters.get("page", "1")) > paging["page"]:
        return RedirectResponse(str(request.url_for("admin_deletions_view")) + paging["filter_query"] + "#reviewHeading")

    return _render(
        request,
        user,
        "admin/deletions.html",
        {
            "deletion_requests": deletion_requests,
            "authors": _author_names(deletion_requests),
            "filters": filters,
            **paging,
        },
    )


@router.get("/admin/campaigns/new", response_class=HTMLResponse)
async def admin_new_campaign_view(request: Request, user: AdminDep):
    return _render(
        request,
        user,
        "admin/campaign-new.html",
        _campaign_form_context(),
    )


@router.get("/admin/campaigns", response_class=HTMLResponse)
async def admin_campaigns_view(request: Request, user: AdminDep):
    filters = _campaign_filter_state(request)
    rows = campaigns.list_campaigns(**filters)
    return _render(
        request,
        user,
        "admin/campaigns.html",
        {
            "campaigns": rows,
            "filters": filters,
            "result_count": len(rows),
            "filter_query": _filter_query(filters),
            "new_campaign_id": _campaign_created_id(request),
        },
    )


@router.post("/admin/listings/{listing_id}/publish")
async def admin_publish_listing(request: Request, listing_id: int, user: AdminDep):
    filters = _listing_filter_state(request, LISTING_SORT_OPTIONS, "created_desc")
    result = boards.publish_listing(user.id, listing_id)
    return _review_result(
        request, "admin_moderation_view", filters, result,
        f"Listing #{listing_id} approved and published.", "The listing could not be approved.",
    )


@router.post("/admin/listings/{listing_id}/reject")
async def admin_reject_listing(
    request: Request,
    listing_id: int,
    user: AdminDep,
    rejection_reason: str | None = Form(default=None),
):
    filters = _listing_filter_state(request, LISTING_SORT_OPTIONS, "created_desc")
    result = boards.reject_listing(
        user.id, listing_id, rejection_reason=rejection_reason
    )
    return _review_result(
        request, "admin_moderation_view", filters, result,
        f"Listing #{listing_id} rejected.", "The listing could not be rejected.",
    )


def _admin_listing_action_filters(request: Request) -> dict[str, str]:
    filters = _admin_listing_filter_state(request)
    page = request.query_params.get("page")
    if page:
        filters["page"] = str(_page_number(page))
    return filters


@router.post("/admin/listings/{listing_id}/warn")
async def admin_warn_listing(
    request: Request,
    listing_id: int,
    user: AdminDep,
    warning_message: str | None = Form(default=None),
):
    filters = _admin_listing_action_filters(request)
    result = boards.warn_listing(user.id, listing_id, warning_message)
    if result.get("ok"):
        flash(request, f"Listing #{listing_id} author warned.", "success")
    else:
        flash(
            request,
            result.get("error", "The warning could not be sent."),
            "danger",
        )
    return _redirect(request, "admin_listings_view", filters)


@router.post("/admin/listings/{listing_id}/remove")
async def admin_remove_listing(
    request: Request,
    listing_id: int,
    user: AdminDep,
    removal_reason: str | None = Form(default=None),
):
    filters = _admin_listing_action_filters(request)
    result = boards.remove_listing_from_boards(user.id, listing_id, removal_reason)
    if result.get("ok"):
        message = (
            f"Listing #{listing_id} was already removed from the boards."
            if result.get("already_removed")
            else f"Listing #{listing_id} removed from the boards."
        )
        flash(request, message, "success")
    else:
        flash(
            request,
            result.get("error", "The listing could not be removed."),
            "danger",
        )
    return _redirect(request, "admin_listings_view", filters)


@router.post("/admin/listings/{listing_id}/deletion-request/approve")
async def admin_approve_deletion(request: Request, listing_id: int, user: AdminDep):
    filters = _listing_filter_state(request, LISTING_SORT_OPTIONS, "created_desc")
    result = boards.approve_deletion(user.id, listing_id)
    return _review_result(
        request, "admin_deletions_view", filters, result,
        f"Listing #{listing_id} permanently deleted.", "The deletion could not be approved.",
    )


@router.post("/admin/listings/{listing_id}/deletion-request/deny")
async def admin_deny_deletion(request: Request, listing_id: int, user: AdminDep):
    filters = _listing_filter_state(request, LISTING_SORT_OPTIONS, "created_desc")
    result = boards.deny_deletion(user.id, listing_id)
    return _review_result(
        request, "admin_deletions_view", filters, result,
        f"Deletion request for listing #{listing_id} denied.", "The request could not be denied.",
    )


@router.post("/admin/listings/{listing_id}/revision-request/approve")
async def admin_approve_revision(request: Request, listing_id: int, user: AdminDep):
    filters = _listing_filter_state(request, REVISION_SORT_OPTIONS, "requested_desc")
    result = boards.approve_revision(user.id, listing_id)
    return _review_result(
        request, "admin_revisions_view", filters, result,
        f"Listing #{listing_id} revision approved.", "The revision could not be approved.",
    )


@router.post("/admin/listings/{listing_id}/revision-request/deny")
async def admin_deny_revision(request: Request, listing_id: int, user: AdminDep):
    filters = _listing_filter_state(request, REVISION_SORT_OPTIONS, "requested_desc")
    result = boards.deny_revision(user.id, listing_id)
    return _review_result(
        request, "admin_revisions_view", filters, result,
        f"Revision request for listing #{listing_id} denied.", "The revision request could not be denied.",
    )


@router.post("/admin/campaigns")
async def admin_create_campaign(
    request: Request,
    user: AdminDep,
    subject: str = Form(default=""),
    body: str = Form(default=""),
    audience_type: str = Form(default="all"),
    faculty: str = Form(default=""),
    department: str = Form(default=""),
    campaign_action: str = Form(default="draft"),
    scheduled_at: str = Form(default=""),
    schedule_at_local: str = Form(default=""),
):
    filters = _campaign_filter_state(request)
    action = campaign_action if campaign_action in {"draft", "send", "schedule"} else "draft"
    form_values = {
        "subject": subject,
        "body": body,
        "audience_type": audience_type,
        "faculty": faculty,
        "department": department,
        "campaign_action": action,
        "scheduled_at": scheduled_at,
        "schedule_at_local": schedule_at_local,
    }

    if not subject.strip() or not body.strip():
        return _render(
            request,
            user,
            "admin/campaign-new.html",
            _campaign_form_context(
                form_values, "Campaign title and message are required."
            ),
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    if (
        (audience_type == "all" and (faculty.strip() or department.strip()))
        or (audience_type == "faculty" and department.strip())
        or (audience_type == "department" and faculty.strip())
    ):
        return _render(
            request,
            user,
            "admin/campaign-new.html",
            _campaign_form_context(
                form_values, "Choose only the value for the selected audience."
            ),
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    audience_value = {"faculty": faculty, "department": department}.get(audience_type)
    result = campaigns.create_draft(
        user.id,
        subject=subject,
        body=body,
        audience_type=audience_type,
        audience_value=audience_value,
    )
    if not result.get("ok"):
        return _render(
            request,
            user,
            "admin/campaign-new.html",
            _campaign_form_context(
                form_values,
                result.get("error", "The campaign could not be created."),
            ),
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    campaign = result["campaign"]
    campaign_label = f'{campaign["subject"]} (campaign #{campaign["id"]})'
    if action == "send":
        sent = campaigns.send_campaign(user.id, campaign["id"])
        if sent.get("ok"):
            flash(
                request,
                f"Campaign sent: {campaign_label}. Eligible alumni receive website notifications; enabled email delivery is best-effort and does not confirm inbox receipt.",
                "success",
            )
        else:
            flash(
                request,
                sent.get("error", "The campaign could not be sent."),
                "danger",
            )
    elif action == "schedule":
        scheduled = campaigns.schedule_campaign(
            user.id, campaign["id"], scheduled_at=scheduled_at
        )
        if scheduled.get("ok"):
            flash(
                request,
                f'Campaign scheduled for {scheduled["campaign"]["scheduled_at"]} (UTC): {campaign_label}.',
                "success",
            )
        else:
            error = scheduled.get("error", "The campaign could not be scheduled.")
            if error == "scheduled_at is required":
                error = "Choose a date and time for the campaign."
            flash(request, error, "danger")
    else:
        flash(request, f"Campaign draft created: {campaign_label}.", "success")

    return _campaign_redirect(request, filters, campaign["id"])


@router.post("/admin/campaigns/{campaign_id}/send")
async def admin_send_campaign(request: Request, campaign_id: int, user: AdminDep):
    filters = _campaign_filter_state(request)
    result = campaigns.send_campaign(user.id, campaign_id)
    if result.get("ok"):
        flash(
            request,
            "Campaign notification processing completed. Eligible alumni receive website notifications; enabled email delivery is best-effort and does not confirm inbox receipt.",
            "success",
        )
    else:
        flash(
            request,
            result.get("error", "The campaign could not be sent."),
            "danger",
        )
    return _redirect(request, "admin_campaigns_view", filters)


@router.post("/admin/campaigns/{campaign_id}/schedule")
async def admin_schedule_campaign(
    request: Request,
    campaign_id: int,
    user: AdminDep,
    scheduled_at: str = Form(default=""),
):
    filters = _campaign_filter_state(request)
    result = campaigns.schedule_campaign(
        user.id, campaign_id, scheduled_at=scheduled_at
    )
    if result.get("ok"):
        scheduled = result["campaign"]["scheduled_at"]
        flash(request, f"Campaign scheduled for {scheduled} (UTC).", "success")
    else:
        flash(
            request,
            result.get("error", "The campaign could not be scheduled."),
            "danger",
        )
    return _redirect(request, "admin_campaigns_view", filters)
