import os
import re
import json
import time
import asyncio
import calendar
import requests
from datetime import datetime, timezone, timedelta
from urllib.parse import quote_plus, urlparse

# ==============================================================================
# CẤU HÌNH MẶC ĐỊNH CHO MÁY CHỦ ĐÁM MÂY (CHẠY SIÊU TỐC KHÔNG CẦN CHROMIUM)
# ==============================================================================
DEFAULT_SHEET_URL = "https://script.google.com/macros/s/AKfycbzDYSZ95Y12r1UbYzyIQYyyukAKDrpOmxbEdY22e83T4PzXoQoxWN7JPt8JuuYVxZtZ/exec"
DEFAULT_TELEGRAM_TOKEN = "9072026466:AAFiDyBNXKj3pS9dzxQFlhrD8p_iU5_UqX0"
DEFAULT_IG_SESSIONID = "28862010107%3ADuphmX5xdwWO6L%3A29%3AAYkd0HqhjkJMUoVbm3QWFWStHRMLc22cq6RAiHhVhQ"
DEFAULT_FILTER_ENABLED = True
SESSION_STORE_FILE = "/tmp/ig_sessionid.txt"

B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def load_active_sessionid():
    if os.path.exists(SESSION_STORE_FILE):
        try:
            with open(SESSION_STORE_FILE, "r", encoding="utf-8") as f:
                val = f.read().strip()
                if val:
                    return val
        except Exception:
            pass
    return DEFAULT_IG_SESSIONID.strip()


def save_active_sessionid(new_sid):
    try:
        with open(SESSION_STORE_FILE, "w", encoding="utf-8") as f:
            f.write(new_sid.strip())
    except Exception:
        pass


def get_vn_today():
    """Lấy ngày hiện tại chuẩn theo múi giờ Việt Nam (UTC+7)."""
    vn_tz = timezone(timedelta(hours=7))
    return datetime.now(vn_tz).date()


def get_cutoff_date():
    """
    Tính mốc ngày giới hạn tự động theo công thức:
    Ngày hiện tại trừ đi đúng 1 tháng (giữ nguyên số ngày, tự lùi về ngày cuối tháng trước nếu tháng trước ít ngày hơn).
    """
    today = get_vn_today()
    year = today.year
    month = today.month - 1
    if month == 0:
        month = 12
        year -= 1
    max_day = calendar.monthrange(year, month)[1]
    day = min(today.day, max_day)
    return today.replace(year=year, month=month, day=day)


def parse_ddmmyyyy(date_str):
    try:
        return datetime.strptime(date_str.strip(), "%d/%m/%Y").date()
    except Exception:
        return None


def shortcode_to_media_id(shortcode):
    """Chuyển đổi Shortcode Instagram sang Media ID số nguyên."""
    if not shortcode:
        return None
    try:
        media_id = 0
        for ch in shortcode:
            if ch not in B64_CHARS:
                return None
            media_id = media_id * 64 + B64_CHARS.index(ch)
        return media_id
    except Exception:
        return None


def decode_instagram_shortcode_date(shortcode):
    """Giải mã mốc thời gian đăng bài trực tiếp từ mã Shortcode chuẩn của Instagram."""
    if not shortcode or len(shortcode) > 11:
        return "N/A"
    media_id = shortcode_to_media_id(shortcode)
    if not media_id:
        return "N/A"
    try:
        timestamp_ms = (media_id >> 23) + 1314220021721
        ts_sec = timestamp_ms / 1000.0
        if 1325376000 <= ts_sec <= 2051222400:
            vn_tz = timezone(timedelta(hours=7))
            dt = datetime.fromtimestamp(ts_sec, tz=vn_tz)
            return dt.strftime("%d/%m/%Y")
    except Exception:
        pass
    return "N/A"


def extract_stt_and_urls(text):
    """Bóc tách danh sách STT và đường dẫn URL từ tin nhắn."""
    results = []
    seen_urls = set()

    for line in text.splitlines():
        line_clean = line.strip()
        if not line_clean:
            continue

        urls_in_line = re.findall(r'https?://[^\s<>"\'\)]+', line_clean)
        if not urls_in_line:
            continue

        stt_match = re.match(r'^(?:STT\s*)?#?(\d+)[\.\:\-\)\s]+', line_clean, re.IGNORECASE)
        if not stt_match:
            stt_match = re.search(r'(?:^|\s)(\d{1,4})\s+(?=https?://)', line_clean)

        stt_val = stt_match.group(1) if stt_match else None

        for u in urls_in_line:
            u_clean = u.rstrip('.,;:!?')
            if u_clean not in seen_urls:
                seen_urls.add(u_clean)
                results.append((stt_val, u_clean))

    return results


def parse_follower_count(raw_str):
    if not raw_str:
        return 0
    s = str(raw_str).strip().upper().replace(',', '').replace(' ', '')
    try:
        if s.endswith('M') or 'TR' in s:
            num = float(re.sub(r'[^0-9.]', '', s))
            return int(num * 1_000_000)
        elif s.endswith('K') or 'N' in s:
            num = float(re.sub(r'[^0-9.]', '', s))
            return int(num * 1_000)
        elif s.endswith('B') or 'T' in s:
            num = float(re.sub(r'[^0-9.]', '', s))
            return int(num * 1_000_000_000)
        else:
            digits = re.sub(r'[^0-9]', '', s)
            return int(digits) if digits else 0
    except Exception:
        return 0


def format_followers(count):
    if count is None or count <= 0:
        return "N/A"
    if count >= 1_000_000:
        val = count / 1_000_000
        return f"{val:.1f}M".replace(".0M", "M")
    if count >= 1_000:
        val = count / 1_000
        return f"{val:.1f}K".replace(".0K", "K")
    return str(count)


def decode_unicode_escapes(text):
    if not text:
        return ""
    try:
        text = re.sub(
            r'\\u([0-9a-fA-F]{4})',
            lambda m: chr(int(m.group(1), 16)),
            text
        )
    except Exception:
        pass
    return text.replace('\\/', '/').replace('&amp;', '&').replace('&quot;', '"').replace('&#039;', "'")


MONTH_MAP = {
    'jan': 1, 'january': 1, 'thg 1': 1, 'tháng 1': 1,
    'feb': 2, 'february': 2, 'thg 2': 2, 'tháng 2': 2,
    'mar': 3, 'march': 3, 'thg 3': 3, 'tháng 3': 3,
    'apr': 4, 'april': 4, 'thg 4': 4, 'tháng 4': 4,
    'may': 5, 'thg 5': 5, 'tháng 5': 5,
    'jun': 6, 'june': 6, 'thg 6': 6, 'tháng 6': 6,
    'jul': 7, 'july': 7, 'thg 7': 7, 'tháng 7': 7,
    'aug': 8, 'august': 8, 'thg 8': 8, 'tháng 8': 8,
    'sep': 9, 'sept': 9, 'september': 9, 'thg 9': 9, 'tháng 9': 9,
    'oct': 10, 'october': 10, 'thg 10': 10, 'tháng 10': 10,
    'nov': 11, 'november': 11, 'thg 11': 11, 'tháng 11': 11,
    'dec': 12, 'december': 12, 'thg 12': 12, 'tháng 12': 12,
}


def parse_explicit_date_text(text):
    if not text:
        return "N/A"
    t = text.strip()

    m_iso = re.search(r'\b(20[1-2]\d)-(\d{1,2})-(\d{1,2})\b', t)
    if m_iso:
        y, m, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        if 1 <= m <= 12 and 1 <= d <= 31:
            return f"{d:02d}/{m:02d}/{y}"

    m_en = re.search(
        r'\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+(\d{1,2}),?\s+(20[1-2]\d)\b',
        t, re.IGNORECASE
    )
    if m_en:
        mo = MONTH_MAP.get(m_en.group(1).lower().rstrip('.'))
        d, y = int(m_en.group(2)), int(m_en.group(3))
        if mo and 1 <= d <= 31:
            return f"{d:02d}/{mo:02d}/{y}"

    m_en_dmy = re.search(
        r'\b(\d{1,2})\s+(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?,?\s+(20[1-2]\d)\b',
        t, re.IGNORECASE
    )
    if m_en_dmy:
        d = int(m_en_dmy.group(1))
        mo = MONTH_MAP.get(m_en_dmy.group(2).lower().rstrip('.'))
        y = int(m_en_dmy.group(3))
        if mo and 1 <= d <= 31:
            return f"{d:02d}/{mo:02d}/{y}"

    return "N/A"


def extract_date_from_html(html_content):
    if not html_content:
        return "N/A"
    vn_tz = timezone(timedelta(hours=7))

    for pat in [
        r'"taken_at_timestamp"\s*:\s*(\d{10})',
        r'"taken_at"\s*:\s*(\d{10})',
        r'"datePublished"\s*:\s*"(\d{4}-\d{2}-\d{2})',
        r'"uploadDate"\s*:\s*"(\d{4}-\d{2}-\d{2})',
    ]:
        m = re.search(pat, html_content)
        if m:
            val = m.group(1)
            if val.isdigit():
                ts = int(val)
                if 1325376000 <= ts <= 2051222400:
                    return datetime.fromtimestamp(ts, tz=vn_tz).strftime("%d/%m/%Y")
            else:
                parsed = parse_explicit_date_text(val)
                if parsed != "N/A":
                    return parsed

    for m_time in re.finditer(r'<time\b([^>]*)>', html_content, re.IGNORECASE):
        attrs = m_time.group(1)
        m_dt = re.search(r'datetime=["\']([^"\']+)["\']', attrs, re.IGNORECASE)
        if m_dt:
            parsed = parse_explicit_date_text(m_dt.group(1))
            if parsed != "N/A":
                return parsed

    m_ig_on = re.search(
        r'on\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{1,2},?\s+20[1-2]\d',
        decode_unicode_escapes(html_content),
        re.IGNORECASE
    )
    if m_ig_on:
        parsed = parse_explicit_date_text(m_ig_on.group(0))
        if parsed != "N/A":
            return parsed

    return "N/A"


def extract_date_from_search_snippet(html_content, shortcode):
    if not html_content or not shortcode:
        return "N/A"
    clean = re.sub(r'<[^>]+>', ' ', decode_unicode_escapes(html_content))
    clean = re.sub(r'\s+', ' ', clean)
    for m in re.finditer(re.escape(shortcode), clean):
        start = max(0, m.start() - 180)
        end = min(len(clean), m.end() + 350)
        window = clean[start:end]
        d = parse_explicit_date_text(window)
        if d != "N/A":
            return d
    return "N/A"


RESERVED_IG_PATHS = {
    'p', 'reel', 'reels', 'tv', 'stories', 'explore', 'accounts', 'direct',
    'about', 'legal', 'developer', 'privacy', 'terms', 'directory', 'lite',
    'nametag', 'session', 'web', 'api', 'static', 'graphql', 'oauth', 'emails',
    'challenge', 'two_factor', 'help', 'press', 'jobs', 'blog', 'safety', 'instagram'
}


def is_valid_username(u):
    if not u:
        return False
    u_low = u.strip().lower()
    if u_low in RESERVED_IG_PATHS:
        return False
    return bool(re.match(r'^[a-zA-Z0-9._]{1,30}$', u_low))


def extract_instagram_username_from_text(text):
    if not text:
        return None
    clean = decode_unicode_escapes(text)

    patterns = [
        r'\(@([a-zA-Z0-9._]{1,30})\)',
        r'([a-zA-Z0-9._]{1,30})\s+on\s+Instagram',
        r'Never miss a post from\s+([a-zA-Z0-9._]{1,30})',
        r'([a-zA-Z0-9._]{1,30})&#039;s profile picture',
        r'([a-zA-Z0-9._]{1,30})\'s profile picture',
        r'"username"\s*:\s*"([a-zA-Z0-9._]{1,30})"',
        r'instagram\.com/([a-zA-Z0-9._]{1,30})/(?:p|reel|tv)/',
        r'instagram\.com/([a-zA-Z0-9._]{1,30})(?:["\'\?/&\s<]|$)',
    ]
    for pat in patterns:
        for m in re.finditer(pat, clean, re.IGNORECASE):
            cand = m.group(1).strip('.')
            if is_valid_username(cand):
                return cand
    return None


def extract_fullname_from_text(text, username=""):
    if not text:
        return None
    clean = decode_unicode_escapes(text)

    m_json = re.search(r'"full_name"\s*:\s*"([^"\\]{1,80})"', clean)
    if m_json and m_json.group(1).strip():
        fn = m_json.group(1).strip()
        if fn.lower() != "instagram":
            return fn

    if username:
        m_title = re.search(
            rf'([^(\n•|<>"\']{{1,60}}?)\s*\(@{re.escape(username)}\)',
            clean, re.IGNORECASE
        )
        if m_title:
            fn = m_title.group(1).strip(' -–—:|•')
            if fn and fn.lower() not in ["instagram", "login", "sign up"]:
                return fn
    return None


def extract_followers_from_text(text, username="", is_direct_profile_page=False):
    """Trích xuất số followers chuẩn xác từ JSON, Embed Profile hoặc Search Snippet gắn liền với @username."""
    if not text:
        return None
    clean = decode_unicode_escapes(text)

    # 1. Lấy từ trường JSON chính thức của Instagram
    for pat in [
        r'"edge_followed_by"\s*:\s*\{\s*"count"\s*:\s*(\d+)',
        r'"follower_count"\s*:\s*(\d+)',
        r'"followers_count"\s*:\s*(\d+)',
    ]:
        m = re.search(pat, clean)
        if m:
            val = int(m.group(1))
            if val > 0:
                return val

    plain = re.sub(r'<[^>]+>', ' ', clean)
    plain = re.sub(r'\s+', ' ', plain)

    # 2. Nếu là trang embed/profile trực tiếp của chính username đó -> lấy trực tiếp số followers hiển thị
    if is_direct_profile_page:
        m_dir = re.search(
            r'([0-9][0-9.,]*\s*[KMBkmb]?|[0-9][0-9.,]*\s*(?:nghìn|triệu|tỷ)?)\s*(?:Followers|followers|người theo dõi)',
            plain
        )
        if m_dir:
            val = parse_follower_count(m_dir.group(1))
            if val > 0:
                return val

    # 3. Lấy từ cụm meta chuẩn của Instagram (nếu đi kèm username trong phạm vi 300 ký tự)
    for m_ig_meta in re.finditer(
        r'([0-9][0-9.,]*\s*[KMBkmb]?)\s+Followers,\s+[0-9][0-9.,]*\s*[KMBkmb]?\s+Following',
        plain, re.IGNORECASE
    ):
        if not username:
            val = parse_follower_count(m_ig_meta.group(1))
            if val > 0:
                return val
        else:
            start = max(0, m_ig_meta.start() - 250)
            end = min(len(plain), m_ig_meta.end() + 250)
            if username.lower() in plain[start:end].lower():
                val = parse_follower_count(m_ig_meta.group(1))
                if val > 0:
                    return val

    # 4. Tìm cụm số followers nằm trong vùng 250 ký tự quanh @username (tránh bắt nhầm số 20 trên menu search)
    if username:
        for m_u in re.finditer(rf'(?:@|instagram\.com/){re.escape(username)}\b', plain, re.IGNORECASE):
            start = max(0, m_u.start() - 250)
            end = min(len(plain), m_u.end() + 250)
            window = plain[start:end]
            m_flw = re.search(
                r'([0-9][0-9.,]*\s*[KMBkmb]?|[0-9][0-9.,]*\s*(?:nghìn|triệu|tỷ)?)\s*(?:Followers|followers|người theo dõi)',
                window
            )
            if m_flw:
                val = parse_follower_count(m_flw.group(1))
                if val > 0 and val != 20:
                    return val

    return None


def fetch_ig_private_media_api_sync(shortcode):
    """Gọi thẳng Mobile API nội bộ của Instagram bằng Cookie sessionid."""
    sid = load_active_sessionid()
    media_id = shortcode_to_media_id(shortcode)
    if not sid or not media_id:
        return None

    url = f"https://i.instagram.com/api/v1/media/{media_id}/info/"
    headers = {
        "User-Agent": "Instagram 275.0.0.27.98 Android (33/13; 420dpi; 1080x2400; samsung; SM-G991B; o1s; exynos2100; en_US; 458229258)",
        "X-IG-App-ID": "936619743392459",
        "Cookie": f"sessionid={sid};",
        "Accept": "*/*",
    }
    try:
        r = requests.get(url, headers=headers, timeout=4.0)
        if r.status_code == 200:
            data = r.json()
            items = data.get("items") or []
            if items:
                item = items[0]
                taken_at = item.get("taken_at")
                user = item.get("user") or {}
                vn_tz = timezone(timedelta(hours=7))
                p_date = datetime.fromtimestamp(int(taken_at), tz=vn_tz).strftime("%d/%m/%Y") if taken_at else "N/A"
                flw = user.get("follower_count") or (user.get("edge_followed_by") or {}).get("count")
                return {
                    "post_date": p_date,
                    "username": user.get("username") or "",
                    "full_name": user.get("full_name") or "",
                    "user_pk": str(user.get("pk") or user.get("id") or ""),
                    "followers": int(flw) if flw else None,
                }
    except Exception:
        pass
    return None


def fetch_ig_private_user_api_sync(username, user_pk=""):
    """Lấy thông tin tài khoản và số followers chính xác qua các endpoint API & Embed của Instagram."""
    sid = load_active_sessionid()

    mobile_headers = {
        "User-Agent": "Instagram 275.0.0.27.98 Android (33/13; 420dpi; 1080x2400; samsung; SM-G991B; o1s; exynos2100; en_US; 458229258)",
        "X-IG-App-ID": "936619743392459",
        "Accept": "*/*",
    }
    if sid:
        mobile_headers["Cookie"] = f"sessionid={sid};"

    web_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
        "X-IG-App-ID": "936619743392459",
        "X-ASBD-ID": "129477",
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "*/*",
    }
    if sid:
        web_headers["Cookie"] = f"sessionid={sid};"

    # 1. Nếu có user_pk -> gọi /api/v1/users/{pk}/info/
    if user_pk and sid:
        try:
            r_pk = requests.get(f"https://i.instagram.com/api/v1/users/{user_pk}/info/", headers=mobile_headers, timeout=3.5)
            if r_pk.status_code == 200:
                u_obj = (r_pk.json().get("user")) or {}
                if u_obj:
                    flw = u_obj.get("follower_count") or (u_obj.get("edge_followed_by") or {}).get("count")
                    if flw:
                        return {
                            "full_name": u_obj.get("full_name") or "",
                            "followers": int(flw)
                        }
        except Exception:
            pass

    if username:
        # 2. Gọi endpoint web_profile_info qua cả Mobile & Web headers
        for host, hdr in [
            ("https://i.instagram.com", mobile_headers),
            ("https://www.instagram.com", web_headers),
        ]:
            try:
                url = f"{host}/api/v1/users/web_profile_info/?username={username}"
                r = requests.get(url, headers=hdr, timeout=3.5)
                if r.status_code == 200:
                    user = ((r.json().get("data") or {}).get("user")) or {}
                    if user:
                        flw = (user.get("edge_followed_by") or {}).get("count") or user.get("follower_count")
                        if flw:
                            return {
                                "full_name": user.get("full_name") or "",
                                "followers": int(flw)
                            }
            except Exception:
                pass

        # 3. Gọi trang Embed Profile công khai: https://www.instagram.com/{username}/embed/
        try:
            emb_url = f"https://www.instagram.com/{username}/embed/"
            r_emb = requests.get(emb_url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            }, timeout=3.5)
            if r_emb.status_code == 200 and r_emb.text:
                flw_emb = extract_followers_from_text(r_emb.text, username, is_direct_profile_page=True)
                fn_emb = extract_fullname_from_text(r_emb.text, username)
                if flw_emb:
                    return {
                        "full_name": fn_emb or "",
                        "followers": flw_emb
                    }
        except Exception:
            pass

    return None


HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def fetch_http_sync(url, timeout_sec=3.5):
    try:
        headers = dict(HTTP_HEADERS)
        sid = load_active_sessionid()
        if sid and "instagram.com" in url:
            headers["Cookie"] = f"sessionid={sid};"
            headers["X-IG-App-ID"] = "936619743392459"
        r = requests.get(url, headers=headers, timeout=timeout_sec, allow_redirects=True)
        if r.status_code == 200 and r.text:
            return r.text
    except Exception:
        pass
    return ""


async def fetch_url_http_fast(url, timeout_sec=3.5):
    return await asyncio.to_thread(fetch_http_sync, url, timeout_sec)


def parse_post_blob(blob, target_username, post_date, found_fn, found_flw):
    if not blob:
        return target_username, post_date, found_fn, found_flw
    if not target_username:
        u_found = extract_instagram_username_from_text(blob)
        if u_found:
            target_username = u_found
    if post_date == 'N/A':
        d_found = extract_date_from_html(blob)
        if d_found != 'N/A':
            post_date = d_found
    if not found_fn and target_username:
        found_fn = extract_fullname_from_text(blob, target_username)
    if not found_flw and target_username:
        found_flw = extract_followers_from_text(blob, target_username)
    return target_username, post_date, found_fn, found_flw


async def scrape_single_instagram_url(stt, url):
    parsed_u = urlparse(url)
    path_parts = [p for p in parsed_u.path.split('/') if p]

    target_username = None
    if len(path_parts) >= 3 and path_parts[1].lower() in ['p', 'reel', 'reels', 'tv']:
        if is_valid_username(path_parts[0]):
            target_username = path_parts[0]

    media_match = re.search(r'/(?:p|reel|reels|tv)/([a-zA-Z0-9_-]+)', parsed_u.path)
    profile_match = re.match(r'^/([a-zA-Z0-9._]{1,30})/?$', parsed_u.path)

    post_date = 'N/A'
    found_fn = None
    found_flw = None
    user_pk = ""

    if media_match:
        shortcode = media_match.group(1)

        # Lớp 0: Giải mã trực tiếp ngày đăng từ mã Shortcode chuẩn của Instagram (0.0001s)
        if len(shortcode) <= 11:
            post_date = decode_instagram_shortcode_date(shortcode)

        # Lớp 1: Gọi thẳng Mobile API nội bộ của Instagram bằng Cookie sessionid
        api_res = await asyncio.to_thread(fetch_ig_private_media_api_sync, shortcode)
        if api_res:
            if api_res.get("post_date") and api_res["post_date"] != "N/A":
                post_date = api_res["post_date"]
            if api_res.get("username") and not target_username:
                target_username = api_res["username"]
            if api_res.get("full_name") and not found_fn:
                found_fn = api_res["full_name"]
            if api_res.get("user_pk"):
                user_pk = api_res["user_pk"]
            if api_res.get("followers"):
                found_flw = api_res["followers"]

        # Lớp 2: Nếu thiếu ngày đăng hoặc username, quét song song Embed & Search Engines
        if post_date == 'N/A' or not target_username:
            q_sc = quote_plus(f'"{shortcode}" instagram')
            emb_cap_html, b_search, br_search, ddg_search = await asyncio.gather(
                fetch_url_http_fast(f"https://www.instagram.com/p/{shortcode}/embed/captioned/", 3.0),
                fetch_url_http_fast(f"https://www.bing.com/search?q={q_sc}", 3.0),
                fetch_url_http_fast(f"https://search.brave.com/search?q={q_sc}", 3.0),
                fetch_url_http_fast(f"https://html.duckduckgo.com/html/?q={q_sc}", 3.0)
            )

            target_username, post_date, found_fn, found_flw = parse_post_blob(
                emb_cap_html, target_username, post_date, found_fn, found_flw
            )

            for s_blob in [b_search, br_search, ddg_search]:
                if not s_blob:
                    continue
                if post_date == 'N/A':
                    post_date = extract_date_from_search_snippet(s_blob, shortcode)
                target_username, post_date, found_fn, found_flw = parse_post_blob(
                    s_blob, target_username, post_date, found_fn, found_flw
                )

    elif profile_match and is_valid_username(profile_match.group(1)):
        target_username = profile_match.group(1)

    return {
        'stt': stt,
        'url': url,
        'username': target_username or '',
        'user_pk': user_pk,
        'full_name': found_fn or '',
        'followers': found_flw,
        'post_date': post_date
    }


async def enrich_profile_info(username, user_pk='', existing_fn='', existing_flw=None):
    if not username:
        return existing_fn or 'N/A', format_followers(existing_flw)

    fn = existing_fn
    flw = existing_flw

    if fn and flw:
        return fn, format_followers(flw)

    # Lớp 1: Gọi Mobile/Web API Profile & Embed Profile của Instagram
    api_prof = await asyncio.to_thread(fetch_ig_private_user_api_sync, username, user_pk)
    if api_prof:
        if not fn and api_prof.get("full_name"):
            fn = api_prof["full_name"]
        if not flw and api_prof.get("followers"):
            flw = api_prof["followers"]

    # Lớp 2: Quét dự phòng qua 4 công cụ tìm kiếm (Bing, Brave, DuckDuckGo, Yahoo)
    if not fn or not flw:
        q_prof = quote_plus(f'site:instagram.com/{username} "Followers"')
        q_prof2 = quote_plus(f'"@{username}" "Followers" instagram')
        b_html, br_html, ddg_html, yh_html = await asyncio.gather(
            fetch_url_http_fast(f"https://www.bing.com/search?q={q_prof}", 3.0),
            fetch_url_http_fast(f"https://search.brave.com/search?q={q_prof}", 3.0),
            fetch_url_http_fast(f"https://html.duckduckgo.com/html/?q={q_prof2}", 3.0),
            fetch_url_http_fast(f"https://search.yahoo.com/search?p={q_prof}", 3.0)
        )
        for html_blob in [b_html, br_html, ddg_html, yh_html]:
            if not html_blob:
                continue
            if not fn:
                fn = extract_fullname_from_text(html_blob, username)
            if not flw:
                flw = extract_followers_from_text(html_blob, username)

    return fn or username, format_followers(flw)


def format_result_block(item):
    stt_label = f"[STT {item['stt']}]" if item.get('stt') else "[KẾT QUẢ]"
    fn = item.get('full_name') or item.get('username') or 'N/A'
    un = f"(@{item['username']})" if item.get('username') else "(Không rõ ID)"
    flw = item.get('followers_fmt') or 'N/A'
    p_date = item.get('post_date') or 'N/A'

    return (
        f"✅ {stt_label}\n"
        f"1. Tên tài khoản: {fn} {un}\n"
        f"2. Số follow: {flw}\n"
        f"3. URL bài viết: {item['url']}\n"
        f"4. Ngày đăng: {p_date}"
    )


def send_telegram_message(token, chat_id, text):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        r = requests.post(url, json={
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": True
        }, timeout=15)
        data = r.json()
        if data.get("ok"):
            return data["result"]["message_id"]
    except Exception:
        pass
    return None


def edit_telegram_message(token, chat_id, message_id, text):
    if not message_id:
        return
    url = f"https://api.telegram.org/bot{token}/editMessageText"
    try:
        requests.post(url, json={
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "disable_web_page_preview": True
        }, timeout=10)
    except Exception:
        pass


def push_to_google_sheet(sheet_url, valid_items):
    if not sheet_url or not valid_items:
        return
    try:
        rows = []
        for it in valid_items:
            rows.append({
                "stt": it.get("stt") or "",
                "account_name": it.get("full_name") or it.get("username") or "N/A",
                "username": f"@{it['username']}" if it.get("username") else "",
                "followers": it.get("followers_fmt") or "N/A",
                "url": it.get("url") or "",
                "post_date": it.get("post_date") or "N/A"
            })
        requests.post(sheet_url, json={"rows": rows}, timeout=15)
    except Exception:
        pass


async def process_batch_urls(stt_url_list, filter_enabled, token=None, chat_id=None, status_msg_id=None):
    t_start = time.time()
    total = len(stt_url_list)
    http_sem = asyncio.Semaphore(25)
    completed_count = 0

    async def limited_scrape(stt, u):
        nonlocal completed_count
        async with http_sem:
            res = await scrape_single_instagram_url(stt, u)
        completed_count += 1
        if token and chat_id and status_msg_id and total >= 10 and (completed_count % 15 == 0 or completed_count == total):
            cutoff_str = get_cutoff_date().strftime('%d/%m/%Y')
            edit_telegram_message(
                token, chat_id, status_msg_id,
                f"⚡ Đang quét siêu tốc ({completed_count}/{total} link)...\n"
                f"📅 Mốc lọc: từ {cutoff_str} trở lên"
            )
        return res

    raw_items = await asyncio.gather(*(limited_scrape(stt, u) for stt, u in stt_url_list))

    cutoff_date = get_cutoff_date()
    valid_items = []
    filtered_out_count = 0

    for it in raw_items:
        if filter_enabled:
            d_obj = parse_ddmmyyyy(it['post_date'])
            if d_obj is None or d_obj < cutoff_date:
                filtered_out_count += 1
                continue
        valid_items.append(it)

    unique_usernames = {}
    for it in valid_items:
        un = it['username'].lower()
        if un:
            if un not in unique_usernames:
                unique_usernames[un] = {
                    'raw_un': it['username'],
                    'user_pk': it.get('user_pk', ''),
                    'fn': it['full_name'],
                    'flw': it['followers']
                }
            else:
                if not unique_usernames[un]['user_pk'] and it.get('user_pk'):
                    unique_usernames[un]['user_pk'] = it['user_pk']
                if not unique_usernames[un]['fn'] and it['full_name']:
                    unique_usernames[un]['fn'] = it['full_name']
                if not unique_usernames[un]['flw'] and it['followers']:
                    unique_usernames[un]['flw'] = it['followers']

    prof_sem = asyncio.Semaphore(20)

    async def fetch_prof(un_key, info):
        async with prof_sem:
            fn, flw_fmt = await enrich_profile_info(info['raw_un'], info['user_pk'], info['fn'], info['flw'])
            return un_key, fn, flw_fmt

    prof_results = await asyncio.gather(*(fetch_prof(k, v) for k, v in unique_usernames.items()))
    prof_map = {k: (fn, flw_fmt) for k, fn, flw_fmt in prof_results}

    for it in valid_items:
        un_key = it['username'].lower()
        if un_key in prof_map:
            it['full_name'], it['followers_fmt'] = prof_map[un_key]
        else:
            it['full_name'] = it['full_name'] or 'N/A'
            it['followers_fmt'] = format_followers(it['followers'])

    elapsed = round(time.time() - t_start, 2)
    return valid_items, filtered_out_count, elapsed


async def run_telegram_bot():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", DEFAULT_TELEGRAM_TOKEN).strip()
    sheet_url = os.environ.get("GOOGLE_SHEET_URL", DEFAULT_SHEET_URL).strip()
    filter_enabled = DEFAULT_FILTER_ENABLED

    me = requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=15).json()
    if not me.get("ok"):
        print("❌ Token Telegram không hợp lệ!")
        return

    init_sid = load_active_sessionid()
    print(f"⚡ BOT @{me['result']['username']} ĐÃ SẴN SÀNG (Chế độ API Siêu Tốc - Không Chromium)! | Cookie: {'ĐÃ NẠP' if init_sid else 'CHƯA CÓ'} | Hôm nay: {get_vn_today().strftime('%d/%m/%Y')} | Mốc giữ bài: >= {get_cutoff_date().strftime('%d/%m/%Y')}")

    offset = None
    while True:
        try:
            resp = await asyncio.to_thread(
                requests.get,
                f"https://api.telegram.org/bot{token}/getUpdates",
                params={"timeout": 25, "offset": offset},
                timeout=35
            )
            data = resp.json()
            if not data.get("ok"):
                await asyncio.sleep(2)
                continue

            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message") or upd.get("edited_message")
                if not msg:
                    continue

                chat_id = msg["chat"]["id"]
                text = msg.get("text") or msg.get("caption") or ""
                cmd = text.strip().lower()
                today_str = get_vn_today().strftime('%d/%m/%Y')
                cutoff_str = get_cutoff_date().strftime('%d/%m/%Y')

                if text.strip().lower().startswith("/set_cookie"):
                    parts = text.strip().split(maxsplit=1)
                    if len(parts) < 2 or not parts[1].strip():
                        send_telegram_message(token, chat_id, "⚠️ Cú pháp đúng: /set_cookie <chuỗi_sessionid>")
                        continue
                    new_sid = parts[1].strip().strip('"\'')
                    save_active_sessionid(new_sid)
                    send_telegram_message(token, chat_id, "✅ Đã cập nhật Cookie Instagram clone mới thành công! Sẵn sàng quét bài.")
                    continue

                if cmd in ["/start", "/help"]:
                    send_telegram_message(token, chat_id,
                        f"⚡ Bot Check Link Instagram (Hôm nay: {today_str})\n"
                        f"📌 Mốc lọc tự động: Giữ bài từ {cutoff_str} trở lên (dưới {cutoff_str} loại bỏ)\n"
                        f"• /loc_on : Bật lọc theo mốc ngày tháng trước\n"
                        f"• /loc_off : Tắt lọc (Lấy tất cả)\n"
                        f"• /set_cookie <sessionid> : Cập nhật cookie nick clone mới\n"
                        f"• /status : Kiểm tra trạng thái & mốc ngày hiện tại"
                    )
                    continue
                elif cmd == "/loc_on":
                    filter_enabled = True
                    send_telegram_message(token, chat_id, f"✅ Đã BẬT bộ lọc: Chỉ giữ bài từ {cutoff_str} trở lên.")
                    continue
                elif cmd == "/loc_off":
                    filter_enabled = False
                    send_telegram_message(token, chat_id, "🔓 Đã TẮT bộ lọc: Hiển thị tất cả bài viết.")
                    continue
                elif cmd == "/status":
                    st = f"BẬT (Giữ từ {cutoff_str} trở lên)" if filter_enabled else "TẮT"
                    ck_st = "ĐÃ NẠP ✅" if load_active_sessionid() else "CHƯA CÓ ⚠️"
                    send_telegram_message(token, chat_id, f"🟢 Bot đang chạy (Chế độ API Siêu Tốc)!\n📅 Hôm nay: {today_str}\n🔑 Cookie Clone: {ck_st}\n⚙️ Bộ lọc: {st}")
                    continue

                items = extract_stt_and_urls(text)
                if not items:
                    continue

                status_msg_id = send_telegram_message(
                    token, chat_id,
                    f"⚡ Đang quét siêu tốc {len(items)} link (Mốc giữ: từ {cutoff_str} trở lên)..."
                )

                valid_items, filtered_out, elapsed = await process_batch_urls(
                    items, filter_enabled, token, chat_id, status_msg_id
                )

                summary = (
                    f"🎉 XONG TRONG {elapsed}s (Mốc lọc: >= {cutoff_str})\n"
                    f"• Nhận: {len(items)} | Hợp lệ (>={cutoff_str}): {len(valid_items)} | Đã loại (<{cutoff_str}): {filtered_out}"
                )
                if status_msg_id:
                    edit_telegram_message(token, chat_id, status_msg_id, summary)
                else:
                    send_telegram_message(token, chat_id, summary)

                if valid_items:
                    chunk_blocks = []
                    current_len = 0
                    for it in valid_items:
                        blk = format_result_block(it)
                        if current_len + len(blk) + 2 > 3800 and chunk_blocks:
                            send_telegram_message(token, chat_id, "\n\n".join(chunk_blocks))
                            chunk_blocks = [blk]
                            current_len = len(blk)
                        else:
                            chunk_blocks.append(blk)
                            current_len += len(blk) + 2

                    if chunk_blocks:
                        send_telegram_message(token, chat_id, "\n\n".join(chunk_blocks))

                    await asyncio.to_thread(push_to_google_sheet, sheet_url, valid_items)

        except Exception as e:
            print(f"⚠️ Lỗi vòng lặp Bot: {e}")
            await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(run_telegram_bot())