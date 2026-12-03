# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
#
# This file is included in the final Docker image and can be overridden when
# deploying the image to prod. Settings configured here are intended for use in local
# development environments. Also note that superset_config_docker.py is imported
# as a final step as a means to override "defaults" configured here
#
import ast
import logging
import os
import urllib.parse
import urllib.request
from datetime import timedelta
from typing import Optional
from pathlib import Path

from cachelib.file import FileSystemCache
from celery.schedules import crontab

logger = logging.getLogger()



def get_env_variable(var_name: str, default: Optional[str] = None) -> str:
    """Get the environment variable or raise exception."""
    try:
        return os.environ[var_name]
    except KeyError:
        if default is not None:
            return default
        else:
            error_msg = "The environment variable {} was missing, abort...".format(
                var_name
            )
            raise EnvironmentError(error_msg)


# ---------------------------------------------------------------------------------------------
# Brand logo (S5.15, NFR-20). APP_ICON is the URL of the brand's logo. The image never writes
# below /app/superset/: each process downloads the logo into memory, and the route
# BRAND_LOGO_ROUTE (installed by FLASK_APP_MUTATOR below) serves it from the BI origin. The
# logo stays same-origin, so the default Content-Security-Policy (img-src 'self') allows it.
# Superset 7 reads the navbar logo from the theme token brandLogoUrl, not from APP_ICON, so this
# section sets the token in THEME_DEFAULT and THEME_DARK. A theme that an admin selects as the
# system default in the UI overrides these tokens. If the download fails, the navbar shows the
# product logo (below). rig/logo-check.sh proves it on each build.
# ---------------------------------------------------------------------------------------------
BRAND_LOGO_ROUTE = "/franops/brand-logo"
_BRAND_LOGO_TYPES = frozenset(
    {"image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml", "image/x-icon",
     "image/vnd.microsoft.icon"}
)
_BRAND_LOGO_MAX_BYTES = 2 * 1024 * 1024
_brand_logo: Optional[tuple] = None  # (bytes, content type) after a good download


def fetch_brand_logo(logo_url: str, timeout: float = 10.0) -> Optional[tuple]:
    """Download the logo into memory. Return (bytes, content type), or None on a failure."""
    import mimetypes

    try:
        # The User-Agent lets an operator allow this fetch in Cloudflare or WAF rules.
        request = urllib.request.Request(logo_url, headers={"User-Agent": "Superset-Logo-Fetcher/1.0"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            content_type = (response.headers.get_content_type() or "").lower()
            body = response.read(_BRAND_LOGO_MAX_BYTES + 1)
        if content_type not in _BRAND_LOGO_TYPES:
            # A server can send a generic type for a file. Then the type comes from the URL path.
            guessed, _ = mimetypes.guess_type(urllib.parse.urlsplit(logo_url).path)
            content_type = (guessed or "").lower()
        if content_type not in _BRAND_LOGO_TYPES:
            logger.error("APP_ICON %s is not an image (type %r); using the default logo", logo_url, content_type)
            return None
        if not body or len(body) > _BRAND_LOGO_MAX_BYTES:
            logger.error("APP_ICON %s is empty or larger than %d bytes", logo_url, _BRAND_LOGO_MAX_BYTES)
            return None
        return body, content_type
    except Exception as e:  # noqa: BLE001 - a bad logo must not stop the start
        logger.error("Failed to download logo from %s: %s", logo_url, e)
        return None


app_logo_url = get_env_variable("APP_ICON", "").strip()

if app_logo_url:
    _brand_logo = fetch_brand_logo(app_logo_url)
    if _brand_logo:
        logger.info("APP_ICON %s is served at %s", app_logo_url, BRAND_LOGO_ROUTE)
    else:
        logger.warning("Failed to download APP_ICON, using the product logo")


# ---------------------------------------------------------------------------------------------
# Product brand: Savantly BI (design/bi-image.md, NFR-20). Two layers:
#   1. The product layer is in the image: the name, the logo for the light and the dark theme,
#      the favicon, the loading spinner and the primary colors. The files are in
#      /app/savantly_brand/, outside the superset package, and PRODUCT_BRAND_ROUTE serves them
#      from memory on the BI origin, so the default Content-Security-Policy allows them.
#   2. The brand layer comes from APP_ICON (above). When the brand logo downloads, it takes the
#      navbar, and the product name shows beside it (LOGO_RIGHT_TEXT).
# APP_NAME overrides the product name, BI_COLOR_PRIMARY and BI_COLOR_PRIMARY_DARK override the
# colors, and BI_PRODUCT_BRAND=false turns the product layer off (Superset's own look).
# The themes come from this file only: ENABLE_UI_THEME_ADMINISTRATION is off, so an admin cannot
# select another theme in the UI (BI_THEME_ADMIN=true turns it on). rig/logo-check.sh proves it.
# ---------------------------------------------------------------------------------------------
def _flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    return default if value is None else value.strip().lower() in ("1", "true", "yes", "on")


PRODUCT_BRAND = _flag("BI_PRODUCT_BRAND", True)
PRODUCT_BRAND_ROUTE = "/savantly/brand"
_PRODUCT_BRAND_DIR = Path(__file__).with_name("savantly_brand")
_PRODUCT_BRAND_TYPES = {".svg": "image/svg+xml", ".png": "image/png"}
_product_brand_files: dict = {}  # file name -> (bytes, content type)

# Three bars that rise in turn. SMIL only: no script and no style element.
PRODUCT_SPINNER_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="56" height="56" '
    'role="img" aria-label="Loading">'
    + "".join(
        f'<rect x="{x}" y="18" width="9" height="32" rx="2" fill="#04e5e5">'
        f'<animate attributeName="height" values="12;32;12" dur="1s" begin="{delay}s" '
        f'repeatCount="indefinite"/>'
        f'<animate attributeName="y" values="38;18;38" dur="1s" begin="{delay}s" '
        f'repeatCount="indefinite"/></rect>'
        for x, delay in ((14, 0), (27.5, 0.15), (41, 0.3))
    )
    + "</svg>"
)


def load_product_brand(folder: Path) -> dict:
    """Read each brand file into memory. A missing folder gives {}: the config then uses Superset's look."""
    files = {}
    if folder.is_dir():
        for path in sorted(folder.iterdir()):
            content_type = _PRODUCT_BRAND_TYPES.get(path.suffix)
            if content_type and path.is_file():
                files[path.name] = (path.read_bytes(), content_type)
    return files


def _theme(base_theme: dict, tokens: dict) -> dict:
    """A new theme dict: a copy of base_theme with tokens. base_theme stays unchanged."""
    import copy

    theme = copy.deepcopy(base_theme)
    theme.setdefault("token", {}).update(tokens)
    return theme


if PRODUCT_BRAND:
    _product_brand_files = load_product_brand(_PRODUCT_BRAND_DIR)
    if not {"logo-light.svg", "logo-dark.svg", "mark.svg"} <= set(_product_brand_files):
        logger.error("The product brand files are missing in %s; using Superset's look", _PRODUCT_BRAND_DIR)
        PRODUCT_BRAND = False

_light_tokens: dict = {}
_dark_tokens: dict = {}
if PRODUCT_BRAND:
    APP_NAME = get_env_variable("APP_NAME", "Savantly BI").strip() or "Savantly BI"
    _primary = get_env_variable("BI_COLOR_PRIMARY", "#007c7c")  # 5.0:1 against white text
    _primary_dark = get_env_variable("BI_COLOR_PRIMARY_DARK", "#04e5e5")  # 11.9:1 against #121212
    APP_ICON = f"{PRODUCT_BRAND_ROUTE}/logo-light.svg"
    _light_tokens = {
        "brandLogoUrl": f"{PRODUCT_BRAND_ROUTE}/logo-light.svg",
        "brandLogoAlt": APP_NAME,
        "brandLogoHeight": "28px",
        "brandSpinnerSvg": PRODUCT_SPINNER_SVG,
        "colorPrimary": _primary,
        "colorLink": _primary,
    }
    _dark_tokens = {
        **_light_tokens,
        "brandLogoUrl": f"{PRODUCT_BRAND_ROUTE}/logo-dark.svg",
        "colorPrimary": _primary_dark,
        "colorLink": _primary_dark,
        # The bright primary needs dark text on a solid fill, such as a primary button.
        "colorTextLightSolid": "#121212",
    }
    FAVICONS = [
        {"href": f"{PRODUCT_BRAND_ROUTE}/mark.svg", "type": "image/svg+xml"},
        {"href": f"{PRODUCT_BRAND_ROUTE}/favicon-32.png", "type": "image/png", "sizes": "32x32"},
        {"href": f"{PRODUCT_BRAND_ROUTE}/apple-touch-icon.png", "rel": "apple-touch-icon",
         "type": "image/png", "sizes": "180x180"},
    ]
    EMAIL_REPORTS_SUBJECT_PREFIX = f"[{APP_NAME}] "
    EMAIL_REPORTS_CTA = f"Explore in {APP_NAME}"

if _brand_logo:
    # Do not set APP_ICON to None: Superset's "show_watermark" check then fails.
    APP_ICON = BRAND_LOGO_ROUTE
    _brand_tokens = {"brandLogoUrl": BRAND_LOGO_ROUTE, "brandLogoAlt": "Logo", "brandLogoHeight": "24px"}
    _light_tokens = {**_light_tokens, **_brand_tokens}
    _dark_tokens = {**_dark_tokens, **_brand_tokens}
    if PRODUCT_BRAND:
        LOGO_RIGHT_TEXT = APP_NAME

if _light_tokens:
    from superset.config import _THEME_DARK_BASE, _THEME_DEFAULT_BASE  # noqa: E402

    THEME_DEFAULT = _theme(_THEME_DEFAULT_BASE, _light_tokens)
    THEME_DARK = _theme(_THEME_DARK_BASE, _dark_tokens)

ENABLE_UI_THEME_ADMINISTRATION = _flag("BI_THEME_ADMIN", False)


import json
import urllib.error
import urllib.parse
from superset.security import SupersetSecurityManager

# Env values are strings: "false" was truthy before this check existed.
enable_oauth = str(get_env_variable("OAUTH_ENABLED", "false")).strip().lower() in ("1", "true", "yes")

# ---------------------------------------------------------------------------------------------
# Web authentication (S5.2, design/bi-image.md section 1): one generic OpenID Connect provider.
# The image reads the provider from its discovery document, so it holds no code for one
# provider. The provider gives the identity only. The BI role comes from the FranOps `userinfo`
# endpoint at login (spike T-5 check 2: the provider's tokens carry no role).
# ---------------------------------------------------------------------------------------------
if enable_oauth:
    # OIDC_ISSUER is the name in design/bi-image.md; OAUTH_ISSUER is the name of earlier deploys.
    oauth_issuer = (os.environ.get("OIDC_ISSUER") or get_env_variable("OAUTH_ISSUER")).rstrip("/")
    oauth_name = get_env_variable("OAUTH_NAME", "oidc")
    oauth_client_id = os.environ.get("OIDC_CLIENT_ID") or get_env_variable("OAUTH_CLIENT_ID")
    oauth_client_secret = get_env_variable("OAUTH_CLIENT_SECRET")
    oauth_token_key = get_env_variable("OAUTH_TOKEN_KEY", "access_token")
    # `openid` must stay in the scope: without it, the provider sends no ID token and Authlib
    # verifies none.
    oauth_scope = get_env_variable("OAUTH_SCOPE", "openid email profile")
    # The discovery document gives the authorize, token, userinfo, and JWKS endpoints. Authlib
    # reads it at the first login, not at start.
    oauth_server_metadata_url = get_env_variable(
        "OAUTH_SERVER_METADATA_URL", f"{oauth_issuer}/.well-known/openid-configuration"
    )

    from flask_appbuilder.security.manager import AUTH_OAUTH
    AUTH_TYPE = AUTH_OAUTH

    oauth_remote_app = {
        "api_base_url": oauth_issuer,
        "client_id": oauth_client_id,
        "client_secret": oauth_client_secret,
        "client_kwargs": {"scope": oauth_scope},
        "server_metadata_url": oauth_server_metadata_url,
    }
    # Optional overrides of the discovery document. Leave them unset for a provider whose
    # discovery document is correct.
    for _env, _key in (
        ("OAUTH_AUTHORIZATION_ENDPOINT", "authorize_url"),
        ("OAUTH_TOKEN_ENDPOINT", "access_token_url"),
        ("OAUTH_JWKS_URI", "jwks_uri"),
    ):
        if os.environ.get(_env):
            oauth_remote_app[_key] = os.environ[_env]

    OAUTH_PROVIDERS = [
        {
            "name": oauth_name,
            "token_key": oauth_token_key,
            "icon": "fa-address-card",
            "remote_app": oauth_remote_app,
        }
    ]


def _env_flag(name: str, default: bool = False) -> bool:
    """A boolean from the environment. Only 1, true, yes, or on (any case) is true."""
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


# The service account of the guest-token broker (S5.8, T-4, decided 2026-11-16). Under OAuth,
# the API login with the `db` provider accepts this account only, and only while its one role
# is GUEST_ISSUER_ROLE. FranOps stores the same username in its BI connection.
BI_SERVICE_USERNAME = get_env_variable("BI_SERVICE_USERNAME", "franops_guest_issuer")
GUEST_ISSUER_ROLE = get_env_variable("GUEST_ISSUER_ROLE", "GuestIssuer")


def service_login_allowed(user, service_username: str, issuer_role: str) -> bool:
    """True when `user` may log in through the API with a password under OAuth.

    The user must be the service account, and its roles must be the issuer role and nothing
    else. A second role (Admin, for example) would make the password login a way around OAuth
    for that role, so it refuses the account.
    """
    if user is None or user.username != service_username:
        return False
    return [role.name for role in user.roles] == [issuer_role]


class LoginRefused(Exception):
    """The OAuth login is refused. FAB catches it, logs its text, and shows the login page.

    The text names the reason only. It never holds an email, a token, or the API key.
    """


# The BI role that the FranOps `userinfo` endpoint returns, mapped to the Superset role key.
# AUTH_ROLES_MAPPING maps the key to the Superset role. Each other value refuses the login.
# `ADMIN` (the FranOps org admin) gets Admin on the web login, so that a person can make the first
# API key in BI under OAuth (S5.10, item 68). MCP accepts `HQ` only (S7.1).
FRANOPS_BI_ROLES = {"HQ": "HQ", "ADMIN": "ADMIN"}
MCP_ROLE_KEY = "HQ"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib sends the Authorization header on to a redirect target, so a redirect is refused:
    FRANOPS_URL must name the host that answers."""

    def redirect_request(self, *args, **kwargs):
        return None


_franops_opener = urllib.request.build_opener(_NoRedirect)


def franops_bi_role(sub: str) -> dict:
    """Ask FranOps for the BI role of the provider's user `sub`.

    GET {FRANOPS_URL}/api/data/bi/userinfo?sub=<sub>, with FRANOPS_BI_API_KEY as the Bearer
    (a key whose only scope is `data_bi:userinfo`). Returns the answer as a dict. Raises
    LoginRefused when the configuration is missing, when FranOps does not answer 200 in
    FRANOPS_TIMEOUT_SECONDS (a redirect included), or when the answer is not a JSON object.
    """
    base = os.environ.get("FRANOPS_URL", "").strip().rstrip("/")
    key = os.environ.get("FRANOPS_BI_API_KEY", "").strip()
    if not base or not key:
        raise LoginRefused("FRANOPS_URL or FRANOPS_BI_API_KEY is not set")
    try:
        timeout = float(os.environ.get("FRANOPS_TIMEOUT_SECONDS", "5"))
    except ValueError:
        timeout = 5.0
    url = f"{base}/api/data/bi/userinfo?{urllib.parse.urlencode({'sub': sub})}"
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            # Some edges refuse the default Python-urllib agent (spike T-5).
            "User-Agent": "franops-bi-login/1",
        },
    )
    try:
        with _franops_opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                raise LoginRefused(f"FranOps userinfo answered {response.status}")
            body = json.loads(response.read() or b"null")
    except urllib.error.HTTPError as err:
        raise LoginRefused(f"FranOps userinfo answered {err.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        reason = getattr(err, "reason", err)
        raise LoginRefused(f"FranOps userinfo did not answer: {type(reason).__name__}") from None
    except ValueError:
        raise LoginRefused("FranOps userinfo answered with no JSON") from None
    if not isinstance(body, dict):
        raise LoginRefused("FranOps userinfo answered with no JSON object")
    return body


def oidc_user_info(claims: dict, franops: dict) -> dict:
    """The FAB userinfo of one login, from the provider's claims and the FranOps answer.

    The claims are those of the verified ID token (or of the provider's userinfo). They need
    `sub`. The username is `oidc:<sub>`. `email`, `given_name`, and `family_name` are used when
    present; `name` fills the first name when `given_name` is absent. `preferred_username` is
    never read. A FranOps role that is not in FRANOPS_BI_ROLES (`NONE`, for a franchisee)
    refuses the login.
    """
    sub = claims.get("sub")
    role_key = FRANOPS_BI_ROLES.get(str(franops.get("biRole", "")))
    if role_key is None:
        raise LoginRefused(f"FranOps biRole {str(franops.get('biRole'))[:16]!r} has no BI access")
    email = claims.get("email") or franops.get("email") or ""
    first_name = claims.get("given_name") or claims.get("name") or ""
    return {
        "username": f"oidc:{sub}",
        "email": email,
        "first_name": first_name,
        "last_name": claims.get("family_name") or "",
        "role_keys": [role_key],
    }


def refuse_taken_email(sm, userinfo: dict) -> None:
    """Raise LoginRefused when another Superset user has the email of `userinfo`.

    ab_user.email is unique. FAB's insert of a second user with the same email fails, and FAB
    logs the database error, which holds the email. The web login and the MCP resolver refuse
    first.
    """
    if userinfo["email"]:
        holder = sm.find_user(email=userinfo["email"])
        if holder is not None and holder.username != userinfo["username"]:
            raise LoginRefused("another Superset user has the same email")


class FranopsSecurityManager(SupersetSecurityManager):
    """The security manager of each mode. OAuth mode adds CustomSsoSecurityManager on top."""

    # The roles endpoint (S5.9, franops_api.py) is for Admin only: `superset init` gives Alpha
    # and Gamma each permission of a view that is not in this set.
    ADMIN_ONLY_VIEW_MENUS = SupersetSecurityManager.ADMIN_ONLY_VIEW_MENUS | {"FranopsRoles"}


class CustomSsoSecurityManager(FranopsSecurityManager):
    def auth_user_db(self, username, password):
        """Under OAuth, the API password login is open to the service account only (S5.8).

        AUTH_API_LOGIN_ALLOW_MULTIPLE_PROVIDERS opens the `db` login to each user with a
        password (T-4). This check closes it again for each user except the service account.
        The password check of the parent still runs for the service account.
        """
        user = super().auth_user_db(username, password)
        if user is not None and not service_login_allowed(user, BI_SERVICE_USERNAME, GUEST_ISSUER_ROLE):
            logger.warning("api db login refused under oauth: %s is not the service account", user.username)
            return None
        return user

    def oauth_user_info(self, provider, response=None):
        """The user of one OAuth login (S5.2). Raises LoginRefused to refuse it.

        FAB passes the user info that this returns to auth_user_oauth outside its error handler,
        so a refusal raises: a None here would be a server error. FAB catches the exception in
        the callback, logs its text, and shows the login page with a message.

        Nothing here logs the claims, the email, a token, or the API key.
        """
        # Authlib verifies the ID token (signature from the provider's JWKS, issuer, audience,
        # nonce, expiry) and stores its claims in response["userinfo"].
        claims = (response or {}).get("userinfo")
        if not claims:
            # No ID token: the provider's userinfo endpoint, called with the access token.
            claims = self.appbuilder.sm.oauth_remotes[provider].userinfo()
        sub = str((claims or {}).get("sub") or "").strip()
        if not sub:
            raise LoginRefused("the provider's claims have no sub")
        try:
            userinfo = oidc_user_info(dict(claims), franops_bi_role(sub))
            refuse_taken_email(self, userinfo)
        except LoginRefused as err:
            logger.warning("oauth login refused: provider=%s sub=%s: %s", provider, sub, err)
            raise
        logger.info("oauth login: provider=%s sub=%s role_keys=%s", provider, sub, userinfo["role_keys"])
        return userinfo


SECRET_KEY = get_env_variable("SECRET_KEY")

# This will make sure the redirect_uri is properly computed, even with SSL offloading
ENABLE_PROXY_FIX = get_env_variable("ENABLE_PROXY_FIX", False)

# The metadata database. A deployment gives the whole connection string in
# SQLALCHEMY_DATABASE_URI, from the vault secret bi-metadata-dsn (design/bi-image.md). Without
# it, the image builds the string from DB_DIALECT, DB_USER, DB_PASSWORD, DB_HOST, DB_PORT and
# DB_NAME, as the rig and docker-compose do.
SQLALCHEMY_DATABASE_URI = os.environ.get("SQLALCHEMY_DATABASE_URI", "").strip()
if not SQLALCHEMY_DATABASE_URI:
    SQLALCHEMY_DATABASE_URI = "%s://%s:%s@%s:%s/%s" % (
        get_env_variable("DB_DIALECT"),
        get_env_variable("DB_USER"),
        get_env_variable("DB_PASSWORD"),
        get_env_variable("DB_HOST"),
        get_env_variable("DB_PORT"),
        get_env_variable("DB_NAME"),
    )

# Redis serves Celery only (alerts, reports, async queries). A deployment that runs no Celery
# worker sets no Redis, and the web process never connects to the placeholder host.
REDIS_PROTOCOL = get_env_variable("REDIS_PROTOCOL", "redis")
REDIS_HOST = get_env_variable("REDIS_HOST", "redis.invalid")
REDIS_PORT = get_env_variable("REDIS_PORT", "6379")
REDIS_CELERY_DB = get_env_variable("REDIS_CELERY_DB", "0")
REDIS_RESULTS_DB = get_env_variable("REDIS_RESULTS_DB", "1")

RESULTS_BACKEND = FileSystemCache("/app/superset_home/sqllab")


class CeleryConfig(object):
    BROKER_URL = f"{REDIS_PROTOCOL}://{REDIS_HOST}:{REDIS_PORT}/{REDIS_CELERY_DB}"
    CELERY_IMPORTS = ("superset.sql_lab", "superset.tasks")
    CELERY_RESULT_BACKEND = f"{REDIS_PROTOCOL}://{REDIS_HOST}:{REDIS_PORT}/{REDIS_RESULTS_DB}"
    CELERYD_LOG_LEVEL = "DEBUG"
    CELERYD_PREFETCH_MULTIPLIER = 1
    CELERY_ACKS_LATE = False
    CELERYBEAT_SCHEDULE = {
        "reports.scheduler": {
            "task": "reports.scheduler",
            "schedule": crontab(minute="*", hour="*"),
        },
        "reports.prune_log": {
            "task": "reports.prune_log",
            "schedule": crontab(minute=10, hour=0),
        },
    }


CELERY_CONFIG = CeleryConfig

FEATURE_FLAGS = {
    "ENABLE_TEMPLATE_PROCESSING": get_env_variable('ENABLE_TEMPLATE_PROCESSING', True),
    "DASHBOARD_NATIVE_FILTERS": get_env_variable('DASHBOARD_NATIVE_FILTERS', True),
    "ALERT_REPORTS": True,
    # The `draft` and `certified` tags (bi-image.md, S5.5). Off, an import writes no tag.
    "TAGGING_SYSTEM": True,
}
ALERT_REPORTS_NOTIFICATION_DRY_RUN = True
WEBDRIVER_BASEURL = "http://superset:8088/"
# The base URL for the email report hyperlinks.
WEBDRIVER_BASEURL_USER_FRIENDLY = WEBDRIVER_BASEURL

SQLLAB_CTAS_NO_LIMIT = True

# Will allow user self registration, allowing to create Flask users from Authorized User
AUTH_USER_REGISTRATION = get_env_variable("AUTH_USER_REGISTRATION", True)

# The default user self registration role
AUTH_USER_REGISTRATION_ROLE = get_env_variable("AUTH_USER_REGISTRATION_ROLE", "Public")
# Superset 6.x reads this on /login/ whenever registration is on and auth is not OAuth (apache/superset#39364);
# the default config does not define it, so DB-auth mode 500s without this. Empty = no captcha.
RECAPTCHA_PUBLIC_KEY = ""

CUSTOM_SECURITY_MANAGER = FranopsSecurityManager
if enable_oauth:
    CUSTOM_SECURITY_MANAGER = CustomSsoSecurityManager
    # S5.2: an OAuth user is created at the first login, and its roles are set again at each
    # login from the FranOps answer (`role_keys`). These are fixed under OAuth: the env value
    # of AUTH_USER_REGISTRATION is a string, and "false" would be truthy.
    AUTH_USER_REGISTRATION = True
    AUTH_ROLES_MAPPING = {"HQ": ["HQ"], "ADMIN": ["Admin"]}
    AUTH_ROLES_SYNC_AT_LOGIN = True
    # FAB adds the registration role to each OAuth user. `Public` holds no permission (the
    # lockdown check reads it), so the registration role grants nothing.
    AUTH_USER_REGISTRATION_ROLE = "Public"
    # The broker logs in with the `db` provider while web login is OAuth (T-4). The flag and
    # the auth_user_db limit above are set together, and only here: without the limit, the
    # flag opens the API login to each user with a password.
    AUTH_API_LOGIN_ALLOW_MULTIPLE_PROVIDERS = True

# ---------------------------------------------------------------------------------------------
# Embedding (S5.8, design/bi-image.md section 3). EMBEDDED_SUPERSET=true turns it on, and it
# then needs GUEST_TOKEN_JWT_SECRET and FRANOPS_ORIGIN. Off, the image behaves as before.
# ---------------------------------------------------------------------------------------------
# The guest role. `can_read` on Chart and Dashboard, and `datasource_access` on the scorecard
# datasets (T-4). Superset's default is Public, which holds no permission here.
GUEST_ROLE_NAME = "Embed"
GUEST_TOKEN_JWT_EXP_SECONDS = 300

embedding_enabled = _env_flag("EMBEDDED_SUPERSET")
FEATURE_FLAGS["EMBEDDED_SUPERSET"] = embedding_enabled
# No Redis on the rig: ALERT_REPORTS=false turns the reports scheduler off.
FEATURE_FLAGS["ALERT_REPORTS"] = _env_flag("ALERT_REPORTS", True)

# API keys (S5.10, item 57, chosen 2026-11-26). Under OAuth the `db` login accepts the service
# account only, so `franops-bi deploy` and `certify` reach BI with the API key of an Admin, over
# HTTPS from CI or a laptop, with no shell on the container. BI_API_KEYS=true turns them on. A
# user makes and revokes a key in BI; the view ApiKey is Admin only. MCP keeps API keys off
# (MCP_API_KEY_ENABLED below), so an MCP caller still needs an OIDC token.
FAB_API_KEY_ENABLED = _env_flag("BI_API_KEYS", False)
FEATURE_FLAGS["FAB_API_KEY_ENABLED"] = FAB_API_KEY_ENABLED

if embedding_enabled:
    import copy

    from superset.config import CORS_OPTIONS as _DEFAULT_CORS_OPTIONS  # noqa: E402
    from superset.config import TALISMAN_CONFIG as _DEFAULT_TALISMAN_CONFIG  # noqa: E402

    # Superset refuses to start with its default secret while embedding is on. A missing
    # variable stops the start here, with its name.
    GUEST_TOKEN_JWT_SECRET = get_env_variable("GUEST_TOKEN_JWT_SECRET")

    # The origins that may frame BI: FranOps, and each external host (FR-6.5), separated by
    # spaces or commas.
    embed_origins = [get_env_variable("FRANOPS_ORIGIN").strip()] + [
        origin for origin in get_env_variable("EMBED_ORIGINS", "").replace(",", " ").split() if origin
    ]
    for origin in embed_origins:
        if not origin.startswith(("https://", "http://")) or origin.count("/") != 2:
            raise EnvironmentError(f"embed origin {origin!r} must be a scheme and a host only")

    TALISMAN_CONFIG = copy.deepcopy(_DEFAULT_TALISMAN_CONFIG)
    TALISMAN_CONFIG["content_security_policy"]["frame-ancestors"] = ["'self'", *embed_origins]
    # frame-ancestors decides who may frame BI. X-Frame-Options SAMEORIGIN would block each
    # other origin in a browser that reads it first.
    TALISMAN_CONFIG["frame_options"] = None

    CORS_OPTIONS = copy.deepcopy(_DEFAULT_CORS_OPTIONS)
    CORS_OPTIONS["origins"] = [*CORS_OPTIONS.get("origins", []), *embed_origins]


# ---------------------------------------------------------------------------------------------
# MCP (S5.3, design/bi-image.md section 2). `superset mcp run` reads this section; the web
# process does not. Auth is always on: the MCP service does not start until MCP_JWKS_URI and
# MCP_JWT_AUDIENCE are set, so it never starts open.
# ---------------------------------------------------------------------------------------------
MCP_AUTH_ENABLED = True
# Each MCP caller has a token from the OIDC provider. No API key, no guest token, no fixed user.
MCP_API_KEY_ENABLED = False
MCP_EMBEDDED_GUEST_AUTH_ENABLED = False
MCP_DEV_USERNAME = None
# The OAuth clients whose tokens MCP accepts (item 53, NFR-6, chosen 2026-11-26). The provider
# gives the BI audience to each of its clients, so the audience alone admits any client. The
# resolver reads the token's `client_id`, else `azp`. An empty list refuses each token.
MCP_ALLOWED_CLIENT_IDS = frozenset(
    c for c in os.environ.get("MCP_ALLOWED_CLIENT_IDS", "").replace(",", " ").split() if c
)
MCP_JWT_ALGORITHM = "RS256"
# The provider's issuer, as for the web login. The JWKS URI is configuration, not derived from
# the issuer: the path differs from provider to provider.
MCP_JWT_ISSUER = (
    os.environ.get("MCP_JWT_ISSUER") or os.environ.get("OIDC_ISSUER") or os.environ.get("OAUTH_ISSUER") or ""
).rstrip("/") or None
MCP_JWKS_URI = os.environ.get("MCP_JWKS_URI") or None
# The BI URL: an MCP client sends `resource=<BI URL>` (RFC 8707), and the provider writes it into
# `aud` (spike T-5 check 3). Separate more than one value with spaces or commas.
_mcp_audience = [a for a in os.environ.get("MCP_JWT_AUDIENCE", "").replace(",", " ").split() if a]
MCP_JWT_AUDIENCE = (_mcp_audience[0] if len(_mcp_audience) == 1 else _mcp_audience) or None
# S5.12. FranOps names the BI scopes `bi:<action>`. Superset checks `superset:<action>` for each
# tool. The verifier requires `bi:read` on the token from the provider. Then the image removes each
# `superset:` scope of the token, and adds the Superset scope of each `bi:` scope in this map. The
# `bi:` scopes stay on the token, because fastmcp checks MCP_REQUIRED_SCOPES again on the result.
# Add a later `bi:` scope to this map.
BI_SCOPE_TO_SUPERSET = {"bi:read": "superset:read", "bi:write": "superset:write"}
MCP_REQUIRED_SCOPES = ["bi:read"]


def bi_scopes_to_superset(scopes) -> list:
    """The token's scopes with no `superset:` scope of the provider, plus the mapped scopes."""
    kept = [str(s) for s in scopes if not str(s).startswith("superset:")]
    return kept + [BI_SCOPE_TO_SUPERSET[s] for s in kept if s in BI_SCOPE_TO_SUPERSET]


def mcp_auth_factory(app):
    """MCP_AUTH_FACTORY: Superset's default JWT verifier, with the scope map of S5.12.

    The MCP service does not start when the default factory gives a different verifier. A
    composite verifier (API key or guest token) would apply the map to scopes that do not come
    from the provider.
    """
    from fastmcp.server.auth.providers.jwt import JWTVerifier
    from superset.mcp_service.mcp_config import create_default_mcp_auth_factory, MCPAuthConfigError

    verifier = create_default_mcp_auth_factory(app)
    if not isinstance(verifier, JWTVerifier):
        raise MCPAuthConfigError(f"the BI scope map needs a JWTVerifier, not {type(verifier).__name__}")
    if list(verifier.required_scopes or []) != MCP_REQUIRED_SCOPES:
        raise MCPAuthConfigError("the JWT verifier does not require MCP_REQUIRED_SCOPES")
    verify = verifier.verify_token

    async def verify_token(token):
        access = await verify(token)
        if access is None:
            return None
        scopes = bi_scopes_to_superset(access.scopes or [])
        # With no Superset scope, Superset skips the per-tool scope check. Refuse the token instead.
        if not any(s.startswith("superset:") for s in scopes):
            return None
        return access.model_copy(update={"scopes": scopes})

    verifier.verify_token = verify_token
    if not MCP_BASE_URL:
        return verifier
    # S5.13. RemoteAuthProvider publishes the RFC 9728 document at
    # /.well-known/oauth-protected-resource/mcp, and names it in the 401 of /mcp, so that a client
    # finds the provider. It checks each token with the verifier above. It serves no client
    # registration and no authorization-server metadata: the provider serves those.
    from fastmcp.server.auth import RemoteAuthProvider
    from mcp.server.auth.routes import cors_middleware
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    if not MCP_JWT_ISSUER:
        raise MCPAuthConfigError("MCP_BASE_URL needs MCP_JWT_ISSUER, the authorization server")

    class ExactIssuerProvider(RemoteAuthProvider):
        """RemoteAuthProvider whose document names the issuer exactly as configured (item 89).

        fastmcp writes each authorization server through pydantic's AnyHttpUrl, which adds a `/`
        to a URL with no path. A client compares that entry with the provider's `issuer` as an
        exact string (RFC 8414 3.3), so the document must keep the issuer's own spelling.
        """

        def get_routes(self, mcp_path=None):
            routes = super().get_routes(mcp_path)
            body = {
                "resource": str(self._get_resource_url(mcp_path)),
                "authorization_servers": [MCP_JWT_ISSUER],
                "scopes_supported": MCP_SCOPES_SUPPORTED,
                "bearer_methods_supported": ["header"],
                "resource_name": MCP_RESOURCE_NAME,
            }

            async def metadata(request):
                return JSONResponse(body, headers={"Cache-Control": "public, max-age=3600"})

            return [
                Route(r.path, endpoint=cors_middleware(metadata, ["GET", "OPTIONS"]), methods=["GET", "OPTIONS"])
                if isinstance(r, Route) and r.path.startswith("/.well-known/oauth-protected-resource")
                else r
                for r in routes
            ]

    return ExactIssuerProvider(
        token_verifier=verifier,
        authorization_servers=[MCP_JWT_ISSUER],
        base_url=MCP_BASE_URL,
        scopes_supported=MCP_SCOPES_SUPPORTED,
        resource_name=MCP_RESOURCE_NAME,
    )


# S5.13. The public URL of BI, with no path: the resource is <MCP_BASE_URL>/mcp. Not set, the MCP
# service publishes no resource metadata.
MCP_BASE_URL = os.environ.get("MCP_BASE_URL", "").strip().rstrip("/") or None
# The scopes that a client asks the provider for. `openid` and `offline_access` give a refresh
# token from a provider that issues one; `bi:write` lets HQ make a chart.
MCP_SCOPES_SUPPORTED = ["openid", "offline_access", "bi:read", "bi:write"]
MCP_RESOURCE_NAME = os.environ.get("MCP_RESOURCE_NAME", "FranOps BI")
MCP_AUTH_FACTORY = mcp_auth_factory
# Spike B-2 step 8. The setting is global, so HQ loses these tools too. It includes the three
# tools of decision D-8 (execute_sql, create_virtual_dataset, create_dataset). S5.14 (item 54)
# adds manage_dashboard_certification: Superset's badge follows the tag `certified`, which only
# a reviewer sets (D-6), and HQ has can_write on Dashboard.
MCP_DISABLED_TOOLS = {
    "find_users",
    "execute_sql",
    "get_chart_sql",
    "open_sql_lab_with_context",
    "list_rls_filters",
    "get_rls_filter_info",
    "list_users",
    "get_user_info",
    "create_virtual_dataset",
    "create_dataset",
    "manage_dashboard_certification",
}

try:
    MCP_ROLE_CACHE_SECONDS = max(0.0, float(os.environ.get("MCP_ROLE_CACHE_SECONDS", "60")))
except ValueError:
    MCP_ROLE_CACHE_SECONDS = 60.0
# sub -> the monotonic time until which FranOps' HQ answer holds. Only an HQ answer is kept.
_mcp_hq_until: dict = {}


class MCPUserRefused(PermissionError):
    """The MCP resolver refuses the token's user. Superset fails the call closed."""


def mcp_user_resolver(app, access_token) -> str:
    """MCP_USER_RESOLVER: the Superset username of one verified MCP token (S5.3).

    The username is `oidc:<sub>`, the same user as the web login (S5.2). The resolver asks
    FranOps for the BI role of `sub` at each resolution, and keeps an HQ answer for
    MCP_ROLE_CACHE_SECONDS. A web login that FranOps refuses does not sync the roles, so a user
    that FranOps no longer answers HQ for would keep HQ through MCP without this call. Each
    answer other than HQ refuses the call. An HQ user with no Superset user yet is created with
    the HQ role, and an HQ user without the HQ role gets it again.

    The resolver runs on the MCP event loop, so the FranOps call blocks it for at most
    FRANOPS_TIMEOUT_SECONDS. Nothing here logs an email, a token, or a claim other than `sub`,
    the client and the audience.
    """
    claims = getattr(access_token, "claims", None)
    claims = dict(claims) if isinstance(claims, dict) else {}
    sub = str(claims.get("sub") or "").strip()
    if not sub:
        raise MCPUserRefused("the token has no sub")
    username = f"oidc:{sub}"
    client_id = str(claims.get("client_id") or claims.get("azp") or "").strip()
    if client_id not in MCP_ALLOWED_CLIENT_IDS:
        # The client and the audience are not secrets. The line tells an operator which value
        # to add to MCP_ALLOWED_CLIENT_IDS, and which audience the provider issued.
        aud = claims.get("aud")
        aud = " ".join(str(a) for a in aud) if isinstance(aud, (list, tuple)) else str(aud or "-")
        logger.warning("mcp client refused: sub=%s client=%s aud=%s", sub, client_id or "-", aud)
        raise MCPUserRefused("the token's client is not in MCP_ALLOWED_CLIENT_IDS")

    import time

    from superset import security_manager as sm
    from superset.extensions import db

    if _mcp_hq_until.get(sub, 0.0) > time.monotonic():
        # The cache skips the FranOps call, never the stored roles. A web login in the cache
        # window can sync the same user row to Admin (item 68), and Superset runs the call with
        # the stored roles. Keep the cached path only while the row holds HQ and no other role.
        cached = sm.find_user(username=username)
        names = {r.name for r in cached.roles} if cached is not None else set()
        if FRANOPS_BI_ROLES["HQ"] in names and names <= {FRANOPS_BI_ROLES["HQ"], AUTH_USER_REGISTRATION_ROLE}:
            return username
        logger.info("mcp cache dropped: sub=%s: the stored roles are not HQ only", sub)
    _mcp_hq_until.pop(sub, None)

    try:
        userinfo = oidc_user_info(claims, franops_bi_role(sub))
        if userinfo["role_keys"] != [MCP_ROLE_KEY]:
            # An org admin is Admin on the web. Over MCP, Admin would reach raw tables (S7.1),
            # and an HQ sync here would take Admin off the same user row (item 68).
            raise LoginRefused(f"MCP is for {MCP_ROLE_KEY} only, not {userinfo['role_keys'][0]}")
        refuse_taken_email(sm, userinfo)
        hq = sm.find_role(FRANOPS_BI_ROLES["HQ"])
        if hq is None:
            raise LoginRefused("the HQ role does not exist")
        user = sm.find_user(username=username)
        if user is None:
            created = sm.add_user(
                username, userinfo["first_name"] or username, userinfo["last_name"] or "-",
                userinfo["email"] or f"{sub}@oidc.invalid", [hq],
            )
            if not created:
                # Another worker made the user first; FAB rolled its own insert back.
                db.session.rollback()
                user = sm.find_user(username=username)
                if user is None:
                    raise LoginRefused("the user could not be created")
            else:
                logger.info("mcp user created: sub=%s role_keys=%s", sub, userinfo["role_keys"])
        if user is not None and hq not in user.roles:
            # The web login's sync gives the mapped role and the registration role only.
            user.roles = [hq, *[r for r in user.roles if r.name == AUTH_USER_REGISTRATION_ROLE]]
            db.session.commit()
            logger.info("mcp user role synced: sub=%s role_keys=%s", sub, userinfo["role_keys"])
    except LoginRefused as err:
        logger.warning("mcp user refused: sub=%s: %s", sub, err)
        raise MCPUserRefused(str(err)) from None

    if MCP_ROLE_CACHE_SECONDS > 0:
        _mcp_hq_until[sub] = time.monotonic() + MCP_ROLE_CACHE_SECONDS
    return username


MCP_USER_RESOLVER = mcp_user_resolver


# Email configuration
EMAIL_NOTIFICATIONS = True
SMTP_HOST = os.getenv("SMTP_HOST","smtp.gmail.com")
SMTP_STARTTLS = ast.literal_eval(os.getenv("SMTP_STARTTLS", "True"))
SMTP_SSL = ast.literal_eval(os.getenv("SMTP_SSL", "False"))
SMTP_USER = os.getenv("SMTP_USER","superset")
SMTP_PORT = os.getenv("SMTP_PORT",587)
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD","superset")
SMTP_MAIL_FROM = os.getenv("SMTP_MAIL_FROM","noreply@savantly.cloud")

# ---------------------------------------------------------------------------------------------
# Lockdown (S5.4, NFR-2): the public endpoint accepts only a session or a guest token.
# scripts/public-lockdown-check.sh proves it on each build.
# ---------------------------------------------------------------------------------------------
# An anonymous request runs as `Public`. `Public` copies no other role, so it holds no
# permission. Do not set PUBLIC_ROLE_LIKE: it opens each copied permission to the internet.
AUTH_ROLE_PUBLIC = "Public"
PUBLIC_ROLE_LIKE = None

# The guest-token route takes a Bearer access token, not a session, so it cannot carry a CSRF
# token. Without this exemption, a Bearer-only caller gets 400 (spike T-4). The route still
# needs `can_grant_guest_token`, so an anonymous call gets 401.
from superset.config import WTF_CSRF_EXEMPT_LIST as _DEFAULT_CSRF_EXEMPT  # noqa: E402

WTF_CSRF_EXEMPT_LIST = [*_DEFAULT_CSRF_EXEMPT, "superset.security.api.guest_token"]


def _clause_is_contained(clause: str) -> bool:
    """True when the clause cannot break out of the parentheses that Superset puts around it.

    Superset writes each RLS clause into the query as `(<clause>)` and does not check it
    (security/api.py, a TODO). `a = 'A') OR (1=1` balances its parentheses but closes the outer
    one early, so the depth goes below zero. Text inside single quotes (a string) and double
    quotes (an identifier) is skipped; a doubled quote escapes it. A statement separator or a
    comment outside quotes is refused too.

    The scanner models only those two quote forms, so it refuses each character that starts
    another PostgreSQL form: a backslash (`E'\''` ends the string at a place the scanner does not
    see) and a dollar sign (`$$'$$` is a string that holds a quote). This also refuses a clause
    that uses them for a good reason, which is the safe direction.

    Superset renders the clause as a Jinja template before it wraps it (connectors/sqla/models.py,
    ENABLE_TEMPLATE_PROCESSING is on here), so `{{ 'a = 0) OR (1=1' }}` is quoted text to this
    scanner and SQL after the render. Each Jinja delimiter is refused, inside quotes too.
    """
    if "\\" in clause or "$" in clause:
        return False
    if "{{" in clause or "{%" in clause or "{#" in clause:
        return False
    depth = 0
    i = 0
    quote = None  # the open quote character, ' or "
    while i < len(clause):
        ch = clause[i]
        if quote:
            if ch == quote:
                if i + 1 < len(clause) and clause[i + 1] == quote:
                    i += 1
                else:
                    quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
        elif ch == ";" or clause.startswith("--", i) or clause.startswith("/*", i):
            return False
        i += 1
    return depth == 0 and quote is None


def guest_token_validator(body: dict) -> bool:
    """GUEST_TOKEN_VALIDATOR_HOOK: refuse a guest token that would not filter its rows.

    Spike T-4 measured each of these refusals as a token that returns every row:
    - an empty `rls` list;
    - a rule with a `dataset` ID (a wrong ID makes BI drop the rule with no error);
    - a clause that is empty, or that breaks out of its parentheses.
    Set GUEST_TOKEN_REQUIRE_RLS=false only for an instance whose guest tokens may see all rows.
    """
    rules = body.get("rls") or []
    if not rules:
        logger.warning("guest token refused: no rls rule")
        return False
    for rule in rules:
        if rule.get("dataset") is not None:
            logger.warning("guest token refused: an rls rule names a dataset")
            return False
        clause = str(rule.get("clause") or "").strip()
        if not clause or not _clause_is_contained(clause):
            logger.warning("guest token refused: an rls clause is empty or not contained")
            return False
    return True


def _rls_check_is_off(value) -> bool:
    """Only an explicit false value turns the check off. An empty value, a typo, or any other
    value keeps it on, so a bad template cannot open every row with no warning."""
    return str(value).strip().lower() in ("0", "false", "no", "off")


if not _rls_check_is_off(get_env_variable("GUEST_TOKEN_REQUIRE_RLS", "true")):
    GUEST_TOKEN_VALIDATOR_HOOK = guest_token_validator


# ---------------------------------------------------------------------------------------------
# Drafts (S7.3, design/bi-image.md section 5; spike T-3). Each new chart and dashboard gets the
# tag `draft`, unless an import from the brand repository made it (`is_managed_externally`).
# rig/hq-access-check.sh proves it on each build. The hook sits beside this file in the image
# (/app/draft_hook.py). A superset_config_docker.py that sets FLASK_APP_MUTATOR replaces the
# hook, the roles endpoint and the brand routes: call _franops_app_mutator(app) from that mutator.
# ---------------------------------------------------------------------------------------------
def _install_draft_hook(app) -> None:
    import importlib.util
    import sys

    # One module for each process, so that the module's own guard stops a second install.
    module = sys.modules.get("franops_draft_hook")
    if module is None:
        path = Path(__file__).with_name("draft_hook.py")
        spec = importlib.util.spec_from_file_location("franops_draft_hook", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules["franops_draft_hook"] = module
    module.install(app)


def _install_franops_api(app) -> None:
    """Register POST /api/v1/franops/roles/apply/ (S5.9). The module sits beside this file."""
    import importlib.util
    import sys

    module = sys.modules.get("franops_api")
    if module is None:
        path = Path(__file__).with_name("franops_api.py")
        spec = importlib.util.spec_from_file_location("franops_api", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules["franops_api"] = module
    module.install(app)


def _install_brand_logo(app) -> None:
    """Serve the brand logo at BRAND_LOGO_ROUTE (S5.15). The route reads no file and needs no login.

    Each process holds its own copy. A process whose download failed at start tries again on a
    request, at most once each 60 s, because a page from another process can point at the route.
    """
    if not app_logo_url or "franops_brand_logo" in app.view_functions:
        return
    import time

    from flask import Response, abort

    next_try = [0.0]

    def franops_brand_logo():
        global _brand_logo
        if _brand_logo is None and time.monotonic() >= next_try[0]:
            next_try[0] = time.monotonic() + 60
            _brand_logo = fetch_brand_logo(app_logo_url)
        if _brand_logo is None:
            abort(404)
        body, content_type = _brand_logo
        return Response(
            body,
            mimetype=content_type,
            headers={
                "Cache-Control": "public, max-age=3600",
                # An SVG logo can hold a script. Talisman's CSP of BI covers this route and
                # blocks an inline script; nosniff stops a browser that guesses another type.
                "X-Content-Type-Options": "nosniff",
            },
        )

    app.add_url_rule(BRAND_LOGO_ROUTE, "franops_brand_logo", franops_brand_logo, methods=["GET"])


def _install_product_brand(app) -> None:
    """Serve the product brand files at PRODUCT_BRAND_ROUTE/<name>. No login: the login page shows them."""
    if not _product_brand_files or "savantly_brand_file" in app.view_functions:
        return
    from flask import Response, abort

    def savantly_brand_file(name: str):
        entry = _product_brand_files.get(name)
        if entry is None:
            abort(404)
        body, content_type = entry
        return Response(
            body,
            mimetype=content_type,
            headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"},
        )

    app.add_url_rule(f"{PRODUCT_BRAND_ROUTE}/<name>", "savantly_brand_file", savantly_brand_file, methods=["GET"])


def _warn_brand_prefix(app) -> None:
    """Log a warning when a prefix moves the brand URLs away from the brand routes.

    Superset puts STATIC_ASSETS_PREFIX in front of the favicon and the logo paths, and the brand
    routes get no app root. Under either prefix, the browser asks for the brand files at a path
    that the routes do not serve.
    """
    if not (_product_brand_files or _brand_logo):
        return
    static_prefix = str(app.config.get("STATIC_ASSETS_PREFIX") or "").rstrip("/")
    app_root = (os.environ.get("SUPERSET_APP_ROOT") or str(app.config.get("APPLICATION_ROOT") or "/")).rstrip("/")
    if static_prefix or app_root:
        logger.warning(
            "STATIC_ASSETS_PREFIX=%r or app root %r is set: the brand logo and the favicons "
            "are not served under it and can show as broken images",
            static_prefix,
            app_root,
        )


def _franops_app_mutator(app) -> None:
    _install_draft_hook(app)
    _install_franops_api(app)
    _install_brand_logo(app)
    _install_product_brand(app)
    _warn_brand_prefix(app)


FLASK_APP_MUTATOR = _franops_app_mutator

#
# Optionally import superset_config_docker.py (which will have been included on
# the PYTHONPATH) in order to allow for local settings to be overridden
#
try:
    import superset_config_docker
    from superset_config_docker import *  # noqa

    logger.info(
        f"Loaded your Docker configuration at " f"[{superset_config_docker.__file__}]"
    )
except ImportError:
    logger.info("Using default Docker config...")
