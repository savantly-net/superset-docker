"""The product brand probe (Savantly BI): runs inside the app container, with no APP_ICON.

Usage: docker exec -i <app> python -I - [base-url] < scripts/brand_probe.py

It reads the login page and the brand route, and exits 1 on the first failed check:
  - the page title and the brandAppName token are "Savantly BI";
  - the default and the dark theme name the light and the dark product logo, and carry the spinner;
  - the page links the favicon from the brand route;
  - the brand route answers 200 with an image type, nosniff, and a CSP; an unknown name is 404.
"""
import html
import json
import re
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8088"
ROUTE = "/savantly/brand"
NAME = "Savantly BI"


def fail(message):
    print(f"FAIL: {message}", file=sys.stderr)
    sys.exit(1)


def ok(message):
    print(f"ok   {message}")


def get(path, method="GET"):
    request = urllib.request.Request(BASE + path, method=method, data=b"{}" if method != "GET" else None,
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


status, _, body = get("/login/")
if status != 200:
    fail(f"/login/ answered {status}")
page = body.decode("utf-8")

title = re.search(r"<title>\s*(.*?)\s*</title>", page, re.S)
if not title or title.group(1) != NAME:
    fail(f"the page title is {title.group(1) if title else None!r}, not {NAME!r}")
ok(f"the page title is {NAME!r}")

match = re.search(r'data-bootstrap="([^"]*)"', page)
if not match:
    fail("the login page has no bootstrap data")
theme = json.loads(html.unescape(match.group(1)))["common"]["theme"]
for mode, logo in (("default", "logo-light.svg"), ("dark", "logo-dark.svg")):
    token = (theme.get(mode) or {}).get("token", {})
    if token.get("brandLogoUrl") != f"{ROUTE}/{logo}":
        fail(f"the {mode} theme names the logo {token.get('brandLogoUrl')!r}, not {ROUTE}/{logo}")
    if token.get("brandAppName") != NAME or token.get("brandLogoAlt") != NAME:
        fail(f"the {mode} theme names the app {token.get('brandAppName')!r} / {token.get('brandLogoAlt')!r}")
    if "<svg" not in (token.get("brandSpinnerSvg") or ""):
        fail(f"the {mode} theme has no product spinner")
ok("the default and the dark theme name the product logos, the name, and the spinner")

icons = re.findall(r'<link[^>]*rel="(?:icon|apple-touch-icon)"[^>]*href="([^"]+)"', page)
if f"{ROUTE}/mark.svg" not in icons:
    fail(f"the page links the favicons {icons}, not {ROUTE}/mark.svg")
ok(f"the page links the favicon {ROUTE}/mark.svg")

for name, content_type in (("logo-light.svg", "image/svg+xml"), ("logo-dark.svg", "image/svg+xml"),
                           ("mark.svg", "image/svg+xml"), ("favicon-32.png", "image/png"),
                           ("apple-touch-icon.png", "image/png")):
    status, headers, body = get(f"{ROUTE}/{name}")
    if status != 200 or headers.get_content_type() != content_type or not body:
        fail(f"{ROUTE}/{name} answered {status} {headers.get_content_type()}")
    if (headers.get("X-Content-Type-Options") or "").lower() != "nosniff":
        fail(f"{ROUTE}/{name} sent no nosniff header")
    if not headers.get("Content-Security-Policy"):
        fail(f"{ROUTE}/{name} sent no CSP")
ok(f"{ROUTE} serves the five brand files with no login, nosniff, and a CSP")

status, _, _ = get(f"{ROUTE}/superset_config.py")
if status != 404:
    fail(f"{ROUTE}/superset_config.py answered {status}, not 404")
ok(f"{ROUTE} answers 404 for a name outside the brand files")

print("brand-probe: OK")
