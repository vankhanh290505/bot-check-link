import re
import csv
import os
import sys
import time
import json
import signal
import requests
import asyncio
from datetime import datetime
from playwright.async_api import async_playwright

# File lưu PID để tự động tắt tiến trình Bot cũ, chống chạy đúp 2 thông báo
PID_FILE = "/tmp/telegram_bot_scraper.pid"


def enforce_single_instance():
    """Đảm bảo tại một thời điểm chỉ có duy nhất 1 tiến trình Bot chạy trên máy chủ"""
    if os.path.exists(PID_FILE):
        try:
            with open(PID_FILE, "r") as f:
                old_pid = int(f.read().strip())
            if old_pid != os.getpid():
                os.kill(old_pid, signal.SIGKILL)
                print(f"🧹 Đã tự động tắt tiến trình Bot cũ (PID: {old_pid}) để tránh nhắn đúp!")
        except Exception:
            pass
    try:
        with open(PID_FILE, "w") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass


# Link Google Sheet Web App mặc định (dự phòng)
DEFAULT_SHEET_URL = "https://script.google.com/macros/s/AKfycbzDYSZ95Y12r1UbYzyIQYyyukAKDrpOmxbEdY22e83T4PzXoQoxWN7JPt8JuuYVxZtZ/exec"

# Token Bot Telegram mặc định của bạn
DEFAULT_TELEGRAM_TOKEN = "9072026466:AAFiDyBNXKj3pS9dzxQFlhrD8p_iU5_UqX0"

# Chế độ chạy mặc định khi khởi động trên GitHub Codespaces ("telegram" hoặc "cli")
AUTO_START_MODE = "telegram"

# Chế độ lọc bài viết mặc định ("1_month" = chỉ giữ bài <= 1 tháng, "off" = lấy tất cả)
DEFAULT_FILTER_MODE = "1_month"


def clean_text(text):
    if not text or text == 'N/A':
        return 'N/A'
    text = str(text)
    text = text.replace('&quot;', '"').replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>').replace('&#039;', "'")
    text = re.sub(r'[\r\n\t]+', ' ', text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


def clean_display_name(raw_name):
    if not raw_name or raw_name == 'N/A':
        return 'N/A'
    name = str(raw_name)
    if '\\u' in name:
        try:
            name = json.loads(f'"{name}"')
        except Exception:
            try:
                name = name.encode('utf-8').decode('unicode_escape')
            except Exception:
                pass
    if any(x in name.lower() for x in ['log in', 'sign up', 'đăng nhập', 'đăng ký', 'security check']):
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
    if c_low in reserved or len(c_low) < 2:
        return False
    return bool(re.match(r'^[a-zA-Z0-9_\.\-]+$', str(cand).strip()))


def format_count(num):
    if num is None:
        return 'N/A'
    if isinstance(num, (int, float)):
        if num >= 1_000_000:
            val = num / 1_000_000
            return f"{val:.2f}".rstrip('0').rstrip('.') + "M"
        elif num >= 1_000:
            val = num / 1_000
            return f"{val:.1f}".rstrip('0').rstrip('.') + "K"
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

    json_patterns = [
        r'"edge_followed_by"\s*:\s*\{\s*"count"\s*:\s*(\d+)',
        r'"follower_count"\s*:\s*(\d+)',
        r'"followers_count"\s*:\s*(\d+)',
        r'"subscriber_count"\s*:\s*(\d+)',
        r'"followers"\s*:\s*\{\s*"count"\s*:\s*(\d+)',
        r'"social_context"\s*:\s*\{\s*"text"\s*:\s*"([0-9\.,]+\s*(?:K|M|B|Tr|N|followers|người theo dõi)?)'
    ]
    for pat in json_patterns:
        m = re.search(pat, text_or_html, re.IGNORECASE)
        if m:
            val = normalize_follower_str(m.group(1))
            if val != 'N/A':
                return val

    meta_patterns = [
        r'<meta[^>]*property=["\']og:description["\'][^>]*content=["\']([^"\']+)["\']',
        r'<meta[^>]*content=["\']([^"\']+)["\'][^>]*property=["\']og:description["\']',
        r'<meta[^>]*name=["\']description["\'][^>]*content=["\']([^"\']+)["\']',
        r'<meta[^>]*content=["\']([^"\']+)["\'][^>]*name=["\']description["\']'
    ]
    for m_pat in meta_patterns:
        meta_m = re.search(m_pat, text_or_html, re.IGNORECASE)
        if meta_m:
            desc = meta_m.group(1)
            f_match = re.search(
                r'([0-9\.,]+\s*(?:K|M|B|Tr|Triệu|N|Nghìn|Ngàn)?)\s*(?:Followers|Follower|người theo dõi|lượt theo dõi|abonnenten|seguidores)',
                desc,
                re.IGNORECASE
            )
            if f_match:
                return normalize_follower_str(f_match.group(1))

    text_match = re.search(
        r'([0-9\.,]+\s*(?:K|M|B|Tr|Triệu|N|Nghìn|Ngàn)?)\s*(?:Followers|Follower|người theo dõi|lượt theo dõi)',
        text_or_html,
        re.IGNORECASE
    )
    if text_match:
        return normalize_follower_str(text_match.group(1))

    return 'N/A'


def format_timestamp(ts_val):
    if not ts_val or ts_val == 'N/A':
        return 'N/A'
    try:
        s_val = str(ts_val).strip()
        if s_val.isdigit():
            num = int(s_val)
            if num > 10_000_000_000:
                num = num / 1000.0
            if 1_262_304_000 < num < 3_000_000_000:
                return datetime.fromtimestamp(num).strftime("%d/%m/%Y")

        iso_match = re.search(r'(\d{4})-(\d{2})-(\d{2})', s_val)
        if iso_match:
            y, m, d = iso_match.groups()
            return f"{d}/{m}/{y}"
    except Exception:
        pass
    return 'N/A'


def instagram_shortcode_to_date(shortcode):
    if not shortcode:
        return 'N/A'
    try:
        alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'
        media_id = 0
        clean_code = shortcode[:11]
        for char in clean_code:
            if char not in alphabet:
                return 'N/A'
            media_id = (media_id * 64) + alphabet.index(char)

        unix_ts = (media_id >> 23) + 1314220021
        if 1_286_323_200 < unix_ts < 2_524_608_000:
            return datetime.fromtimestamp(unix_ts).strftime("%d/%m/%Y")
    except Exception:
        pass
    return 'N/A'


def is_date_within_1_month(date_str, filter_mode="1_month"):
    """
    Kiểm tra ngày đăng có nằm trong vòng 30 ngày trở lại đây tính từ ngày hiện tại trên lịch hay không
    (0 <= số ngày chênh lệch <= 30 ngày).
    """
    if filter_mode == "off":
        return True, "Không áp dụng bộ lọc"

    if not date_str or date_str == 'N/A':
        return False, "Không xác định được ngày đăng (N/A)"

    try:
        post_dt = datetime.strptime(date_str.strip(), "%d/%m/%Y").date()
        today = datetime.now().date()

        days_diff = (today - post_dt).days

        if 0 <= days_diff <= 30:
            return True, f"Hợp lệ (Cách đây {days_diff} ngày - {date_str})"
        elif days_diff < 0:
            return False, f"Ngày tương lai bất thường ({date_str})"
        else:
            return False, f"Quá hạn {days_diff} ngày ({date_str} - Chỉ lấy bài đăng trong vòng 30 ngày trở lại đây)"
    except Exception:
        return False, f"Lỗi định dạng ngày ({date_str})"


def extract_date_from_html(html_content, shortcode=None):
    if not html_content:
        return 'N/A'

    if shortcode:
        sc_pattern = rf'"code"\s*:\s*"{re.escape(shortcode)}"[\s\S]{{0,1500}}?"taken_at"\s*:\s*(\d{{10}})'
        sc_match = re.search(sc_pattern, html_content)
        if sc_match:
            dt = format_timestamp(sc_match.group(1))
            if dt != 'N/A':
                return dt

    time_match = re.search(r'<time[^>]*datetime=["\']([^"\']+)["\']', html_content, re.IGNORECASE)
    if time_match:
        dt = format_timestamp(time_match.group(1))
        if dt != 'N/A':
            return dt

    json_ld_date = re.search(r'"(?:datePublished|uploadDate|dateCreated)"\s*:\s*"([^"]+)"', html_content, re.IGNORECASE)
    if json_ld_date:
        dt = format_timestamp(json_ld_date.group(1))
        if dt != 'N/A':
            return dt

    og_desc = re.search(r'<meta[^>]*property=["\']og:description["\'][^>]*content=["\']([^"\']+)["\']', html_content, re.IGNORECASE)
    if og_desc:
        desc_txt = og_desc.group(1)
        en_date = re.search(r'\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),\s+(\d{4})\b', desc_txt, re.IGNORECASE)
        if en_date:
            try:
                parsed_dt = datetime.strptime(f"{en_date.group(1)} {en_date.group(2)} {en_date.group(3)}", "%B %d %Y")
                return parsed_dt.strftime("%d/%m/%Y")
            except Exception:
                pass
        vi_date = re.search(r'(\d{1,2})\s+tháng\s+(\d{1,2}),?\s+(\d{4})', desc_txt, re.IGNORECASE)
        if vi_date:
            d, m, y = vi_date.groups()
            return f"{int(d):02d}/{int(m):02d}/{y}"

    ts_patterns = [
        r'"taken_at_timestamp"\s*:\s*(\d{10})',
        r'"publish_time"\s*:\s*(\d{10})',
        r'"creation_time"\s*:\s*(\d{10})',
        r'"created_time"\s*:\s*"([^"]+)"'
    ]
    for pat in ts_patterns:
        m = re.search(pat, html_content)
        if m:
            dt = format_timestamp(m.group(1))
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
        full_url = match.group(0)
        clean_url = full_url.split('?')[0].rstrip('/')

        start_pos = matches[i - 1].end() if i > 0 else 0
        prefix_text = raw_text[start_pos:match.start()]

        stt_candidates = re.findall(r'(?<![\d\.])\b(\d+)\b(?!\s*[kKmMbB\.\d])', prefix_text)

        if stt_candidates:
            stt_val = stt_candidates[-1]
        else:
            stt_val = str(default_idx)

        items.append((stt_val, clean_url))
        default_idx += 1

    return items


def natural_sort_key(item_dict):
    stt_str = str(item_dict.get('stt', '')).strip()
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r'(\d+)', stt_str)]


def detect_platform(url):
    url_lower = url.lower()
    if 'threads.net' in url_lower:
        return 'threads'
    elif any(fb in url_lower for fb in ['facebook.com', 'fb.watch', 'fb.com']):
        return 'facebook'
    else:
        return 'instagram'


def parse_instagram_url(url):
    url = url.strip()
    media_match = re.search(r'instagram\.com/(?:reel|reels|p)/([a-zA-Z0-9_\-]+)', url, re.IGNORECASE)
    if media_match:
        return {'type': 'reel', 'shortcode': media_match.group(1), 'url': url}

    profile_match = re.search(r'instagram\.com/([a-zA-Z0-9_\.\-]+)', url, re.IGNORECASE)
    if profile_match:
        username = profile_match.group(1)
        reserved = ['p', 'reel', 'reels', 'stories', 'explore', 'direct', 'accounts', 'tv']
        if username.lower() not in reserved:
            return {'type': 'profile', 'username': username, 'url': f"https://www.instagram.com/{username}/"}

    return None


async def extract_reel_author_and_date(page, shortcode, target_url):
    author_username = None
    author_fullname = 'N/A'
    post_date = instagram_shortcode_to_date(shortcode)
    embed_followers = 'N/A'

    if shortcode:
        embed_urls = [
            f"https://www.instagram.com/p/{shortcode}/embed/",
            f"https://www.instagram.com/reel/{shortcode}/embed/"
        ]
        for embed_url in embed_urls:
            try:
                await page.goto(embed_url, wait_until="domcontentloaded", timeout=12000)
                await asyncio.sleep(0.8)
                content = await page.content()

                if post_date == 'N/A':
                    post_date = extract_date_from_html(content, shortcode)

                if embed_followers == 'N/A':
                    embed_followers = extract_followers_from_text_or_html(content)

                if author_fullname == 'N/A':
                    fn_m = re.search(r'"full_name"\s*:\s*"([^"]+)"', content)
                    if fn_m:
                        try:
                            decoded_fn = fn_m.group(1).encode('utf-8').decode('unicode_escape')
                        except Exception:
                            decoded_fn = fn_m.group(1)
                        cleaned_fn = clean_display_name(decoded_fn)
                        if cleaned_fn != 'N/A':
                            author_fullname = cleaned_fn

                if not author_username:
                    json_u = re.search(r'"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', content) or \
                             re.search(r'\\"/([a-zA-Z0-9_\.\-]+)\\"', content)
                    if json_u and is_valid_username(json_u.group(1)):
                        author_username = json_u.group(1)

                    if not author_username:
                        u_match = re.search(r'class=["\']UsernameText["\'][^>]*>([^<]+)<', content, re.IGNORECASE) or \
                                  re.search(r'instagram\.com/([a-zA-Z0-9_\.\-]+)/', content, re.IGNORECASE)
                        if u_match:
                            cand = u_match.group(1).replace('@', '').strip()
                            if is_valid_username(cand):
                                author_username = cand

                if author_username and post_date != 'N/A':
                    return author_username, author_fullname, post_date, embed_followers
            except Exception:
                pass

    if not author_username or post_date == 'N/A':
        try:
            await page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
            await asyncio.sleep(1.0)
            content = await page.content()

            if post_date == 'N/A':
                post_date = extract_date_from_html(content, shortcode)

            if embed_followers == 'N/A':
                embed_followers = extract_followers_from_text_or_html(content)

            if author_fullname == 'N/A':
                fn_m = re.search(r'"full_name"\s*:\s*"([^"]+)"', content)
                if fn_m:
                    cleaned_fn = clean_display_name(fn_m.group(1))
                    if cleaned_fn != 'N/A':
                        author_fullname = cleaned_fn

            if not author_username:
                og_url = re.search(r'<meta[^>]*property=["\']og:url["\'][^>]*content=["\']([^"\']+)["\']', content, re.IGNORECASE)
                if og_url:
                    u_m = re.search(r'instagram\.com/([a-zA-Z0-9_\.\-]+)/(?:reel|reels|p)/', og_url.group(1), re.IGNORECASE)
                    if u_m and is_valid_username(u_m.group(1)):
                        author_username = u_m.group(1)

            if not author_username:
                og_title = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', content, re.IGNORECASE)
                if og_title:
                    u_match = re.search(r'\(@([a-zA-Z0-9_\.\-]+)\)', og_title.group(1)) or \
                              re.search(r'^([a-zA-Z0-9_\.\-]+)\s+on\s+Instagram', og_title.group(1), re.IGNORECASE)
                    if u_match and is_valid_username(u_match.group(1)):
                        author_username = u_match.group(1)

            if not author_username:
                og_desc = re.search(r'<meta[^>]*property=["\']og:description["\'][^>]*content=["\']([^"\']+)["\']', content, re.IGNORECASE)
                if og_desc:
                    u_match = re.search(r'-\s*([a-zA-Z0-9_\.\-]+)\s+on\s+', og_desc.group(1), re.IGNORECASE) or \
                              re.search(r'\(@([a-zA-Z0-9_\.\-]+)\)', og_desc.group(1))
                    if u_match and is_valid_username(u_match.group(1)):
                        author_username = u_match.group(1)
        except Exception:
            pass

    return author_username, author_fullname, post_date, embed_followers


def fetch_instagram_api(username):
    headers = {
        "User-Agent": "Instagram 275.0.0.27.98 Android (33/13; 420dpi; 1080x2400; samsung; SM-G991B; o1s; exynos2100; en_US; 458229237)",
        "X-IG-App-ID": "936619743392459",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9"
    }
    api_urls = [
        f"https://i.instagram.com/api/v1/users/web_profile_info/?username={username}",
        f"https://www.instagram.com/api/v1/users/web_profile_info/?username={username}",
        f"https://www.instagram.com/{username}/?__a=1&__d=dis"
    ]
    for api_url in api_urls:
        try:
            res = requests.get(api_url, headers=headers, timeout=8)
            if res.status_code == 200 and res.text.strip().startswith('{'):
                data = res.json()
                user = data.get("data", {}).get("user") or data.get("graphql", {}).get("user")
                if user:
                    followers_num = user.get("edge_followed_by", {}).get("count") or user.get("follower_count")
                    full_name = clean_display_name(user.get("full_name"))
                    if followers_num is not None or full_name != 'N/A':
                        return {
                            'username': username,
                            'fullName': full_name if full_name != 'N/A' else f"@{username}",
                            'followerCount': format_count(followers_num) if followers_num is not None else 'N/A',
                        }
        except Exception:
            pass
    return None


def fetch_profile_via_search_fallback(platform, identifier):
    """
    Vượt tường đăng nhập trên Cloud bằng chỉ mục tìm kiếm công khai (DuckDuckGo HTML / Lite)
    để lấy chính xác Tên hiển thị (VD: Sameer Malik) và Số follow (VD: 43.3K)
    """
    if not identifier or identifier == 'N/A':
        return None
    try:
        if platform == 'instagram':
            queries = [
                f'site:instagram.com/{identifier}',
                f'"{identifier}" instagram followers'
            ]
        elif platform == 'threads':
            queries = [f'site:threads.net/@{identifier}']
        else:
            queries = [f'site:facebook.com "{identifier}"']

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9"
        }

        found_name = 'N/A'
        found_followers = 'N/A'

        for q in queries:
            if found_name != 'N/A' and found_followers != 'N/A':
                break
            url = f"https://html.duckduckgo.com/html/?q={requests.utils.quote(q)}"
            res = requests.get(url, headers=headers, timeout=10)
            if res.status_code == 200:
                html = res.text

                # Tìm mẫu chuẩn của Instagram trên Google/DDG: "Sameer Malik (@secular_sameer) • Instagram photos and videos"
                if found_name == 'N/A':
                    title_pattern = rf'([A-Za-z0-9À-ỹ\s\.\-_]+?)\s*\(@{re.escape(identifier)}\)'
                    t_m = re.search(title_pattern, html, re.IGNORECASE)
                    if t_m:
                        cand_name = clean_display_name(t_m.group(1))
                        if cand_name != 'N/A' and cand_name.lower() != identifier.lower():
                            found_name = cand_name

                if found_followers == 'N/A':
                    f_m = re.search(
                        r'([0-9\.,]+\s*(?:K|M|B|Tr|Triệu|N|Nghìn|Ngàn)?)\s*(?:Followers|Follower|người theo dõi)',
                        html,
                        re.IGNORECASE
                    )
                    if f_m:
                        found_followers = normalize_follower_str(f_m.group(1))

            if found_name != 'N/A' or found_followers != 'N/A':
                return {'fullName': found_name, 'followerCount': found_followers}
    except Exception:
        pass
    return None


def format_account_display(full_name, username):
    """
    Định dạng chuẩn tên tài khoản: 'Sameer Malik (@secular_sameer)' nếu có đủ cả 2,
    hoặc '@secular_sameer' nếu tài khoản không đặt tên hiển thị.
    """
    u_clean = username.lstrip('@').strip() if username and username != 'N/A' else ''
    fn_clean = clean_display_name(full_name)

    if fn_clean != 'N/A' and u_clean:
        if fn_clean.lower() == u_clean.lower():
            return f"@{u_clean}"
        return f"{fn_clean} (@{u_clean})"
    elif u_clean:
        return f"@{u_clean}"
    elif fn_clean != 'N/A':
        return fn_clean
    return 'N/A'


async def scrape_instagram(context, stt, original_url):
    parsed = parse_instagram_url(original_url)
    if not parsed:
        return {'stt': stt, 'url_goc': original_url, 'account_display': 'N/A', 'followers': 'N/A', 'ngay_dang': 'N/A'}

    page = await context.new_page()
    post_date = 'N/A'
    embed_followers = 'N/A'
    embed_fullname = 'N/A'

    try:
        target_username = parsed.get('username')

        if parsed['type'] == 'reel':
            shortcode = parsed.get('shortcode')
            target_username, embed_fullname, post_date, embed_followers = await extract_reel_author_and_date(
                page, shortcode, parsed['url']
            )
            if not target_username or not is_valid_username(target_username):
                return {'stt': stt, 'url_goc': original_url, 'account_display': 'N/A', 'followers': embed_followers, 'ngay_dang': post_date}

        # Lớp 1: Gọi API Mobile Instagram
        api_data = await asyncio.to_thread(fetch_instagram_api, target_username)
        if api_data and (api_data.get('followerCount') != 'N/A' or api_data.get('fullName') != f"@{target_username}"):
            fn = api_data.get('fullName') if api_data.get('fullName') != f"@{target_username}" else embed_fullname
            fl = api_data.get('followerCount') if api_data.get('followerCount') != 'N/A' else embed_followers
            if fn != 'N/A' and fl != 'N/A':
                return {
                    'stt': stt,
                    'url_goc': original_url,
                    'account_display': format_account_display(fn, target_username),
                    'followers': fl,
                    'ngay_dang': post_date
                }

        # Lớp 2: Quét trực tiếp trang cá nhân trên trình duyệt
        profile_url = f"https://www.instagram.com/{target_username}/"
        await page.goto(profile_url, wait_until="domcontentloaded", timeout=15000)
        await asyncio.sleep(1.2)
        html_content = await page.content()

        followers = extract_followers_from_text_or_html(html_content)
        if followers == 'N/A':
            followers = embed_followers

        full_name = embed_fullname
        if full_name == 'N/A':
            fn_json = re.search(r'"full_name"\s*:\s*"([^"]+)"', html_content)
            if fn_json:
                full_name = clean_display_name(fn_json.group(1))

        if full_name == 'N/A':
            title_match = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', html_content, re.IGNORECASE)
            if not title_match:
                title_match = re.search(r'<title>([^<]+)</title>', html_content, re.IGNORECASE)
            if title_match:
                full_name = clean_display_name(title_match.group(1))

        # Lớp 3: Nếu bị dính tường đăng nhập trên Cloud (thiếu Tên hiển thị hoặc thiếu Follow), dùng Search Index vượt tường
        if full_name == 'N/A' or followers == 'N/A':
            search_data = await asyncio.to_thread(fetch_profile_via_search_fallback, 'instagram', target_username)
            if search_data:
                if full_name == 'N/A' and search_data.get('fullName') != 'N/A':
                    full_name = search_data['fullName']
                if followers == 'N/A' and search_data.get('followerCount') != 'N/A':
                    followers = search_data['followerCount']

        return {
            'stt': stt,
            'url_goc': original_url,
            'account_display': format_account_display(full_name, target_username),
            'followers': followers,
            'ngay_dang': post_date
        }
    except Exception:
        return {
            'stt': stt,
            'url_goc': original_url,
            'account_display': format_account_display(embed_fullname, parsed.get('username', 'N/A')),
            'followers': embed_followers,
            'ngay_dang': post_date
        }
    finally:
        await page.close()


async def scrape_threads(context, stt, original_url):
    page = await context.new_page()
    try:
        u_match = re.search(r'threads\.net/@([a-zA-Z0-9_\.\-]+)', original_url, re.IGNORECASE)
        username = u_match.group(1) if u_match else 'N/A'

        await page.goto(original_url, wait_until="domcontentloaded", timeout=15000)
        await asyncio.sleep(1.5)
        html_content = await page.content()

        post_date = extract_date_from_html(html_content)
        followers = extract_followers_from_text_or_html(html_content)

        title_match = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', html_content, re.IGNORECASE)
        full_name = clean_display_name(title_match.group(1)) if title_match else 'N/A'

        if (followers == 'N/A' or full_name == 'N/A') and is_valid_username(username):
            profile_url = f"https://www.threads.net/@{username}"
            if original_url.rstrip('/') != profile_url:
                await page.goto(profile_url, wait_until="domcontentloaded", timeout=15000)
                await asyncio.sleep(1.5)
                prof_html = await page.content()
                if followers == 'N/A':
                    followers = extract_followers_from_text_or_html(prof_html)
                if full_name == 'N/A':
                    t_m = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', prof_html, re.IGNORECASE)
                    if t_m:
                        full_name = clean_display_name(t_m.group(1))

        if (followers == 'N/A' or full_name == 'N/A') and is_valid_username(username):
            search_data = await asyncio.to_thread(fetch_profile_via_search_fallback, 'threads', username)
            if search_data:
                if full_name == 'N/A' and search_data.get('fullName') != 'N/A':
                    full_name = search_data['fullName']
                if followers == 'N/A' and search_data.get('followerCount') != 'N/A':
                    followers = search_data['followerCount']

        return {
            'stt': stt,
            'url_goc': original_url,
            'account_display': format_account_display(full_name, username),
            'followers': followers,
            'ngay_dang': post_date
        }
    except Exception:
        return {'stt': stt, 'url_goc': original_url, 'account_display': 'N/A', 'followers': 'N/A', 'ngay_dang': 'N/A'}
    finally:
        await page.close()


async def scrape_facebook(context, stt, original_url):
    page = await context.new_page()
    try:
        await page.goto(original_url, wait_until="domcontentloaded", timeout=18000)
        await asyncio.sleep(2.0)
        html_content = await page.content()
        final_url = page.url

        post_date = extract_date_from_html(html_content)
        followers = extract_followers_from_text_or_html(html_content)

        username = 'N/A'
        u_match = re.search(r'facebook\.com/([a-zA-Z0-9\.]+)', final_url, re.IGNORECASE)
        if u_match and is_valid_username(u_match.group(1)):
            username = u_match.group(1)

        title_match = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', html_content, re.IGNORECASE)
        if not title_match:
            title_match = re.search(r'<title>([^<]+)</title>', html_content, re.IGNORECASE)
        full_name = clean_display_name(title_match.group(1)) if title_match else 'N/A'

        if (followers == 'N/A' or full_name == 'N/A') and username != 'N/A':
            prof_url = f"https://www.facebook.com/{username}"
            if final_url.rstrip('/') != prof_url:
                await page.goto(prof_url, wait_until="domcontentloaded", timeout=15000)
                await asyncio.sleep(1.5)
                prof_html = await page.content()
                if followers == 'N/A':
                    followers = extract_followers_from_text_or_html(prof_html)
                if full_name == 'N/A':
                    t_m = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', prof_html, re.IGNORECASE)
                    if t_m:
                        full_name = clean_display_name(t_m.group(1))

        if followers == 'N/A' and (full_name != 'N/A' or username != 'N/A'):
            search_key = full_name if full_name != 'N/A' else username
            search_data = await asyncio.to_thread(fetch_profile_via_search_fallback, 'facebook', search_key)
            if search_data and search_data.get('followerCount') != 'N/A':
                followers = search_data['followerCount']

        return {
            'stt': stt,
            'url_goc': original_url,
            'account_display': format_account_display(full_name, username),
            'followers': followers,
            'ngay_dang': post_date
        }
    except Exception:
        return {'stt': stt, 'url_goc': original_url, 'account_display': 'N/A', 'followers': 'N/A', 'ngay_dang': 'N/A'}
    finally:
        await page.close()


async def process_single_item(context, semaphore, stt, original_url, idx, total):
    async with semaphore:
        platform = detect_platform(original_url)
        print(f"[{idx}/{total}] [STT: {stt}] [{platform.upper()}] Đang xử lý: {original_url}")

        if platform == 'threads':
            res = await scrape_threads(context, stt, original_url)
        elif platform == 'facebook':
            res = await scrape_facebook(context, stt, original_url)
        else:
            res = await scrape_instagram(context, stt, original_url)

        print(f"    -> Kết quả [STT {stt}]: {res['account_display']} | Follow: {res['followers']} | Ngày: {res['ngay_dang']}")
        return res


async def process_batch_items(items_with_stt, filter_mode="1_month"):
    valid_results = []
    skipped_results = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"]
        )
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            viewport={'width': 1280, 'height': 800},
            locale="en-US"
        )

        semaphore = asyncio.Semaphore(4)
        total = len(items_with_stt)

        tasks = [
            process_single_item(context, semaphore, stt, url, i + 1, total)
            for i, (stt, url) in enumerate(items_with_stt)
        ]

        raw_results = await asyncio.gather(*tasks)
        await browser.close()

    raw_results.sort(key=natural_sort_key)

    for res in raw_results:
        is_valid, reason = is_date_within_1_month(res['ngay_dang'], filter_mode)
        if is_valid:
            valid_results.append(res)
        else:
            skipped_results.append({
                'stt': res['stt'],
                'url': res['url_goc'],
                'reason': reason
            })

    return valid_results, skipped_results


def send_telegram_message(token, chat_id, text):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    MAX_LEN = 3800
    chunks = [text[i:i + MAX_LEN] for i in range(0, len(text), MAX_LEN)]
    for chunk in chunks:
        try:
            requests.post(url, json={"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}, timeout=15)
        except Exception as e:
            print(f"[Lỗi Telegram API]: {e}")


def format_telegram_results_messages(valid_results):
    """
    Định dạng danh sách kết quả hợp lệ gửi trực tiếp vào Telegram theo đúng 4 mục yêu cầu
    """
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


async def run_telegram_bot(token, sheet_url, initial_filter_mode="1_month"):
    base_url = f"https://api.telegram.org/bot{token}"
    offset = None
    filter_mode = initial_filter_mode

    try:
        me = requests.get(f"{base_url}/getMe", timeout=10).json()
        if not me.get("ok"):
            print(f"\n[❌ LỖI TOKEN TELEGRAM]: Token không hợp lệ! ({me.get('description')})")
            return
        bot_username = me["result"]["username"]
        print("\n============================================================")
        print(f"🤖 BOT TELEGRAM @{bot_username} ĐÃ SẴN SÀNG LẮNG NGHE 24/7!")
        print("🖥️ Môi trường chạy: Cloud / GitHub Codespaces (Headless)")
        print("👉 Báo kết quả trực tiếp vào Telegram (Tên tài khoản, Follow, URL, Ngày đăng)!")
        print("============================================================\n")
    except Exception as e:
        print(f"\n[❌ LỖI KẾT NỐI TELEGRAM]: {e}")
        return

    while True:
        try:
            params = {"timeout": 30, "allowed_updates": ["message"]}
            if offset:
                params["offset"] = offset

            resp = await asyncio.to_thread(requests.get, f"{base_url}/getUpdates", params=params, timeout=35)
            data = resp.json()

            if not data.get("ok"):
                await asyncio.sleep(3)
                continue

            for update in data.get("result", []):
                offset = update["update_id"] + 1
                msg = update.get("message")
                if not msg:
                    continue

                chat_id = msg["chat"]["id"]
                text = msg.get("text") or msg.get("caption") or ""
                user_name = msg.get("from", {}).get("first_name", "Bạn")

                if not text:
                    continue

                cmd_lower = text.strip().lower()

                if cmd_lower in ["/start", "/help"]:
                    welcome_msg = (
                        f"👋 Xin chào {user_name}!\n"
                        f"Tôi là Bot Trích Xuất Dữ Liệu Đa Nền Tảng (Instagram, Threads, Facebook) chạy 24/7 trên Cloud.\n\n"
                        f"📌 Cách dùng:\n"
                        f"Chỉ cần dán danh sách STT & Link (hoặc 1 link bất kỳ) vào đây, tôi sẽ tự động lọc và báo kết quả trực tiếp gồm:\n"
                        f"1. Tên tài khoản người đăng\n"
                        f"2. Số follow tài khoản\n"
                        f"3. URL bài viết\n"
                        f"4. Ngày đăng\n\n"
                        f"⚙️ Lệnh điều khiển:\n"
                        f"• /loc_on : Bật lọc bài trong vòng 30 ngày (Mặc định)\n"
                        f"• /loc_off : Tắt lọc (Lấy tất cả bài)\n"
                        f"• /status : Kiểm tra trạng thái Bot"
                    )
                    send_telegram_message(token, chat_id, welcome_msg)
                    continue

                elif cmd_lower == "/loc_on":
                    filter_mode = "1_month"
                    send_telegram_message(token, chat_id, "✅ Đã BẬT chế độ lọc: Chỉ giữ bài đăng trong vòng 30 ngày trở lại đây.")
                    continue

                elif cmd_lower == "/loc_off":
                    filter_mode = "off"
                    send_telegram_message(token, chat_id, "🔓 Đã TẮT chế độ lọc ngày: Lấy toàn bộ link bất kể thời gian đăng.")
                    continue

                elif cmd_lower == "/status":
                    mode_txt = "Bật lọc <= 30 ngày" if filter_mode == "1_month" else "Tắt lọc (Lấy tất cả)"
                    send_telegram_message(token, chat_id, f"🟢 Bot đang hoạt động 24/7 trên Cloud!\n⚙️ Chế độ lọc: {mode_txt}")
                    continue

                items = extract_stt_and_urls(text)
                if not items:
                    send_telegram_message(token, chat_id, "⚠️ Không tìm thấy đường link Instagram, Threads hay Facebook nào trong tin nhắn của bạn.")
                    continue

                mode_label = "Bật lọc <= 30 ngày" if filter_mode == "1_month" else "Tắt lọc (Lấy tất cả)"
                send_telegram_message(
                    token,
                    chat_id,
                    f"🚀 Đã nhận {len(items)} link từ {user_name}!\n⚙️ Chế độ: {mode_label}\n⏳ Đang quét dữ liệu trên Cloud, vui lòng đợi trong giây lát..."
                )

                valid_results, skipped_results = await process_batch_items(items, filter_mode)

                summary = (
                    f"🎉 HOÀN TẤT QUÉT DỮ LIỆU!\n"
                    f"• Tổng số link nhận : {len(items)}\n"
                    f"• Link hợp lệ      : {len(valid_results)} link (Sắp xếp A → Z)\n"
                    f"• Đã tự động lọc bỏ : {len(skipped_results)} link"
                )
                send_telegram_message(token, chat_id, summary)

                if valid_results:
                    result_messages = format_telegram_results_messages(valid_results)
                    for r_msg in result_messages:
                        send_telegram_message(token, chat_id, r_msg)

                if skipped_results:
                    skip_lines = ["🚫 Các link bị loại bỏ:"]
                    for sk in skipped_results[:25]:
                        skip_lines.append(f"- [STT {sk['stt']}] {sk['reason']}")
                    if len(skipped_results) > 25:
                        skip_lines.append(f"... và {len(skipped_results) - 25} link khác.")
                    send_telegram_message(token, chat_id, "\n".join(skip_lines))

        except Exception as e:
            print(f"[Cảnh báo vòng lặp Bot]: {e}")
            await asyncio.sleep(5)


def main():
    enforce_single_instance()
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    try:
        asyncio.run(run_telegram_bot(DEFAULT_TELEGRAM_TOKEN, DEFAULT_SHEET_URL, DEFAULT_FILTER_MODE))
    except KeyboardInterrupt:
        print("\n⚠️ Đã dừng Bot Telegram.")
    except Exception:
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    main()
