import re
import os
import sys
import time
import json
import html
import signal
import calendar
import requests
import asyncio
from urllib.parse import quote_plus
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


def decode_unicode_escapes(text):
    if not text:
        return ''
    s = str(text)
    if '\\u' in s:
        try:
            s = bytes(s, 'utf-8').decode('unicode_escape')
            s = s.encode('utf-16', 'surrogatepass').decode('utf-16')
        except Exception:
            try:
                s = json.loads(f'"{s}"')
            except Exception:
                pass
    return html.unescape(s)


def clean_display_name(raw_name):
    if not raw_name or raw_name == 'N/A':
        return 'N/A'
    name = decode_unicode_escapes(raw_name)
    name = re.sub(r'\s*\(@[a-zA-Z0-9_\.\-]+\)', '', name)
    name = re.sub(
        r'\s*(?:•|on Instagram|on Threads|\| Instagram|\| Facebook|Facebook|- Home|- Trang chủ).*$',
        '',
        name,
        flags=re.IGNORECASE
    )
    name = re.sub(r'[\r\n\t]+', ' ', name)
    name = re.sub(r'\s+', ' ', name).strip(' -•|:')

    bad_words = {
        'login', 'log in', 'sign up', 'đăng nhập', 'đăng ký', 'security check',
        'page not found', 'instagram', 'threads', 'facebook', 'video', 'videos',
        'reel', 'reels', 'post', 'posts', 'photo', 'photos', 'watch', 'home', ''
    }
    if name.lower() in bad_words or any(
        x in name.lower() for x in ['log in', 'sign up', 'đăng nhập', 'page not found', 'instagram photos']
    ):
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


def format_count_1dec(num):
    """Làm tròn số follow đến tối đa 1 chữ số thập phân: 1528 -> 1.5K, 44100 -> 44.1K, 2000 -> 2K"""
    if num is None:
        return 'N/A'
    try:
        val = float(num)
        if val >= 1_000_000_000:
            formatted = f"{val / 1_000_000_000:.1f}"
            return (formatted[:-2] if formatted.endswith('.0') else formatted) + "B"
        elif val >= 1_000_000:
            formatted = f"{val / 1_000_000:.1f}"
            return (formatted[:-2] if formatted.endswith('.0') else formatted) + "M"
        elif val >= 1_000:
            formatted = f"{val / 1_000:.1f}"
            return (formatted[:-2] if formatted.endswith('.0') else formatted) + "K"
        return str(int(round(val)))
    except Exception:
        return 'N/A'


def parse_and_round_follower(raw_val):
    """Chuyển mọi định dạng số follow (1,528 | 1.528 | 44.1K | 1.5M) về chuẩn làm tròn 1 chữ số thập phân"""
    if not raw_val or raw_val == 'N/A':
        return 'N/A'
    s = str(raw_val).strip()

    # Trường hợp đã có hậu tố K / M / B / Tr / Nghìn
    m_unit = re.match(r'^([0-9]+(?:[\.,][0-9]+)?)\s*(tr|triệu|n|nghìn|ngàn|tỷ|b|m|k)$', s, re.IGNORECASE)
    if m_unit:
        num_f = float(m_unit.group(1).replace(',', '.'))
        unit = m_unit.group(2).lower()
        mult = 1
        if unit in ['k', 'n', 'nghìn', 'ngàn']:
            mult = 1_000
        elif unit in ['m', 'tr', 'triệu']:
            mult = 1_000_000
        elif unit in ['b', 'tỷ']:
            mult = 1_000_000_000
        return format_count_1dec(num_f * mult)

    # Trường hợp số nguyên có dấu phẩy/chấm ngăn cách hàng nghìn: 1,528 hoặc 1.528 hoặc 1528
    digits_only = re.sub(r'[\.,\s]', '', s)
    if digits_only.isdigit():
        return format_count_1dec(int(digits_only))

    return s


def parse_meta_profile_strict(html_text, target_username):
    full_name = 'N/A'
    followers = 'N/A'
    u_esc = re.escape(target_username)

    # 1. Thẻ og:title & description chứa đúng (@username)
    for m_tag in re.finditer(r'content=["\']([^"\']+)["\']', html_text, re.IGNORECASE):
        content_val = decode_unicode_escapes(m_tag.group(1))
        if re.search(rf'\(@{u_esc}\)', content_val, re.IGNORECASE):
            # Dạng: "अंकित सिंह (@its__ankit_dude) • Instagram..." hoặc "... from अंकित सिंह (@its__ankit_dude)"
            m_from = re.search(rf'from\s+(.+?)\s*\(@{u_esc}\)', content_val, re.IGNORECASE)
            if m_from and full_name == 'N/A':
                cand = clean_display_name(m_from.group(1))
                if cand != 'N/A':
                    full_name = cand
            elif full_name == 'N/A':
                cand = clean_display_name(content_val)
                if cand != 'N/A':
                    full_name = cand

            # Bắt số followers ngay trong cùng thẻ meta đó (VD: "1,528 Followers")
            if followers == 'N/A':
                f_m = re.search(
                    r'\b([0-9]{1,3}(?:[\.,][0-9]{3})+|[0-9]+(?:[\.,][0-9]+)?\s*(?:K|M|B|Tr|Triệu|N|Nghìn|Ngàn)?)\s*(?:Followers|Follower|người theo dõi)\b',
                    content_val,
                    re.IGNORECASE
                )
                if f_m:
                    followers = parse_and_round_follower(f_m.group(1))

    # 2. Bắt trong JSON nội bộ khóa chặt đúng "username":"target_username"
    if full_name == 'N/A':
        for pat_fn in [
            rf'"username"\s*:\s*"{u_esc}"[\s\S]{{0,600}}?"full_name"\s*:\s*"([^"]+)"',
            rf'"full_name"\s*:\s*"([^"]+)"[\s\S]{{0,600}}?"username"\s*:\s*"{u_esc}"'
        ]:
            m_fn = re.search(pat_fn, html_text, re.IGNORECASE)
            if m_fn:
                cand = clean_display_name(m_fn.group(1))
                if cand != 'N/A':
                    full_name = cand
                    break

    if followers == 'N/A':
        for pat_flw in [
            rf'"username"\s*:\s*"{u_esc}"[\s\S]{{0,1500}}?"edge_followed_by"\s*:\s*\{{\s*"count"\s*:\s*(\d+)',
            rf'"edge_followed_by"\s*:\s*\{{\s*"count"\s*:\s*(\d+)[\s\S]{{0,1500}}?"username"\s*:\s*"{u_esc}"',
            rf'"username"\s*:\s*"{u_esc}"[\s\S]{{0,1500}}?"follower_count"\s*:\s*(\d+)',
            rf'"follower_count"\s*:\s*(\d+)[\s\S]{{0,1500}}?"username"\s*:\s*"{u_esc}"'
        ]:
            m_flw = re.search(pat_flw, html_text, re.IGNORECASE)
            if m_flw:
                followers = format_count_1dec(int(m_flw.group(1)))
                break

    return full_name, followers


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
        for pat_sc in [
            rf'"code"\s*:\s*"{re.escape(shortcode)}"[\s\S]{{0,1500}}?"taken_at"\s*:\s*(\d{{10}})',
            rf'"taken_at"\s*:\s*(\d{{10}})[\s\S]{{0,1500}}?"code"\s*:\s*"{re.escape(shortcode)}"'
        ]:
            sc_m = re.search(pat_sc, html_content)
            if sc_m:
                dt = format_timestamp(sc_m.group(1))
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


PROFILE_CACHE = {}


def fetch_profile_exact_sync(username):
    full_name = 'N/A'
    followers = 'N/A'
    u_esc = re.escape(username)

    # Cổng 1: User-Agent chính chủ hệ sinh thái Meta (WhatsApp / Facebook Crawler)
    for ua in [
        "WhatsApp/2.23.20.0",
        "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)"
    ]:
        try:
            r = requests.get(
                f"https://www.instagram.com/{username}/",
                headers={"User-Agent": ua, "Accept": "text/html"},
                timeout=4
            )
            if r.status_code == 200:
                fn, flw = parse_meta_profile_strict(r.text, username)
                if full_name == 'N/A' and fn != 'N/A':
                    full_name = fn
                if followers == 'N/A' and flw != 'N/A':
                    followers = flw
                if full_name != 'N/A' and followers != 'N/A':
                    return {'full_name': full_name, 'followers': followers}
        except Exception:
            pass

    # Cổng 2: Tìm chính xác chuỗi "(@username)" trên DuckDuckGo HTML (không bị Instagram chặn IP Cloud)
    try:
        q = quote_plus(f'"(@{username})" instagram')
        r_ddg = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": f'"(@{username})" instagram'},
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Referer": "https://html.duckduckgo.com/"
            },
            timeout=5
        )
        if r_ddg.status_code == 200:
            ddg_text = decode_unicode_escapes(re.sub(r'<[^>]+>', ' ', r_ddg.text))
            ddg_text = re.sub(r'\s+', ' ', ddg_text)

            # Bắt tiêu đề chuẩn của Instagram: "अंकित सिंह (@its__ankit_dude) • Instagram"
            if full_name == 'N/A':
                m_title = re.search(rf'([^\|\•\-\n]{{1,60}}?)\s*\(@{u_esc}\)', ddg_text, re.IGNORECASE)
                if m_title:
                    cand = clean_display_name(m_title.group(1))
                    if cand != 'N/A':
                        full_name = cand

            # Bắt số followers nằm trong cửa sổ 250 ký tự quanh (@username)
            if followers == 'N/A':
                for m_pos in re.finditer(rf'\(@{u_esc}\)', ddg_text, re.IGNORECASE):
                    win = ddg_text[max(0, m_pos.start() - 220):min(len(ddg_text), m_pos.end() + 220)]
                    f_m = re.search(
                        r'\b([0-9]{1,3}(?:[\.,][0-9]{3})+|[0-9]+(?:[\.,][0-9]+)?\s*(?:K|M|B|Tr|Triệu|N|Nghìn|Ngàn)?)\s*(?:Followers|Follower|người theo dõi)\b',
                        win,
                        re.IGNORECASE
                    )
                    if f_m:
                        followers = parse_and_round_follower(f_m.group(1))
                        break

            if full_name != 'N/A' and followers != 'N/A':
                return {'full_name': full_name, 'followers': followers}
    except Exception:
        pass

    # Cổng 3: Instagram Web Profile API
    try:
        api_url = f"https://www.instagram.com/api/v1/users/web_profile_info/?username={username}"
        headers = {
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1",
            "X-IG-App-ID": "936619743392459",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"https://www.instagram.com/{username}/"
        }
        r_api = requests.get(api_url, headers=headers, timeout=4)
        if r_api.status_code == 200 and r_api.text.startswith("{"):
            user_obj = r_api.json().get("data", {}).get("user", {})
            if user_obj and str(user_obj.get("username", "")).lower() == username.lower():
                if full_name == 'N/A' and user_obj.get("full_name"):
                    full_name = clean_display_name(user_obj.get("full_name"))
                f_cnt = user_obj.get("edge_followed_by", {}).get("count")
                if followers == 'N/A' and f_cnt is not None:
                    followers = format_count_1dec(int(f_cnt))
                if full_name != 'N/A' and followers != 'N/A':
                    return {'full_name': full_name, 'followers': followers}
    except Exception:
        pass

    # Cổng 4: Instagram Profile Embed
    try:
        r_emb = requests.get(
            f"https://www.instagram.com/{username}/embed/",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0.0.0 Safari/537.36"},
            timeout=4
        )
        if r_emb.status_code == 200:
            fn_e, flw_e = parse_meta_profile_strict(r_emb.text, username)
            if full_name == 'N/A' and fn_e != 'N/A':
                full_name = fn_e
            if followers == 'N/A' and flw_e != 'N/A':
                followers = flw_e
            if followers == 'N/A':
                m_emb_f = re.search(r'([0-9]{1,3}(?:[\.,][0-9]{3})+|[0-9]+(?:[\.,][0-9]+)?[KMBkmb]?)\s*(?:Followers|followers)', r_emb.text)
                if m_emb_f:
                    followers = parse_and_round_follower(m_emb_f.group(1))
    except Exception:
        pass

    return {'full_name': full_name, 'followers': followers}


async def resolve_profile_exact(context, username, initial_fn='N/A', initial_followers='N/A'):
    c_key = username.lower()
    if c_key in PROFILE_CACHE:
        return PROFILE_CACHE[c_key]

    full_name = clean_display_name(initial_fn)
    followers = parse_and_round_follower(initial_followers)

    if full_name == 'N/A' or followers == 'N/A':
        api_res = await asyncio.to_thread(fetch_profile_exact_sync, username)
        if full_name == 'N/A' and api_res['full_name'] != 'N/A':
            full_name = api_res['full_name']
        if followers == 'N/A' and api_res['followers'] != 'N/A':
            followers = api_res['followers']

    if full_name == 'N/A' or followers == 'N/A':
        page = await context.new_page()
        captured_prof = {}

        async def on_prof_resp(resp):
            try:
                if resp.status == 200 and any(k in resp.url for k in ['web_profile_info', 'graphql', '/api/v1/users/']):
                    txt = await resp.text()
                    fn_c, flw_c = parse_meta_profile_strict(txt, username)
                    if fn_c != 'N/A':
                        captured_prof['fn'] = fn_c
                    if flw_c != 'N/A':
                        captured_prof['flw'] = flw_c
            except Exception:
                pass

        page.on("response", on_prof_resp)
        try:
            await page.goto(f"https://www.instagram.com/{username}/", wait_until="domcontentloaded", timeout=7500)
            await asyncio.sleep(0.7)
            html_p = await page.content()
            fn_h, flw_h = parse_meta_profile_strict(html_p, username)
            if full_name == 'N/A':
                full_name = captured_prof.get('fn') or fn_h
            if followers == 'N/A':
                followers = captured_prof.get('flw') or flw_h
        except Exception:
            pass
        finally:
            await page.close()

    res = {'full_name': full_name, 'followers': followers}
    if full_name != 'N/A' or followers != 'N/A':
        PROFILE_CACHE[c_key] = res
    return res


async def scan_post_step1(context, stt, original_url):
    page = await context.new_page()
    captured = {}

    async def handle_response(response):
        try:
            url_r = response.url
            if response.status == 200 and any(k in url_r for k in ['graphql', 'web_profile_info', '/api/v1/media/', '/api/v1/users/']):
                txt = await response.text()
                u_m = re.search(r'"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', txt)
                if u_m and is_valid_username(u_m.group(1)) and 'username' not in captured:
                    captured['username'] = u_m.group(1)
                    fn_c, flw_c = parse_meta_profile_strict(txt, u_m.group(1))
                    if fn_c != 'N/A':
                        captured['full_name'] = fn_c
                    if flw_c != 'N/A':
                        captured['followers'] = flw_c
                ts_m = re.search(r'"taken_at(?:_timestamp)?"\s*:\s*(\d{10})', txt)
                if ts_m and 'post_date' not in captured:
                    captured['post_date'] = format_timestamp(ts_m.group(1))
        except Exception:
            pass

    page.on("response", handle_response)

    target_username = None
    post_date = 'N/A'

    media_match = re.search(r'instagram\.com/(?:reel|reels|p)/([a-zA-Z0-9_\-]+)', original_url, re.IGNORECASE)
    profile_match = re.search(r'instagram\.com/([a-zA-Z0-9_\.\-]+)', original_url, re.IGNORECASE)

    try:
        if media_match:
            shortcode = media_match.group(1)
            await page.goto(original_url, wait_until="domcontentloaded", timeout=8000)
            await asyncio.sleep(0.5)
            html_orig = await page.content()

            post_date = captured.get('post_date') or extract_date_from_html(html_orig, shortcode)
            if post_date == 'N/A':
                try:
                    time_el = await page.query_selector("time")
                    if time_el:
                        dt_attr = await time_el.get_attribute("datetime")
                        post_date = format_timestamp(dt_attr) if dt_attr else parse_relative_date_text(await time_el.inner_text())
                except Exception:
                    pass

            if captured.get('username'):
                target_username = captured['username']
            else:
                u_m = re.search(r'"owner"\s*:\s*\{[^}]*?"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', html_orig) or \
                      re.search(r'"user"\s*:\s*\{[^}]*?"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', html_orig)
                if u_m and is_valid_username(u_m.group(1)):
                    target_username = u_m.group(1)

            if post_date == 'N/A' or not target_username:
                await page.goto(f"https://www.instagram.com/p/{shortcode}/embed/", wait_until="domcontentloaded", timeout=6500)
                await asyncio.sleep(0.4)
                emb_html = await page.content()
                if post_date == 'N/A':
                    post_date = extract_date_from_html(emb_html, shortcode)
                if not target_username:
                    u_m = re.search(r'"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', emb_html) or \
                          re.search(r'class=["\']UsernameText["\'][^>]*>([^<]+)<', emb_html, re.IGNORECASE)
                    if u_m and is_valid_username(u_m.group(1).replace('@', '').strip()):
                        target_username = u_m.group(1).replace('@', '').strip()

        elif profile_match and is_valid_username(profile_match.group(1)):
            target_username = profile_match.group(1)

    except Exception:
        pass
    finally:
        await page.close()

    return {
        'stt': stt,
        'url_goc': original_url,
        'username': target_username or 'N/A',
        'ten_hien_thi': captured.get('full_name', 'N/A'),
        'followers': captured.get('followers', 'N/A'),
        'ngay_dang': post_date
    }


async def process_batch_items(items_with_stt, filter_enabled=True):
    PROFILE_CACHE.clear()
    valid_results = []
    skipped_results = []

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
        await context.route(
            "**/*",
            lambda route: route.abort() if route.request.resource_type in ["image", "media", "font", "stylesheet"] else route.continue_()
        )

        sem1 = asyncio.Semaphore(8)

        async def worker_step1(stt, url):
            async with sem1:
                return await scan_post_step1(context, stt, url)

        raw_posts = await asyncio.gather(*[worker_step1(stt, url) for stt, url in items_with_stt])
        raw_posts.sort(key=natural_sort_key)

        passed_posts = []
        for item in raw_posts:
            is_ok, reason = check_date_filter(item['ngay_dang'], filter_enabled)
            if is_ok:
                passed_posts.append(item)
            else:
                skipped_results.append({'stt': item['stt'], 'url': item['url_goc'], 'reason': reason})

        sem2 = asyncio.Semaphore(8)

        async def worker_step2(item):
            async with sem2:
                uname = item['username']
                fn = clean_display_name(item['ten_hien_thi'])
                flw = item['followers']
                if uname != 'N/A':
                    prof = await resolve_profile_exact(context, uname, fn, flw)
                    fn = prof['full_name']
                    flw = prof['followers']
                item['ten_hien_thi'] = fn
                item['followers'] = flw
                item['account_display'] = format_account_display(fn, uname)
                print(f"   -> [STT {item['stt']}] {item['account_display']} | Follow: {flw} | Ngày: {item['ngay_dang']}")
                return item

        valid_results = await asyncio.gather(*[worker_step2(it) for it in passed_posts])
        await browser.close()

    valid_results.sort(key=natural_sort_key)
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
    print(f"🤖 BOT @{me['result']['username']} ĐÃ SẴN SÀNG (BẢN V6)! Hôm nay: {get_vn_today().strftime('%d/%m/%Y')} | Mốc giữ bài: từ {get_cutoff_date().strftime('%d/%m/%Y')} trở lên")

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
                        f"🤖 Bot Check Link Instagram V6 (Hôm nay: {today_str})\n"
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
                    send_telegram_message(token, chat_id, f"🟢 Bot V6 đang chạy!\n📅 Hôm nay: {today_str}\n⚙️ Bộ lọc: {st}")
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
