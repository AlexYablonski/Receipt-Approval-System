import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from app import error_handlers
from app.auth import handle_not_logged_in
from app.config import settings
from app.routers import employee, login, manager, receipts
from app.services.seed import seed_demo_users
from app.services.workflow import InvalidTransition, PermissionDenied, ValidationFailed
from app.templating import BASE_DIR


@asynccontextmanager
async def lifespan(app: FastAPI):
    seed_demo_users()
    yield


app = FastAPI(title="Receipt Approval System", lifespan=lifespan)

# The key that signs the login cookie is generated fresh every time the app starts, on purpose: no secret
# is stored in the repository and there is no setup step. The cost is that a restart logs everyone out,
# and that it only works with one server process (a second process would have a different key).
# The cookie is sent only over HTTPS (browsers also accept it for http://localhost), and not on requests
# started by other sites (SameSite=Lax, which is also the app's protection against CSRF); the session
# middleware always marks it HttpOnly, so page scripts cannot read it. See the README.
app.add_middleware(
    SessionMiddleware,
    secret_key=secrets.token_urlsafe(32),
    max_age=settings.session_max_age_seconds,
    same_site="lax",
    https_only=True,
)
app.add_exception_handler(401, handle_not_logged_in)
# A handler registered for a status code (401 above) wins over one registered for the class, so every other
# HTTP error, and the workflow's own errors, get the browser-page-or-JSON treatment in error_handlers.py.
app.add_exception_handler(StarletteHTTPException, error_handlers.handle_http_error)
app.add_exception_handler(RequestValidationError, error_handlers.handle_request_validation_error)
app.add_exception_handler(InvalidTransition, error_handlers.handle_invalid_transition)
app.add_exception_handler(PermissionDenied, error_handlers.handle_permission_denied)
app.add_exception_handler(ValidationFailed, error_handlers.handle_validation_failed)

app.include_router(login.router)
app.include_router(receipts.router)
app.include_router(employee.router)
app.include_router(manager.router)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.get("/health")
def health():
    # Reporting the extractor also proves that env vars reach the app (e.g. through compose).
    return {"status": "ok", "extractor": settings.extractor}
