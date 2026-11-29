import secrets
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.auth import get_current_user, handle_not_logged_in
from app.config import settings
from app.models import User
from app.routers import login, receipts
from app.services.seed import seed_demo_users
from app.templating import BASE_DIR, templates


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

app.include_router(login.router)
app.include_router(receipts.router)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.get("/health")
def health():
    # Reporting the extractor also proves that env vars reach the app (e.g. through compose).
    return {"status": "ok", "extractor": settings.extractor}


@app.get("/")
def index(request: Request, user: User = Depends(get_current_user)):
    return templates.TemplateResponse(request, "index.html", {"extractor": settings.extractor, "user": user})
