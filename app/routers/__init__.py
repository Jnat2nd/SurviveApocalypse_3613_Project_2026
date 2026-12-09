from fastapi import APIRouter
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from app.utilities.flash import get_flashed_messages
from jinja2 import Environment, FileSystemLoader
from app.config import get_settings
from app.services import profiles as profile_service


template_env = Environment(loader = FileSystemLoader("app/templates",), )
template_env.globals['get_flashed_messages'] = get_flashed_messages
template_env.globals['onesignal_app_id'] = lambda: get_settings().onesignal_app_id
template_env.globals['avatar_url'] = profile_service.avatar_url
template_env.globals['user_initials'] = profile_service.initials
template_env.globals['user_label'] = profile_service.display_label
templates = Jinja2Templates(env=template_env)
static_files = StaticFiles(directory="app/static")

router = APIRouter(tags=["Jinja Based Endpoints"], include_in_schema=get_settings().env.lower() in ["dev","development"])
api_router = APIRouter(tags=["API Endpoints"], prefix="/api")

from . import (
    index,
    login,
    register,
    admin_home,
    user_home,
    users,
    logout,
    server_config,
    accommodation,
    landlord_listing,
    messaging,
    notifications,
    profile,
)

api_router.include_router(accommodation.router)