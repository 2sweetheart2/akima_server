import mimetypes
import secrets
from http import HTTPStatus
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import unquote
from websockets.datastructures import Headers
from websockets.http11 import Response

STATIC_DIR = Path(__file__).parent / "static"
COOKIE_NAME = "akima_ws_secret"

LOGIN_HTML = f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Вход — Akima</title>
  <style>
    body {{ font-family: system-ui, sans-serif; background: #0f1115; color: #eee; display: flex; align-items: center; justify-content: center; height: 100vh; margin: 0; }}
    .card {{ background: #16181d; border: 1px solid #2a2d36; border-radius: 12px; padding: 24px; width: 100%; max-width: 340px; }}
    input {{ width: 100%; box-sizing: border-box; padding: 10px 12px; border-radius: 8px; border: 1px solid #333; background: #0f1115; color: #fff; margin: 12px 0; }}
    button {{ width: 100%; padding: 10px; border-radius: 8px; border: none; background: #3b82f6; color: #fff; font-weight: 600; cursor: pointer; }}
    .err {{ color: #f87171; font-size: 13px; margin-top: 10px; min-height: 18px; }}
  </style>
</head>
<body>
  <div class="card">
    <h3 style="margin:0;">Доступ закрыт</h3>
    <p style="font-size:13px;color:#9ca3af;margin:6px 0 0;">Введите <code>WS_SECRET</code>:</p>
    <input id="token" type="password" placeholder="WS_SECRET" autofocus onkeydown="if(event.key==='Enter') save()" />
    <button onclick="save()">Войти</button>
    <div id="err" class="err"></div>
  </div>
  <script>
    if (document.cookie.includes("{COOKIE_NAME}=")) {{
      document.getElementById("err").textContent = "Неверный или устаревший WS_SECRET";
    }}
    function save() {{
      const val = document.getElementById("token").value.trim();
      if (!val) return;
      const expires = new Date(Date.now() + 30 * 864e5).toUTCString();
      document.cookie = `{COOKIE_NAME}=${{encodeURIComponent(val)}}; expires=${{expires}}; path=/; SameSite=Strict`;
      location.reload();
    }}
  </script>
</body>
</html>
"""
auth_token = None
def is_authorized_cookie(cookie_header: str) -> bool:
    if not auth_token or not cookie_header:
        return False
    cookie = SimpleCookie()
    cookie.load(cookie_header)
    if COOKIE_NAME not in cookie:
        return False
    token = unquote(cookie[COOKIE_NAME].value)
    return secrets.compare_digest(token, auth_token)

def set_auth_token(token):
    global auth_token
    auth_token = token
async def process_request(connection, request):
    # 1. Пропускаем WebSocket-рукопожатия дальше в handler
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return None

    # 2. Проверяем куку. Если невалидна — отдаём только страницу входа
    if not is_authorized_cookie(request.headers.get("Cookie", "")):
        return Response(
            HTTPStatus.UNAUTHORIZED,
            "Unauthorized",
            Headers([("Content-Type", "text/html; charset=utf-8")]),
            LOGIN_HTML.encode("utf-8"),
        )

    # 3. Если кука правильная — отдаём файлы из static/
    raw_path = request.path.split("?", 1)[0]
    rel_path = "index.html" if raw_path == "/" else raw_path.lstrip("/")
    file_path = (STATIC_DIR / rel_path).resolve()
    if not file_path.is_relative_to(STATIC_DIR.resolve()) or not file_path.is_file():
        return Response(HTTPStatus.NOT_FOUND, "Not Found", Headers(), b"Not Found")

    content_type, _ = mimetypes.guess_type(file_path)
    content_type = content_type or "application/octet-stream"
    if content_type.startswith(("text/", "application/javascript")):
        content_type += "; charset=utf-8"

    return Response(
        HTTPStatus.OK,
        "OK",
        Headers([("Content-Type", content_type)]),
        file_path.read_bytes(),
    )
