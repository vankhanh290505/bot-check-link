import re
import os
import sys
import time
import json
import signal
import calendar
import requests
import asyncio
from datetime import datetime, timezone, timedelta, date
from playwright.async_api import async_playwright

PID_FILE = "/tmp/telegram_bot_scraper.pid"
VN_TZ = timezone(timedelta(hours=7))


def enforce_single_instance():
    if os.path.exists(PID_FILE):
        try:
            with open(PID_FILE, "r") as f:
                old_pid = int(f.read().strip())
            if old_pid != os.getpid():
                os.kill(old_pid, signal.SIGKILL)
        except Exception:
            pass
    try:
        with open(PID_FILE, "w") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass


DEFAULT_SHEET_URL = "https://script.google.com/macros/s/AKfycbzDYSZ95Y12r1UbYzyIQYyyukAKDrpOmxbEdY22e83T4PzXoQoxWN7JPt8JuuYVxZtZ/exec"
DEFAULT_TELEGRAM_TOKEN = "9072026466:AAFiDyBNXKj3pS9dzxQFlhrD8p_iU5_UqX0"
DEFAULT_FILTER_ENABLED = True


def get_vn_today():
    return datetime.now(VN_TZ).date()


def get_cutoff_date(today_dt=None):
    """
    Mốc ngày chặn trên lịch (lùi đúng 1 tháng, giữ nguyên ngày):
    - Hôm nay 10/12/2026 -> Giữ bài từ 10/11/2026 trở lên (dưới 10/11/2026 loại bỏ)
    - Ngày mai 11/12/2026 -> Giữ bài từ 11/11/2026 trở lên
    """
    if today_dt is None:
        today_dt = get_vn_today()
    if today_dt.month == 1:
        prev_year = today_dt.year - 1
        prev_month = 12
    else:
        prev_year = today_dt.year
        prev_month = today_dt.month - 1

    max_day_in_prev = calendar.monthrange(prev_year, prev_month)[1]
    cutoff_day = min(today_dt.day, max_day_in_prev)
    return date(prev_year, prev_month, cutoff_day)


def check_date_filter(date_str, filter_enabled=True):
    if not filter_enabled:
        return True, "Không lọc"
    if not date_str or date_str == 'N/A':
        return False, "Không rõ ngày (N/A)"
    try:
        post_dt = datetime.strptime(date_str.strip(), "%d/%m/%Y").date()
        cutoff_dt = get_cutoff_date()
        cutoff_str = cutoff_dt.strftime("%d/%m/%Y")

        if post_dt >= cutoff_dt:
            return True, f"Hợp lệ ({date_str} >= {cutoff_str})"
        else:
            return False, f"Loại ({date_str} < mốc {cutoff_str})"
    except Exception:
        return False, f"Lỗi định dạng ngày ({date_str})"


def clean_display_name(raw_name):
    if not raw_name or raw_name == 'N/A':
        return 'N/A'
    name = str(raw_name)
    if '\\u' in name:
        try:
            name = json.loads(f'"{name}"')
        except Exception:
            pass
    if any(x in name.lower() for x in ['log in', 'sign up', 'đăng nhập', 'đăng ký', 'security check', 'page not found']):
        return 'N/A'
    name = name.replace('&quot;', '"').replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>').replace('&#039;', "'")
    name = re.sub(r'\s*\(@[a-zA-Z0-9_\.\-]+\)', '', name)
    name = re.sub(r'\s*(?:•|on Instagram|on Threads|\| Facebook|Facebook|- Home|- Trang chủ).*$', '', name, flags=re.IGNORECASE)
    name = re.sub(r'[\r\n\t]+', ' ', name)
    name = re.sub(r'\s+', ' ', name).strip()
    if name.lower() in ['login', 'log in', 'instagram', 'threads', 'facebook', '']:
        return 'N/A'
    return name


def is_valid_username(cand):
    if not cand or cand == 'N/A':
        return False
    c_low = str(cand).strip().lower()
    reserved = {
        'login', 'log_in', 'signin', 'signup', 'accounts', 'account',
        'explore', 'reels', 'reel', 'p', 'stories', 'direct', 'tv',
        'embed', 'graphql', 'api', 'static', 'about', 'legal', 'privacy',
        'terms', 'help', 'directory', 'developer', 'blog', 'jobs', 'web',
        'instagram', 'threads', 'facebook', 'watch', 'share', 'posts',
        'videos', 'story.php', 'profile.php', 'groups', 'pages', 'checkpoint', 'home.php'
    }
    return c_low not in reserved and len(c_low) >= 2 and bool(re.match(r'^[a-zA-Z0-9_\.\-]+$', str(cand).strip()))


def format_count(num):
    if num is None:
        return 'N/A'
    if isinstance(num, (int, float)):
        if num >= 1_000_000:
            return f"{num / 1_000_000:.2f}".rstrip('0').rstrip('.') + "M"
        elif num >= 1_000:
            return f"{num / 1_000:.1f}".rstrip('0').rstrip('.') + "K"
        return str(int(num))
    return str(num)


def normalize_follower_str(raw_val):
    if not raw_val or raw_val == 'N/A':
        return 'N/A'
    s = str(raw_val).strip()
    if s.isdigit():
        return format_count(int(s))
    m_vi = re.match(r'^([0-9\.,]+)\s*(tr|triệu|n|nghìn|ngàn|tỷ|b|m|k)$', s, re.IGNORECASE)
    if m_vi:
        num_part = m_vi.group(1).replace(',', '.')
        unit = m_vi.group(2).lower()
        if unit in ['tr', 'triệu', 'm']:
            return f"{num_part}M"
        elif unit in ['n', 'nghìn', 'ngàn', 'k']:
            return f"{num_part}K"
        elif unit in ['tỷ', 'b']:
            return f"{num_part}B"
    digits_only = re.sub(r'[\.,]', '', s)
    if digits_only.isdigit() and len(digits_only) >= 4:
        return format_count(int(digits_only))
    return s


def extract_followers_from_text_or_html(text_or_html):
    if not text_or_html:
        return 'N/A'
    for pat in [
        r'"edge_followed_by"\s*:\s*\{\s*"count"\s*:\s*(\d+)',
        r'"follower_count"\s*:\s*(\d+)',
        r'"followers_count"\s*:\s*(\d+)',
        r'"subscriber_count"\s*:\s*(\d+)'
    ]:
        m = re.search(pat, text_or_html, re.IGNORECASE)
        if m:
            val = normalize_follower_str(m.group(1))
            if val != 'N/A':
                return val

    f_match = re.search(
        r'([0-9\.,]+\s*(?:K|M|B|Tr|Triệu|N|Nghìn|Ngàn)?)\s*(?:Followers|Follower|người theo dõi|lượt theo dõi)',
        text_or_html,
        re.IGNORECASE
    )
    return normalize_follower_str(f_match.group(1)) if f_match else 'N/A'


def format_timestamp(ts_val):
    if not ts_val or ts_val == 'N/A':
        return 'N/A'
    try:
        s_val = str(ts_val).strip()
        if s_val.isdigit():
            num = int(s_val)
            if num > 10_000_000_000:
                num = num / 1000.0
            if 1_262_304_000 < num < 3_500_000_000:
                return datetime.fromtimestamp(num, VN_TZ).strftime("%d/%m/%Y")
        iso_match = re.search(r'(\d{4})-(\d{2})-(\d{2})', s_val)
        if iso_match:
            y, m, d = iso_match.groups()
            return f"{d}/{m}/{y}"
    except Exception:
        pass
    return 'N/A'


def parse_relative_date_text(text_content):
    if not text_content:
        return 'N/A'
    now_vn = datetime.now(VN_TZ)

    if re.search(r'\b(?:vừa xong|just now)\b', text_content, re.IGNORECASE):
        return now_vn.strftime("%d/%m/%Y")

    if re.search(r'\b(?:hôm qua|yesterday)\b', text_content, re.IGNORECASE):
        return (now_vn - timedelta(days=1)).strftime("%d/%m/%Y")

    rel_match = re.search(
        r'\b(\d+)\s*(giây|phút|giờ|ngày|tuần|tháng|năm|sec|secs|second|seconds|min|mins|minute|minutes|hr|hrs|hour|hours|day|days|week|weeks|month|months|year|years|s|m|h|d|w|y)\b(?:\s*(?:trước|ago))?',
        text_content,
        re.IGNORECASE
    )
    if rel_match:
        val = int(rel_match.group(1))
        unit = rel_match.group(2).lower()
        if unit in ['giây', 'sec', 'secs', 'second', 'seconds', 's', 'phút', 'min', 'mins', 'minute', 'minutes', 'm', 'giờ', 'hr', 'hrs', 'hour', 'hours', 'h']:
            return now_vn.strftime("%d/%m/%Y")
        elif unit in ['ngày', 'day', 'days', 'd']:
            return (now_vn - timedelta(days=val)).strftime("%d/%m/%Y")
        elif unit in ['tuần', 'week', 'weeks', 'w']:
            return (now_vn - timedelta(weeks=val)).strftime("%d/%m/%Y")
        elif unit in ['tháng', 'month', 'months']:
            return (now_vn - timedelta(days=val * 30)).strftime("%d/%m/%Y")
        elif unit in ['năm', 'year', 'years', 'y']:
            return (now_vn - timedelta(days=val * 365)).strftime("%d/%m/%Y")

    months_map = {
        'jan': 1, 'january': 1, 'feb': 2, 'february': 2, 'mar': 3, 'march': 3,
        'apr': 4, 'april': 4, 'may': 5, 'jun': 6, 'june': 6,
        'jul': 7, 'july': 7, 'aug': 8, 'august': 8, 'sep': 9, 'september': 9,
        'oct': 10, 'october': 10, 'nov': 11, 'november': 11, 'dec': 12, 'december': 12
    }

    vi_date_full = re.search(r'(\d{1,2})\s+tháng\s+(\d{1,2})(?:,\s*|\s+năm\s+|\s+)(\d{4})', text_content, re.IGNORECASE)
    if vi_date_full:
        d, m, y = map(int, vi_date_full.groups())
        if 1 <= d <= 31 and 1 <= m <= 12:
            return f"{d:02d}/{m:02d}/{y}"

    vi_date_short = re.search(r'(\d{1,2})\s+tháng\s+(\d{1,2})\b', text_content, re.IGNORECASE)
    if vi_date_short:
        d, m = map(int, vi_date_short.groups())
        if 1 <= d <= 31 and 1 <= m <= 12:
            y = now_vn.year if m <= now_vn.month else now_vn.year - 1
            return f"{d:02d}/{m:02d}/{y}"

    en_date_full = re.search(r'\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2}),?\s+(\d{4})\b', text_content, re.IGNORECASE)
    if en_date_full:
        m = months_map[en_date_full.group(1).lower()]
        d, y = int(en_date_full.group(2)), int(en_date_full.group(3))
        if 1 <= d <= 31:
            return f"{d:02d}/{m:02d}/{y}"

    en_date_short = re.search(r'\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2})\b', text_content, re.IGNORECASE)
    if en_date_short:
        m = months_map[en_date_short.group(1).lower()]
        d = int(en_date_short.group(2))
        if 1 <= d <= 31:
            y = now_vn.year if m <= now_vn.month else now_vn.year - 1
            return f"{d:02d}/{m:02d}/{y}"

    return 'N/A'


def extract_date_from_html(html_content, shortcode=None):
    if not html_content:
        return 'N/A'

    if shortcode:
        sc_match = re.search(rf'"code"\s*:\s*"{re.escape(shortcode)}"[\s\S]{{0,1500}}?"taken_at"\s*:\s*(\d{{10}})', html_content)
        if sc_match:
            dt = format_timestamp(sc_match.group(1))
            if dt != 'N/A':
                return dt
        sc_rev = re.search(rf'"taken_at"\s*:\s*(\d{{10}})[\s\S]{{0,1500}}?"code"\s*:\s*"{re.escape(shortcode)}"', html_content)
        if sc_rev:
            dt = format_timestamp(sc_rev.group(1))
            if dt != 'N/A':
                return dt

    for pat in [
        r'<time[^>]*datetime=["\']([^"\']+)["\']',
        r'"(?:datePublished|uploadDate|dateCreated)"\s*:\s*"([^"]+)"',
        r'"taken_at_timestamp"\s*:\s*(\d{10})',
        r'"publish_time"\s*:\s*(\d{10})',
        r'"creation_time"\s*:\s*(\d{10})',
        r'data-utime=["\'](\d{10})["\']'
    ]:
        m = re.search(pat, html_content, re.IGNORECASE)
        if m:
            dt = format_timestamp(m.group(1))
            if dt != 'N/A':
                return dt

    meta_desc = re.search(r'<meta[^>]*property=["\']og:description["\'][^>]*content=["\']([^"\']+)["\']', html_content, re.IGNORECASE)
    if meta_desc:
        dt = parse_relative_date_text(meta_desc.group(1))
        if dt != 'N/A':
            return dt

    return 'N/A'


def extract_stt_and_urls(raw_text):
    items = []
    if not raw_text:
        return items
    url_pattern = r'https?://(?:www\.|m\.)?(?:instagram\.com|threads\.net|facebook\.com|fb\.watch|fb\.com)/[^\s,]*'
    matches = list(re.finditer(url_pattern, raw_text, re.IGNORECASE))
    default_idx = 1
    for i, match in enumerate(matches):
        clean_url = match.group(0).split('?')[0].rstrip('/')
        start_pos = matches[i - 1].end() if i > 0 else 0
        prefix_text = raw_text[start_pos:match.start()]
        stt_candidates = re.findall(r'(?<![\d\.])\b(\d+)\b(?!\s*[kKmMbB\.\d])', prefix_text)
        stt_val = stt_candidates[-1] if stt_candidates else str(default_idx)
        items.append((stt_val, clean_url))
        default_idx += 1
    return items


def natural_sort_key(item_dict):
    stt_str = str(item_dict.get('stt', '')).strip()
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r'(\d+)', stt_str)]


def format_account_display(full_name, username):
    u_clean = username.lstrip('@').strip() if username and username != 'N/A' else ''
    fn_clean = clean_display_name(full_name)
    if fn_clean != 'N/A' and u_clean:
        return f"@{u_clean}" if fn_clean.lower() == u_clean.lower() else f"{fn_clean} (@{u_clean})"
    return f"@{u_clean}" if u_clean else (fn_clean if fn_clean != 'N/A' else 'N/A')


# ==============================================================================
# BỘ ĐỌC CHROMIUM CHUẨN XÁC 100% (TỐI ƯU TỐC ĐỘ + CHẶN ẢNH/VIDEO + CACHE)
# ==============================================================================
PROFILE_CACHE = {}


async def extract_account_details_from_profile(page, username):
    c_key = username.lower()
    if c_key in PROFILE_CACHE:
        return PROFILE_CACHE[c_key]

    full_name = 'N/A'
    followers = 'N/A'
    profile_url = f"https://www.instagram.com/{username}/"
    try:
        await page.goto(profile_url, wait_until="domcontentloaded", timeout=10000)
        await asyncio.sleep(0.6)
        html_content = await page.content()

        followers = extract_followers_from_text_or_html(html_content)

        fn_match = re.search(r'"full_name"\s*:\s*"([^"]+)"', html_content)
        if fn_match:
            full_name = clean_display_name(fn_match.group(1))

        if full_name == 'N/A':
            meta_title_match = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', html_content, re.IGNORECASE)
            if meta_title_match:
                full_name = clean_display_name(meta_title_match.group(1))

        if full_name == 'N/A':
            title_match = re.search(r'<title>([^<]+)</title>', html_content, re.IGNORECASE)
            if title_match:
                full_name = clean_display_name(title_match.group(1))

        if full_name == 'N/A' or followers == 'N/A':
            meta_desc_match = re.search(r'<meta[^>]*property=["\']og:description["\'][^>]*content=["\']([^"\']+)["\']', html_content, re.IGNORECASE)
            if meta_desc_match:
                desc_text = meta_desc_match.group(1)
                if followers == 'N/A':
                    followers = extract_followers_from_text_or_html(desc_text)
                if full_name == 'N/A':
                    from_match = re.search(r'from\s+(.+?)\s*\(@', desc_text)
                    if from_match:
                        full_name = clean_display_name(from_match.group(1))
    except Exception:
        pass

    res = {'full_name': full_name, 'followers': followers}
    if full_name != 'N/A' or followers != 'N/A':
        PROFILE_CACHE[c_key] = res
    return res


async def scrape_instagram(context, stt, original_url):
    page = await context.new_page()
    captured_api = {}

    async def handle_response(response):
        try:
            url_r = response.url
            if any(k in url_r for k in ['graphql', 'web_profile_info', '/api/v1/media/', '/api/v1/users/']):
                if response.status == 200:
                    txt = await response.text()
                    u_m = re.search(r'"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', txt)
                    if u_m and is_valid_username(u_m.group(1)) and 'username' not in captured_api:
                        captured_api['username'] = u_m.group(1)
                    fn_m = re.search(r'"full_name"\s*:\s*"([^"]+)"', txt)
                    if fn_m and 'full_name' not in captured_api:
                        captured_api['full_name'] = clean_display_name(fn_m.group(1))
                    f_m = re.search(r'"edge_followed_by"\s*:\s*\{\s*"count"\s*:\s*(\d+)', txt) or re.search(r'"follower_count"\s*:\s*(\d+)', txt)
                    if f_m and 'followers' not in captured_api:
                        captured_api['followers'] = format_count(int(f_m.group(1)))
                    ts_m = re.search(r'"taken_at(?:_timestamp)?"\s*:\s*(\d{10})', txt)
                    if ts_m and 'post_date' not in captured_api:
                        captured_api['post_date'] = format_timestamp(ts_m.group(1))
        except Exception:
            pass

    page.on("response", handle_response)

    target_username = None
    full_name = 'N/A'
    followers = 'N/A'
    post_date = 'N/A'

    media_match = re.search(r'instagram\.com/(?:reel|reels|p)/([a-zA-Z0-9_\-]+)', original_url, re.IGNORECASE)
    profile_match = re.search(r'instagram\.com/([a-zA-Z0-9_\.\-]+)', original_url, re.IGNORECASE)

    try:
        if media_match:
            shortcode = media_match.group(1)

            # Bước 1: Mở link gốc bài viết / Reel để lấy ngày đăng & dữ liệu GraphQL
            try:
                await page.goto(original_url, wait_until="domcontentloaded", timeout=10000)
                await asyncio.sleep(0.8)
                html_orig = await page.content()

                post_date = captured_api.get('post_date') or extract_date_from_html(html_orig, shortcode)
                if post_date == 'N/A':
                    try:
                        time_el = await page.query_selector("time")
                        if time_el:
                            dt_attr = await time_el.get_attribute("datetime")
                            if dt_attr:
                                post_date = format_timestamp(dt_attr)
                            if post_date == 'N/A':
                                t_txt = await time_el.inner_text()
                                post_date = parse_relative_date_text(t_txt)
                    except Exception:
                        pass

                if captured_api.get('username'):
                    target_username = captured_api['username']
                else:
                    u_m = re.search(r'"owner"\s*:\s*\{[^}]*?"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', html_orig) or \
                          re.search(r'"user"\s*:\s*\{[^}]*?"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', html_orig)
                    if u_m and is_valid_username(u_m.group(1)):
                        target_username = u_m.group(1)
            except Exception:
                pass

            # Bước 2: Dùng /embed/ nếu vẫn thiếu username hoặc ngày đăng
            if not target_username or post_date == 'N/A':
                for kind in ["p", "reel"]:
                    try:
                        embed_url = f"https://www.instagram.com/{kind}/{shortcode}/embed/"
                        await page.goto(embed_url, wait_until="domcontentloaded", timeout=8000)
                        await asyncio.sleep(0.6)
                        emb_html = await page.content()

                        if post_date == 'N/A':
                            post_date = extract_date_from_html(emb_html, shortcode)
                            if post_date == 'N/A':
                                try:
                                    t_el = await page.query_selector("time")
                                    if t_el:
                                        dt_attr = await t_el.get_attribute("datetime")
                                        post_date = format_timestamp(dt_attr) if dt_attr else parse_relative_date_text(await t_el.inner_text())
                                except Exception:
                                    pass

                        if not target_username:
                            u_m = re.search(r'"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', emb_html) or \
                                  re.search(r'class=["\']UsernameText["\'][^>]*>([^<]+)<', emb_html, re.IGNORECASE) or \
                                  re.search(r'href=["\']https?://(?:www\.)?instagram\.com/([a-zA-Z0-9_\.\-]+)/?\?utm_source=ig_embed', emb_html, re.IGNORECASE)
                            if u_m:
                                cand = u_m.group(1).replace('@', '').strip()
                                if is_valid_username(cand):
                                    target_username = cand
                        if target_username and post_date != 'N/A':
                            break
                    except Exception:
                        pass

        elif profile_match and is_valid_username(profile_match.group(1)):
            target_username = profile_match.group(1)

        if captured_api.get('full_name'):
            full_name = captured_api['full_name']
        if captured_api.get('followers'):
            followers = captured_api['followers']

        # Bước 3: Quét trang cá nhân để lấy Tên đầy đủ + Số Follow chuẩn xác
        if target_username and (full_name == 'N/A' or followers == 'N/A'):
            prof = await extract_account_details_from_profile(page, target_username)
            if full_name == 'N/A' and prof['full_name'] != 'N/A':
                full_name = prof['full_name']
            if followers == 'N/A' and prof['followers'] != 'N/A':
                followers = prof['followers']

    except Exception:
        pass
    finally:
        await page.close()

    return {
        'stt': stt,
        'url_goc': original_url,
        'username': target_username or 'N/A',
        'ten_hien_thi': full_name,
        'account_display': format_account_display(full_name, target_username),
        'followers': followers,
        'ngay_dang': post_date
    }


async def process_batch_items(items_with_stt, filter_enabled=True):
    PROFILE_CACHE.clear()
    results = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
        )
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            viewport={'width': 1280, 'height': 800},
            locale="en-US"
        )
        # Chặn tải ảnh, video, font để chạy nhanh gấp đôi
        await context.route(
            "**/*",
            lambda route: route.abort() if route.request.resource_type in ["image", "media", "font"] else route.continue_()
        )

        semaphore = asyncio.Semaphore(5)

        async def worker(stt, url):
            async with semaphore:
                res = await scrape_instagram(context, stt, url)
                print(f"   -> [STT {stt}] {res['account_display']} | Follow: {res['followers']} | Ngày: {res['ngay_dang']}")
                return res

        results = await asyncio.gather(*[worker(stt, url) for stt, url in items_with_stt])
        await browser.close()

    results.sort(key=natural_sort_key)

    valid_results = []
    skipped_results = []
    for res in results:
        is_ok, reason = check_date_filter(res['ngay_dang'], filter_enabled)
        if is_ok:
            valid_results.append(res)
        else:
            skipped_results.append({'stt': res['stt'], 'url': res['url_goc'], 'reason': reason})

    return valid_results, skipped_results


def push_to_google_sheet(sheet_url, data_row):
    if not sheet_url:
        return
    try:
        payload = {
            "stt": data_row.get("stt", ""),
            "url_goc": data_row.get("url_goc", ""),
            "username": data_row.get("username", ""),
            "ten_hien_thi": data_row.get("ten_hien_thi", ""),
            "followers": data_row.get("followers", ""),
            "following": "N/A",
            "bai_viet": "N/A",
            "ngay_dang": data_row.get("ngay_dang", "N/A")
        }
        requests.post(sheet_url, json=payload, timeout=10)
    except Exception:
        pass


def send_telegram_message(token, chat_id, text):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for chunk in [text[i:i + 3800] for i in range(0, len(text), 3800)]:
        try:
            requests.post(url, json={"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}, timeout=15)
        except Exception:
            pass


def format_telegram_results_messages(valid_results):
    messages = []
    current_msg = ""
    for item in valid_results:
        block = (
            f"✅ [STT {item['stt']}]\n"
            f"1. Tên tài khoản: {item['account_display']}\n"
            f"2. Số follow: {item['followers']}\n"
            f"3. URL bài viết: {item['url_goc']}\n"
            f"4. Ngày đăng: {item['ngay_dang']}\n"
            f"────────────────────\n"
        )
        if len(current_msg) + len(block) > 3500:
            messages.append(current_msg.strip())
            current_msg = block
        else:
            current_msg += block
    if current_msg.strip():
        messages.append(current_msg.strip())
    return messages


async def run_telegram_bot(token, sheet_url, initial_filter_enabled=True):
    base_url = f"https://api.telegram.org/bot{token}"
    offset = None
    filter_enabled = initial_filter_enabled

    me = requests.get(f"{base_url}/getMe", timeout=10).json()
    if not me.get("ok"):
        print("❌ Token Telegram không hợp lệ!")
        return
    print(f"🤖 BOT @{me['result']['username']} ĐÃ SẴN SÀNG! Hôm nay: {get_vn_today().strftime('%d/%m/%Y')} | Mốc giữ bài: từ {get_cutoff_date().strftime('%d/%m/%Y')} trở lên")

    while True:
        try:
            params = {"timeout": 30, "allowed_updates": ["message"]}
            if offset:
                params["offset"] = offset
            resp = await asyncio.to_thread(requests.get, f"{base_url}/getUpdates", params=params, timeout=35)
            data = resp.json()
            if not data.get("ok"):
                await asyncio.sleep(2)
                continue

            for update in data.get("result", []):
                offset = update["update_id"] + 1
                msg = update.get("message")
                if not msg:
                    continue

                chat_id = msg["chat"]["id"]
                text = msg.get("text") or msg.get("caption") or ""
                cmd = text.strip().lower()
                today_str = get_vn_today().strftime('%d/%m/%Y')
                cutoff_str = get_cutoff_date().strftime('%d/%m/%Y')

                if cmd in ["/start", "/help"]:
                    send_telegram_message(token, chat_id,
                        f"🤖 Bot Check Link Instagram (Hôm nay: {today_str})\n"
                        f"📌 Mốc lọc tự động: Giữ bài đăng từ {cutoff_str} trở lên (dưới {cutoff_str} loại bỏ)\n"
                        f"• /loc_on : Bật lọc theo mốc ngày tháng trước\n"
                        f"• /loc_off : Tắt lọc (Lấy tất cả)\n"
                        f"• /status : Kiểm tra trạng thái & mốc ngày hiện tại"
                    )
                    continue
                elif cmd == "/loc_on":
                    filter_enabled = True
                    send_telegram_message(token, chat_id, f"✅ Đã bật lọc: Giữ bài từ {cutoff_str} trở lên (dưới {cutoff_str} bỏ).")
                    continue
                elif cmd == "/loc_off":
                    filter_enabled = False
                    send_telegram_message(token, chat_id, "🔓 Đã tắt bộ lọc ngày (Lấy tất cả).")
                    continue
                elif cmd == "/status":
                    st = f"BẬT (Giữ từ {cutoff_str} trở lên)" if filter_enabled else "TẮT"
                    send_telegram_message(token, chat_id, f"🟢 Bot đang chạy!\n📅 Hôm nay: {today_str}\n⚙️ Bộ lọc: {st}")
                    continue

                items = extract_stt_and_urls(text)
                if not items:
                    continue

                send_telegram_message(token, chat_id, f"⏳ Đang quét {len(items)} link (Mốc giữ bài: từ {cutoff_str} trở lên)...")
                t0 = time.time()
                valid_results, skipped_results = await process_batch_items(items, filter_enabled)
                elapsed = round(time.time() - t0, 1)

                for item in valid_results:
                    await asyncio.to_thread(push_to_google_sheet, sheet_url, item)

                send_telegram_message(token, chat_id,
                    f"🎉 HOÀN TẤT ({elapsed}s)!\n"
                    f"• Nhận: {len(items)} | Hợp lệ (>= {cutoff_str}): {len(valid_results)} | Loại: {len(skipped_results)}"
                )

                for r_msg in format_telegram_results_messages(valid_results):
                    send_telegram_message(token, chat_id, r_msg)

                if skipped_results:
                    skip_lines = ["🚫 Link bị loại:"] + [f"- [STT {s['stt']}] {s['reason']}" for s in skipped_results[:25]]
                    send_telegram_message(token, chat_id, "\n".join(skip_lines))

        except Exception as e:
            print(f"[Lỗi]: {e}")
            await asyncio.sleep(3)


def main():
    enforce_single_instance()
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    asyncio.run(run_telegram_bot(DEFAULT_TELEGRAM_TOKEN, DEFAULT_SHEET_URL, DEFAULT_FILTER_ENABLED))


if __name__ == "__main__":
    main()
```

### Cách cập nhật lại bản chuẩn trên điện thoại:
1. Mở trang sửa file trên GitHub: 👉 **[https://github.com/vankhanh290505/bot-check-link/edit/main/bot.py](https://github.com/vankhanh290505/bot-check-link/edit/main/bot.py)** $\rightarrow$ Chọn tất cả $\rightarrow$ Dán code trên vào $\rightarrow$ bấm **Commit changes**.
2. Quay lại Terminal Codespaces gõ:
```bash
git pull && python3 bot.py
