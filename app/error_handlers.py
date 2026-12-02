"""What an error looks like to the caller. The same rule as the 401 handler in auth.py: a browser (which
asks for text/html) gets a page, and everything else (scripts, the test client) keeps getting JSON.

Errors from forms that can be shown again with the person's typing (ValidationFailed on a receipt, a
refused upload) are handled in their own routes, because they need that page's context."""

from fastapi import Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.services.workflow import InvalidTransition, PermissionDenied, ValidationFailed
from app.templating import flash, templates, wants_html


def error_page(request: Request, status_code: int, message: str):
    # No sidebar here: finding the logged-in user would need a database session inside an error handler.
    return templates.TemplateResponse(
        request, "error.html", {"status": status_code, "message": message}, status_code=status_code
    )


async def handle_http_error(request: Request, exc: StarletteHTTPException):
    if wants_html(request):
        return error_page(request, exc.status_code, str(exc.detail))
    return await http_exception_handler(request, exc)


async def handle_request_validation_error(request: Request, exc: RequestValidationError):
    if wants_html(request):
        return error_page(request, 422, "The request was incomplete or malformed.")
    return await request_validation_exception_handler(request, exc)


async def handle_invalid_transition(request: Request, exc: InvalidTransition):
    """The receipt is not in a status that allows this (for example a second tab already submitted it).
    A browser goes back to the receipt, which shows its current status, with a message."""
    message = "That action is not possible for this receipt in its current status. The page shows its current state."
    if wants_html(request):
        flash(request, message)
        receipt_id = request.path_params.get("receipt_id")
        return RedirectResponse(f"/receipts/{receipt_id}" if receipt_id else "/", status_code=303)
    return JSONResponse({"detail": str(exc)}, status_code=409)


async def handle_permission_denied(request: Request, exc: PermissionDenied):
    if wants_html(request):
        return error_page(request, 403, "You are not allowed to do that.")
    return JSONResponse({"detail": str(exc)}, status_code=403)


async def handle_validation_failed(request: Request, exc: ValidationFailed):
    """Routes that show a form catch ValidationFailed themselves; this is for one that gets out."""
    if wants_html(request):
        return error_page(request, 422, " ".join(exc.problems))
    return JSONResponse({"detail": exc.problems}, status_code=422)
