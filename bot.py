import re
import csv
import os
import sys
import time
import json
import requests
import asyncio
from datetime import datetime
from playwright.async_api import async_playwright

# Link Google Sheet Web App mặc định
DEFAULT_SHEET_URL = "https://script.google.com/macros/s/AKfycbzDYSZ95Y12r1UbYzyIQYyyukAKDrpOmxbEdY22e83T4PzXoQoxWN7JPt8JuuYVxZtZ/exec"

# Token Bot Telegram mặc định của bạn
DEFAULT_TELEGRAM_TOKEN = "9072026466:AAFiDyBNXKj3pS9dzxQFlhrD8p_iU5_UqX0"

# Chế độ chạy mặc định khi khởi động trên GitHub Codespaces ("telegram" hoặc "cli")
AUTO_START_MODE = "telegram"

# Chế độ lọc bài viết mặc định ("1_month" = chỉ giữ bài <= 1 tháng, "off" = lấy tất cả)
DEFAULT_FILTER_MODE = "1_month"

def clean_text(text):
    """
    Xóa ký tự xuống dòng và giải mã ký tự HTML đặc biệt
    """
    if not text or text == 'N/A':
        return 'N/A'
    text = str(text)
    text = text.replace('&quot;', '"').replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>').replace('&#039;', "'")
    text = re.sub(r'[\r\n\t]+', ' ', text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()

def clean_display_name(raw_name):
    """
    Làm sạch Tên hiển thị ngắn gọn cho các nền tảng MXH
    """
    if not raw_name or raw_name == 'N/A':
        return 'N/A'
    name = str(raw_name)
    if any(x in name.lower() for x in ['log in', 'sign up', 'đăng nhập', 'đăng ký', 'security check']):
        return 'N/A'
    name = name.replace('&quot;', '"').replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>').replace('&#039;', "'")
    name = re.sub(r'\s*\(@[a-zA-Z0-9_\.\-]+\)', '', name)
    name = re.sub(r'\s*(?:•|on Instagram|on Threads|\| Facebook|Facebook|- Home|- Trang chủ).*$', '', name, flags=re.IGNORECASE)
    name = re.sub(r'[\r\n\t]+', ' ', name)
    name = re.sub(r'\s+', ' ', name).strip()
    return name if name else 'N/A'

def format_count(num):
    """
    Định dạng số lượng đếm đẹp mắt (1.5M, 120K...)
    """
    if num is None:
        return 'N/A'
    if isinstance(num, (int, float)):
        if num >= 1_000_000:
            return f"{num/1_000_000:.1f}M".replace('.0M', 'M')
        elif num >= 1_000:
            return f"{num/1_000:.1f}K".replace('.0K', 'K')
        return str(num)
    return str(num)

def format_timestamp(ts_val):
    """
    Chuyển đổi Unix timestamp hoặc chuỗi ISO date sang định dạng DD/MM/YYYY
    """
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
    """
    Giải mã chính xác 100% ngày đăng của Instagram Reel/Post từ mã Shortcode
    """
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
    Kiểm tra ngày đăng (DD/MM/YYYY) có hợp lệ trong khoảng cách tối đa 1 tháng hay không.
    """
    if filter_mode == "off":
        return True, "Không áp dụng bộ lọc"

    if not date_str or date_str == 'N/A':
        return False, "Không xác định được ngày đăng (N/A)"

    try:
        post_dt = datetime.strptime(date_str.strip(), "%d/%m/%Y")
        now = datetime.now()

        current_total_months = now.year * 12 + now.month
        post_total_months = post_dt.year * 12 + post_dt.month

        month_diff = current_total_months - post_total_months

        if 0 <= month_diff <= 1:
            return True, f"Hợp lệ (Tháng {post_dt.month}/{post_dt.year})"
        elif month_diff < 0:
            return False, f"Ngày tương lai bất thường ({date_str})"
        else:
            return False, f"Quá hạn {month_diff} tháng ({date_str} - Chỉ lấy từ tháng trước trở lại đây)"
    except Exception:
        return False, f"Lỗi định dạng ngày ({date_str})"

def extract_date_from_html(html_content, shortcode=None):
    """
    Quét tìm ngày đăng bài viết chuẩn xác từ mã nguồn HTML
    """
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
    """
    Tự động bóc tách TOÀN BỘ cặp (STT, URL) từ văn bản thô bất kỳ
    """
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
    post_date = instagram_shortcode_to_date(shortcode)

    if shortcode:
        embed_urls = [
            f"https://www.instagram.com/p/{shortcode}/embed/",
            f"https://www.instagram.com/reel/{shortcode}/embed/"
        ]
        for embed_url in embed_urls:
            try:
                await page.goto(embed_url, wait_until="domcontentloaded", timeout=12000)
                await asyncio.sleep(0.6)
                content = await page.content()
                
                if post_date == 'N/A':
                    post_date = extract_date_from_html(content, shortcode)

                if not author_username:
                    json_u = re.search(r'"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', content) or \
                             re.search(r'\\"/([a-zA-Z0-9_\.\-]+)\\"', content)
                    if json_u and json_u.group(1).lower() not in ['explore', 'reels', 'p', 'stories', 'direct', 'accounts', 'embed', 'graphql']:
                        author_username = json_u.group(1)
                    
                    if not author_username:
                        u_match = re.search(r'class=["\']UsernameText["\'][^>]*>([^<]+)<', content, re.IGNORECASE) or \
                                  re.search(r'instagram\.com/([a-zA-Z0-9_\.\-]+)/', content, re.IGNORECASE)
                        if u_match:
                            cand = u_match.group(1).replace('@', '').strip()
                            if cand.lower() not in ['explore', 'reels', 'p', 'stories', 'direct', 'accounts', 'embed']:
                                author_username = cand

                if author_username and post_date != 'N/A':
                    return author_username, post_date
            except Exception:
                pass

    if not author_username or post_date == 'N/A':
        try:
            await page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
            await asyncio.sleep(1.0)
            content = await page.content()
            
            if post_date == 'N/A':
                post_date = extract_date_from_html(content, shortcode)

            if not author_username:
                og_url = re.search(r'<meta[^>]*property=["\']og:url["\'][^>]*content=["\']([^"\']+)["\']', content, re.IGNORECASE)
                if og_url:
                    u_m = re.search(r'instagram\.com/([a-zA-Z0-9_\.\-]+)/(?:reel|reels|p)/', og_url.group(1), re.IGNORECASE)
                    if u_m and u_m.group(1).lower() not in ['explore', 'reels', 'p', 'stories', 'direct', 'accounts']:
                        author_username = u_m.group(1)

            if not author_username:
                og_title = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', content, re.IGNORECASE)
                if og_title:
                    u_match = re.search(r'\(@([a-zA-Z0-9_\.\-]+)\)', og_title.group(1)) or \
                              re.search(r'^([a-zA-Z0-9_\.\-]+)\s+on\s+Instagram', og_title.group(1), re.IGNORECASE)
                    if u_match:
                        author_username = u_match.group(1)
        except Exception:
            pass
        
    return author_username, post_date

async def fetch_instagram_api(page, username):
    try:
        api_url = f"https://www.instagram.com/api/v1/users/web_profile_info/?username={username}"
        headers = {
            "X-IG-App-ID": "936619743392459",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "*/*",
            "X-Requested-With": "XMLHttpRequest"
        }
        
        response = await page.request.get(api_url, headers=headers, timeout=10000)
        if response.ok:
            data = await response.json()
            user = data.get('data', {}).get('user', {})
            if user:
                followers = user.get('edge_followed_by', {}).get('count')
                following = user.get('edge_follow', {}).get('count')
                posts = user.get('edge_owner_to_timeline_media', {}).get('count')
                full_name = user.get('full_name')
                
                return {
                    'ten_hien_thi': clean_display_name(full_name) if full_name else 'N/A',
                    'followers': format_count(followers),
                    'following': format_count(following),
                    'bai_viet': format_count(posts)
                }
    except Exception:
        pass
    return None

async def scrape_instagram(page, target_url, stt, filter_mode):
    result = {
        'stt': str(stt),
        'url_goc': target_url,
        'username': 'N/A',
        'ten_hien_thi': 'N/A',
        'followers': 'N/A',
        'following': 'N/A',
        'bai_viet': 'N/A',
        'ngay_dang': 'N/A',
        '_skip': False,
        '_skip_reason': ''
    }

    try:
        parsed = parse_instagram_url(target_url)

        if parsed and parsed['type'] == 'reel':
            shortcode = parsed.get('shortcode')
            print(f"  ➜ [STT {stt} - IG Reel] Bóc tách tác giả & ngày đăng...")
            author_username, post_date = await extract_reel_author_and_date(page, shortcode, target_url)
            result['ngay_dang'] = post_date
            if author_username:
                result['username'] = author_username

            is_valid, reason = is_date_within_1_month(post_date, filter_mode)
            if not is_valid:
                result['_skip'] = True
                result['_skip_reason'] = reason
                return result

        elif parsed and parsed['type'] == 'profile':
            result['username'] = parsed.get('username', 'N/A')

        if result['username'] != 'N/A':
            api_res = await fetch_instagram_api(page, result['username'])
            if api_res:
                result['ten_hien_thi'] = api_res['ten_hien_thi']
                result['followers'] = api_res['followers']
                result['following'] = api_res['following']
                result['bai_viet'] = api_res['bai_viet']
                return result

        profile_url = f"https://www.instagram.com/{result['username']}/" if result['username'] != 'N/A' else target_url
        print(f"  ➜ [STT {stt} - IG] ĐANG TRUY CẬP TRANG CÁ NHÂN: {profile_url}")
        await page.goto(profile_url, wait_until="domcontentloaded", timeout=20000)
        await asyncio.sleep(1.2)

        page_source = await page.content()

        og_desc = re.search(r'<meta[^>]*property=["\']og:description["\'][^>]*content=["\']([^"\']+)["\']', page_source, re.IGNORECASE) or \
                  re.search(r'<meta[^>]*content=["\']([^"\']+)["\'][^>]*property=["\']og:description["\']', page_source, re.IGNORECASE)

        og_title = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', page_source, re.IGNORECASE) or \
                   re.search(r'<meta[^>]*content=["\']([^"\']+)["\'][^>]*property=["\']og:title["\']', page_source, re.IGNORECASE)

        if og_desc:
            desc_text = og_desc.group(1)
            followers = re.search(r'([0-9\.,KMBkmb]+)\s*(?:Followers|Follower|người theo dõi)', desc_text, re.IGNORECASE)
            following = re.search(r'([0-9\.,KMBkmb]+)\s*(?:Following|Đang theo dõi)', desc_text, re.IGNORECASE)
            posts = re.search(r'([0-9\.,KMBkmb]+)\s*(?:Posts|Bài viết)', desc_text, re.IGNORECASE)

            if followers: result['followers'] = followers.group(1)
            if following: result['following'] = following.group(1)
            if posts: result['bai_viet'] = posts.group(1)

        if og_title:
            title_text = og_title.group(1)
            u_match = re.search(r'\(@([a-zA-Z0-9_\.\-]+)\)', title_text)
            if u_match and result['username'] == 'N/A':
                result['username'] = u_match.group(1)
            result['ten_hien_thi'] = clean_display_name(title_text)

        if result['followers'] == 'N/A':
            m_f = re.search(r'"edge_followed_by"\s*:\s*\{\s*"count"\s*:\s*(\d+)', page_source)
            if m_f: result['followers'] = format_count(int(m_f.group(1)))

        if result['following'] == 'N/A':
            m_fl = re.search(r'"edge_follow"\s*:\s*\{\s*"count"\s*:\s*(\d+)', page_source)
            if m_fl: result['following'] = format_count(int(m_fl.group(1)))

        if result['bai_viet'] == 'N/A':
            m_p = re.search(r'"edge_owner_to_timeline_media"\s*:\s*\{\s*"count"\s*:\s*(\d+)', page_source)
            if m_p: result['bai_viet'] = format_count(int(m_p.group(1)))

    except Exception as e:
        print(f"  ❌ [Lỗi Instagram] STT {stt}: {e}")

    return result

async def scrape_threads(page, target_url, stt, filter_mode):
    result = {
        'stt': str(stt),
        'url_goc': target_url,
        'username': 'N/A',
        'ten_hien_thi': 'N/A',
        'followers': 'N/A',
        'following': 'N/A',
        'bai_viet': 'N/A',
        'ngay_dang': 'N/A',
        '_skip': False,
        '_skip_reason': ''
    }

    try:
        user_match = re.search(r'threads\.net/@([a-zA-Z0-9_\.\-]+)', target_url, re.IGNORECASE)
        author_username = user_match.group(1) if user_match else None
        is_post_url = '/post/' in target_url.lower()

        if is_post_url or not author_username:
            print(f"  ➜ [STT {stt} - Threads] Đang quét ngày đăng & tác giả bài viết...")
            await page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(1.2)
            content = await page.content()
            
            post_sc = re.search(r'/post/([a-zA-Z0-9_\-]+)', target_url)
            sc_val = post_sc.group(1) if post_sc else None
            
            if sc_val:
                result['ngay_dang'] = instagram_shortcode_to_date(sc_val)
            if result['ngay_dang'] == 'N/A':
                result['ngay_dang'] = extract_date_from_html(content, sc_val)
            
            if not author_username:
                m = re.search(r'threads\.net/@([a-zA-Z0-9_\.\-]+)', content, re.IGNORECASE) or \
                    re.search(r'"username":"([a-zA-Z0-9_\.\-]+)"', content)
                if m:
                    author_username = m.group(1)

            if is_post_url:
                is_valid, reason = is_date_within_1_month(result['ngay_dang'], filter_mode)
                if not is_valid:
                    result['_skip'] = True
                    result['_skip_reason'] = reason
                    return result

        if author_username:
            result['username'] = author_username
            profile_url = f"https://www.threads.net/@{author_username}"
            print(f"  ➜ [STT {stt} - Threads] ĐANG TRUY CẬP TRANG CÁ NHÂN: {profile_url}")
            await page.goto(profile_url, wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(1.2)
        else:
            await page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(1.2)

        page_source = await page.content()
        og_desc = re.search(r'<meta[^>]*property=["\']og:description["\'][^>]*content=["\']([^"\']+)["\']', page_source, re.IGNORECASE)
        og_title = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', page_source, re.IGNORECASE)

        if og_title:
            result['ten_hien_thi'] = clean_display_name(og_title.group(1))

        if og_desc:
            desc_text = og_desc.group(1)
            followers = re.search(r'([0-9\.,KMBkmb]+)\s*(?:Followers|Follower|người theo dõi)', desc_text, re.IGNORECASE)
            following = re.search(r'([0-9\.,KMBkmb]+)\s*(?:Following|Đang theo dõi)', desc_text, re.IGNORECASE)
            if followers: result['followers'] = followers.group(1)
            if following: result['following'] = following.group(1)

    except Exception as e:
        print(f"  ❌ [Lỗi Threads] STT {stt}: {e}")

    return result

async def scrape_facebook(page, target_url, stt, filter_mode):
    result = {
        'stt': str(stt),
        'url_goc': target_url,
        'username': 'N/A',
        'ten_hien_thi': 'N/A',
        'followers': 'N/A',
        'following': 'N/A',
        'bai_viet': 'N/A',
        'ngay_dang': 'N/A',
        '_skip': False,
        '_skip_reason': ''
    }

    try:
        print(f"  ➜ [STT {stt} - FB] Đang truy cập Facebook: {target_url}")
        
        await page.goto(target_url, wait_until="domcontentloaded", timeout=22000)
        await asyncio.sleep(1.5)
        page_source = await page.content()

        if any(x in page.url.lower() for x in ['/login', 'login.php', 'checkpoint']):
            print(f"  ⚠️ [STT {stt} - FB] Phát hiện Login Wall, đang chuyển qua Gateway m.facebook.com...")
            m_url = target_url.replace('www.facebook.com', 'm.facebook.com').replace('facebook.com', 'm.facebook.com')
            await page.goto(m_url, wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(1.5)
            page_source = await page.content()

        result['ngay_dang'] = extract_date_from_html(page_source)

        is_post_or_video = any(x in target_url.lower() for x in ['/reel/', '/videos/', '/watch', '/posts/', '/share/', 'fb.watch', 'story.php'])
        if is_post_or_video:
            is_valid, reason = is_date_within_1_month(result['ngay_dang'], filter_mode)
            if not is_valid:
                result['_skip'] = True
                result['_skip_reason'] = reason
                return result

        og_title = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', page_source, re.IGNORECASE) or \
                   re.search(r'<meta[^>]*name=["\']title["\'][^>]*content=["\']([^"\']+)["\']', page_source, re.IGNORECASE) or \
                   re.search(r'<title>([^<]+)</title>', page_source, re.IGNORECASE)

        if og_title:
            raw_title = og_title.group(1)
            if not any(x in raw_title.lower() for x in ['log in', 'sign up', 'đăng nhập', 'đăng ký', 'security check']):
                clean_title = re.sub(r'^(?:Video|Reel|Bài viết|Post)\s*(?:của|by|from)\s*', '', raw_title, flags=re.IGNORECASE)
                clean_title = re.sub(r'\s*(?:\||-)\s*Facebook.*$', '', clean_title, flags=re.IGNORECASE)
                result['ten_hien_thi'] = clean_display_name(clean_title)

        canonical_match = re.search(r'<link[^>]*rel=["\']canonical["\'][^>]*href=["\']([^"\']+)["\']', page_source, re.IGNORECASE)
        check_url = canonical_match.group(1) if canonical_match else page.url

        author_m = re.search(r'facebook\.com/([a-zA-Z0-9\.\-_]+)/(?:reels|videos|posts)', check_url, re.IGNORECASE) or \
                   re.search(r'facebook\.com/([a-zA-Z0-9\.\-_]+)', check_url, re.IGNORECASE) or \
                   re.search(r'facebook\.com/profile\.php\?id=(\d+)', check_url, re.IGNORECASE)

        if author_m:
            cand_user = author_m.group(1)
            reserved = ['profile.php', 'watch', 'reel', 'reels', 'share', 'posts', 'videos', 'story.php', 'login', 'groups', 'pages', 'checkpoint', 'home.php']
            if cand_user.lower() not in reserved:
                result['username'] = cand_user
            elif cand_user == 'profile.php':
                id_match = re.search(r'id=(\d+)', check_url)
                if id_match:
                    result['username'] = f"profile.php?id={id_match.group(1)}"

        if result['username'] != 'N/A' and is_post_or_video:
            profile_url = f"https://www.facebook.com/{result['username']}"
            print(f"  ➜ [STT {stt} - FB] Chuyển tới Trang cá nhân/Fanpage: {profile_url}")
            try:
                await page.goto(profile_url, wait_until="domcontentloaded", timeout=20000)
                await asyncio.sleep(1.5)
                page_source = await page.content()

                p_title = re.search(r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)["\']', page_source, re.IGNORECASE) or \
                          re.search(r'<title>([^<]+)</title>', page_source, re.IGNORECASE)
                if p_title and not any(x in p_title.group(1).lower() for x in ['log in', 'đăng nhập']):
                    result['ten_hien_thi'] = clean_display_name(p_title.group(1))
            except Exception:
                pass

        og_desc = re.search(r'<meta[^>]*property=["\']og:description["\'][^>]*content=["\']([^"\']+)["\']', page_source, re.IGNORECASE) or \
                  re.search(r'<meta[^>]*name=["\']description["\'][^>]*content=["\']([^"\']+)["\']', page_source, re.IGNORECASE)

        if og_desc:
            desc_text = og_desc.group(1)
            followers = re.search(r'([0-9\.,KMBkmb]+)\s*(?:followers|follower|người theo dõi|lượt theo dõi|abonnenten|seguidores)', desc_text, re.IGNORECASE) or \
                        re.search(r'([0-9\.,KMBkmb]+)\s*(?:likes|lượt thích|người thích)', desc_text, re.IGNORECASE)
            if followers:
                result['followers'] = followers.group(1)

        if result['followers'] == 'N/A':
            f_patterns = [
                r'"follower_count"\s*:\s*(\d+)',
                r'"followers_count"\s*:\s*(\d+)',
                r'"subscriber_count"\s*:\s*(\d+)',
                r'"followers"\s*:\s*\{\s*"count"\s*:\s*(\d+)',
                r'([0-9\.,KMBkmb]+)\s*(?:người theo dõi|followers|lượt theo dõi|lượt thích|likes)',
            ]
            for pat in f_patterns:
                f_match = re.search(pat, page_source, re.IGNORECASE)
                if f_match:
                    val = f_match.group(1)
                    result['followers'] = format_count(int(val)) if val.isdigit() else val
                    break

    except Exception as e:
        print(f"  ❌ [Lỗi Facebook] STT {stt}: {e}")

    return result

async def scrape_single_url(context, stt, target_url, filter_mode):
    page = await context.new_page()
    platform = detect_platform(target_url)
    
    try:
        if platform == 'threads':
            result = await scrape_threads(page, target_url, stt, filter_mode)
        elif platform == 'facebook':
            result = await scrape_facebook(page, target_url, stt, filter_mode)
        else:
            result = await scrape_instagram(page, target_url, stt, filter_mode)
            
        result['ten_hien_thi'] = clean_display_name(result.get('ten_hien_thi', 'N/A'))
        result['username'] = clean_text(result.get('username', 'N/A')).replace('@', '')
        result['followers'] = clean_text(result.get('followers', 'N/A'))
        result['following'] = clean_text(result.get('following', 'N/A'))
        result['bai_viet'] = clean_text(result.get('bai_viet', 'N/A'))
        result['ngay_dang'] = clean_text(result.get('ngay_dang', 'N/A'))
        return result
    except Exception:
        return {
            'stt': str(stt),
            'url_goc': target_url,
            'username': 'N/A',
            'ten_hien_thi': 'N/A',
            'followers': 'N/A',
            'following': 'N/A',
            'bai_viet': 'N/A',
            'ngay_dang': 'N/A',
            '_skip': False,
            '_skip_reason': ''
        }
    finally:
        await page.close()

async def send_to_google_sheet(sheet_url, data_dict):
    payload = {k: v for k, v in data_dict.items() if not k.startswith('_')}
    try:
        response = await asyncio.to_thread(requests.post, sheet_url, json=payload, timeout=15)
        if response.status_code == 200:
            print(f"  ✓ [STT {payload.get('stt')}] @{payload.get('username')} | Followers: {payload.get('followers')} | Ngày đăng: {payload.get('ngay_dang')} -> ĐÃ GHI VÀO SHEET!")
            return True
        else:
            print(f"  ❌ Lỗi kết nối Google Sheet (Status: {response.status_code})")
            return False
    except Exception as e:
        print(f"  ❌ Lỗi gửi dữ liệu Google Sheet: {e}")
        return False

async def worker(context, queue, worker_id, filter_mode, stats):
    await asyncio.sleep(worker_id * 0.3)
    
    while True:
        try:
            stt, url = await queue.get()
        except asyncio.CancelledError:
            break
            
        print(f"\n⚡ [Luồng #{worker_id}] Đang kiểm tra STT [{stt}]: {url}")
        try:
            res = await scrape_single_url(context, stt, url, filter_mode)
            if res.get('_skip'):
                stats['skipped'] += 1
                stats['skipped_list'].append((stt, url, res.get('_skip_reason')))
                print(f"  🚫 [BỎ QUA - STT {stt}] {res.get('_skip_reason')} -> Không ghi lên Sheet.")
            else:
                stats['valid_results'].append(res)
                print(f"  ✅ [HỢP LỆ - STT {stt}] @{res.get('username')} | Followers: {res.get('followers')} | Ngày đăng: {res.get('ngay_dang')}")
        except Exception as err:
            print(f"  ❌ [Luồng #{worker_id}] Lỗi xử lý STT [{stt}]: {err}")
        finally:
            queue.task_done()

def is_headless_environment():
    """
    Tự động nhận diện môi trường Cloud (GitHub Codespaces / Linux Server không màn hình)
    """
    if os.environ.get("CODESPACES") == "true" or os.environ.get("GITHUB_ACTIONS") == "true":
        return True
    if sys.platform != "win32" and not os.environ.get("DISPLAY"):
        return True
    return False

async def process_batch_items(items, sheet_url, filter_mode, progress_callback=None):
    items.sort(key=lambda pair: [int(p) if p.isdigit() else p.lower() for p in re.split(r'(\d+)', str(pair[0]).strip())])

    CONCURRENCY_LIMIT = 4
    stats = {'accepted': 0, 'skipped': 0, 'skipped_list': [], 'valid_results': []}
    use_headless = is_headless_environment()

    async with async_playwright() as p:
        browser = None
        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-dev-shm-usage"
        ]

        if not use_headless:
            for channel in ["chrome", "msedge"]:
                try:
                    browser = await p.chromium.launch(
                        channel=channel,
                        headless=True,
                        args=launch_args
                    )
                    break
                except Exception:
                    continue

        if not browser:
            try:
                browser = await p.chromium.launch(
                    headless=use_headless,
                    args=launch_args
                )
            except Exception:
                print("\n⏳ Đang tự động cài đặt lõi trình duyệt Chromium...")
                import subprocess
                subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)
                browser = await p.chromium.launch(
                    headless=use_headless,
                    args=launch_args
                )
        
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            viewport={'width': 1280, 'height': 800}
        )

        queue = asyncio.Queue()
        for stt, url in items:
            await queue.put((stt, url))

        workers = [
            asyncio.create_task(worker(context, queue, i + 1, filter_mode, stats))
            for i in range(CONCURRENCY_LIMIT)
        ]

        await queue.join()

        for w in workers:
            w.cancel()

        await browser.close()

    sorted_results = sorted(stats['valid_results'], key=natural_sort_key)

    if sorted_results:
        print(f"\n📤 Đang ghi tuần tự {len(sorted_results)} link hợp lệ vào Google Sheet theo đúng thứ tự STT (A -> Z)...")
        if progress_callback:
            await progress_callback(f"📤 Đã quét xong! Đang đẩy {len(sorted_results)} link hợp lệ lên Google Sheet theo đúng thứ tự STT...")
        for res_item in sorted_results:
            ok = await send_to_google_sheet(sheet_url, res_item)
            if ok:
                stats['accepted'] += 1

    return stats

async def telegram_api_call(token, method, payload=None, timeout=35):
    url = f"https://api.telegram.org/bot{token}/{method}"
    try:
        if payload:
            resp = await asyncio.to_thread(requests.post, url, json=payload, timeout=timeout)
        else:
            resp = await asyncio.to_thread(requests.get, url, timeout=timeout)
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        pass
    return None

async def run_telegram_bot(bot_token, sheet_url, initial_filter_mode):
    filter_mode = initial_filter_mode
    offset = 0

    me_info = await telegram_api_call(bot_token, "getMe", timeout=10)
    if not me_info or not me_info.get("ok"):
        print("\n❌ Token Bot Telegram không hợp lệ hoặc mất kết nối mạng! Vui lòng kiểm tra lại.")
        return

    bot_username = me_info["result"].get("username", "Bot")
    env_label = "Cloud / GitHub Codespaces (Headless)" if is_headless_environment() else "Máy tính cá nhân"

    print("\n" + "="*80)
    print(f" 🤖 BOT TELEGRAM @{bot_username} ĐÃ SẴN SÀNG LẮNG NGHE 24/7!")
    print(f" 🖥️ Môi trường chạy: {env_label}")
    print(" 👉 Bây giờ bạn có thể đóng trình duyệt và nhắn tin gửi link cho Bot bất cứ lúc nào!")
    print("="*80 + "\n")

    old_updates = await telegram_api_call(bot_token, "getUpdates", {"offset": -1, "timeout": 1}, timeout=5)
    if old_updates and old_updates.get("ok") and old_updates.get("result"):
        offset = old_updates["result"][-1]["update_id"] + 1

    while True:
        try:
            updates_data = await telegram_api_call(
                bot_token,
                "getUpdates",
                {"offset": offset, "timeout": 25},
                timeout=30
            )

            if not updates_data or not updates_data.get("ok"):
                await asyncio.sleep(2)
                continue

            for update in updates_data.get("result", []):
                offset = update["update_id"] + 1
                msg = update.get("message") or update.get("edited_message")
                if not msg:
                    continue

                chat_id = msg["chat"]["id"]
                sender_name = msg.get("from", {}).get("first_name", "Bạn")
                raw_text = msg.get("text") or msg.get("caption") or ""
                text_clean = raw_text.strip()

                if not text_clean:
                    continue

                async def send_tg(reply_text):
                    await telegram_api_call(bot_token, "sendMessage", {
                        "chat_id": chat_id,
                        "text": reply_text,
                        "disable_web_page_preview": True
                    }, timeout=15)

                if text_clean.lower() in ["/start", "/help"]:
                    await send_tg(
                        f"👋 Xin chào {sender_name}! Bot Quét Đa Nền Tảng (IG / Threads / FB) đang chạy trên Cloud 24/7.\n\n"
                        f"📌 Cách dùng: Chỉ cần dán 1 link hoặc cả danh sách nhiều link vào đây, tôi sẽ tự động quét, lọc ngày đăng, sắp xếp STT A→Z và điền thẳng vào Google Sheet!\n\n"
                        f"⚙️ Lệnh điều khiển:\n"
                        f"• /loc on - Bật lọc bài cũ > 1 tháng\n"
                        f"• /loc off - Tắt lọc (lấy tất cả)\n"
                        f"• /status - Xem trạng thái máy chủ"
                    )
                    continue

                if text_clean.lower() == "/loc on":
                    filter_mode = "1_month"
                    await send_tg("✅ Đã BẬT chế độ lọc: Chỉ giữ bài đăng trong vòng 1 tháng gần nhất.")
                    continue

                if text_clean.lower() == "/loc off":
                    filter_mode = "off"
                    await send_tg("✅ Đã TẮT chế độ lọc: Sẽ quét và đẩy toàn bộ mọi link lên Google Sheet.")
                    continue

                if text_clean.lower() == "/status":
                    mode_label = "BẬT (Chỉ lấy bài <= 1 tháng)" if filter_mode == "1_month" else "TẮT (Lấy tất cả)"
                    await send_tg(f"🟢 Máy chủ Cloud đang ONLINE 24/7!\n🔍 Chế độ lọc hiện tại: {mode_label}")
                    continue

                items = extract_stt_and_urls(text_clean)
                if not items:
                    await send_tg("⚠️ Không tìm thấy link Instagram, Threads hoặc Facebook hợp lệ trong tin nhắn của bạn.")
                    continue

                mode_txt = "Bật lọc <= 1 tháng" if filter_mode == "1_month" else "Tắt lọc (Lấy hết)"
                print(f"\n📩 [Telegram] Nhận được {len(items)} link từ {sender_name}!")
                await send_tg(
                    f"🚀 Đã nhận {len(items)} link từ {sender_name}!\n"
                    f"⚙️ Chế độ: {mode_txt}\n"
                    f"⏳ Đang xử lý song song 4 luồng trên Cloud, vui lòng đợi trong giây lát..."
                )

                stats = await process_batch_items(items, sheet_url, filter_mode, progress_callback=send_tg)

                summary_lines = [
                    f"🎉 HOÀN TẤT QUÉT & ĐẨY GOOGLE SHEET!",
                    f"• Tổng số link nhận : {len(items)}",
                    f"• Đã ghi vào Sheet  : {stats['accepted']} link (Đúng thứ tự A → Z)",
                    f"• Đã tự động lọc bỏ : {stats['skipped']} link"
                ]

                if stats['skipped_list']:
                    summary_lines.append("\n🚫 Các link bị loại bỏ:")
                    for s_stt, s_url, s_reason in stats['skipped_list'][:15]:
                        summary_lines.append(f"- [STT {s_stt}] {s_reason}")
                    if len(stats['skipped_list']) > 15:
                        summary_lines.append(f"... và {len(stats['skipped_list']) - 15} link khác.")

                await send_tg("\n".join(summary_lines))
                print(f"✅ [Telegram] Đã gửi báo cáo hoàn tất cho {sender_name}!\n")

        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"⚠️ Lỗi tạm thời trong vòng lặp Telegram: {e}")
            await asyncio.sleep(3)

def main():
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
