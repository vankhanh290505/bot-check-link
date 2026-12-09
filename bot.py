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
from concurrent.futures import ThreadPoolExecutor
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

PROFILE_CACHE = {}
HTTP_SESSION = requests.Session()
HTTP_SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9"
})


def get_vn_today():
    return datetime.now(VN_TZ).date()


def get_cutoff_date(today_dt=None):
    """
    Tính mốc ngày chặn trên lịch (lùi đúng 1 tháng, giữ nguyên ngày):
    - Hôm nay 10/12/2026 -> Mốc chặn: 10/11/2026
    - Ngày mai 11/12/2026 -> Mốc chặn: 11/11/2026
    - Ngày 10/01/2027 -> Mốc chặn: 10/12/2026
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
    """Giữ lại bài đăng từ mốc ngày chặn (dd/(mm-1)/yyyy) trở lên, dưới mốc đó loại bỏ"""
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
            if 1_262_304_000 < num < 3_000_000_000:
                return datetime.fromtimestamp(num, VN_TZ).strftime("%d/%m/%Y")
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
        for char in shortcode[:11]:
            if char not in alphabet:
                return 'N/A'
            media_id = (media_id * 64) + alphabet.index(char)
        unix_ts = (media_id >> 23) + 1314220021
        if 1_286_323_200 < unix_ts < 2_524_608_000:
            return datetime.fromtimestamp(unix_ts, VN_TZ).strftime("%d/%m/%Y")
    except Exception:
        pass
    return 'N/A'


def extract_date_from_html(html_content, shortcode=None):
    if not html_content:
        return 'N/A'
    if shortcode:
        sc_match = re.search(rf'"code"\s*:\s*"{re.escape(shortcode)}"[\s\S]{{0,1500}}?"taken_at"\s*:\s*(\d{{10}})', html_content)
        if sc_match:
            return format_timestamp(sc_match.group(1))
    for pat in [
        r'<time[^>]*datetime=["\']([^"\']+)["\']',
        r'"(?:datePublished|uploadDate|dateCreated)"\s*:\s*"([^"]+)"',
        r'"taken_at_timestamp"\s*:\s*(\d{10})',
        r'"publish_time"\s*:\s*(\d{10})',
        r'"creation_time"\s*:\s*(\d{10})'
    ]:
        m = re.search(pat, html_content, re.IGNORECASE)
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


def fast_http_instagram(stt, original_url, filter_enabled):
    """Xử lý siêu tốc bằng HTTP thuần (0.2s/link)"""
    media_match = re.search(r'instagram\.com/(?:reel|reels|p)/([a-zA-Z0-9_\-]+)', original_url, re.IGNORECASE)
    profile_match = re.search(r'instagram\.com/([a-zA-Z0-9_\.\-]+)', original_url, re.IGNORECASE)

    post_date = 'N/A'
    target_username = None
    full_name = 'N/A'
    followers = 'N/A'

    if media_match:
        shortcode = media_match.group(1)
        post_date = instagram_shortcode_to_date(shortcode)

        # Kiểm tra ngày ngay lập tức (0.0001s) -> loại sớm bài dưới mốc ngày chặn
        if filter_enabled and post_date != 'N/A':
            is_ok, _ = check_date_filter(post_date, filter_enabled)
            if not is_ok:
                return {'done': True, 'data': {'stt': stt, 'url_goc': original_url, 'account_display': 'Loại sớm', 'followers': 'N/A', 'ngay_dang': post_date}}

        for kind in ["p", "reel"]:
            try:
                res = HTTP_SESSION.get(f"https://www.instagram.com/{kind}/{shortcode}/embed/", timeout=4)
                if res.status_code == 200:
                    html = res.text
                    followers = extract_followers_from_text_or_html(html)
                    fn_m = re.search(r'"full_name"\s*:\s*"([^"]+)"', html)
                    if fn_m:
                        full_name = clean_display_name(fn_m.group(1))
                    u_m = re.search(r'"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', html) or \
                          re.search(r'class=["\']UsernameText["\'][^>]*>([^<]+)<', html, re.IGNORECASE)
                    if u_m:
                        cand = u_m.group(1).replace('@', '').strip()
                        if is_valid_username(cand):
                            target_username = cand
                            break
            except Exception:
                pass
    elif profile_match and is_valid_username(profile_match.group(1)):
        target_username = profile_match.group(1)

    if not target_username:
        return {'done': False, 'stt': stt, 'url': original_url, 'post_date': post_date, 'full_name': full_name, 'followers': followers}

    c_key = target_username.lower()
    if c_key in PROFILE_CACHE:
        c = PROFILE_CACHE[c_key]
        return {'done': True, 'data': {'stt': stt, 'url_goc': original_url, 'account_display': c['acc'], 'followers': c['fl'], 'ngay_dang': post_date}}

    try:
        api_res = HTTP_SESSION.get(
            f"https://i.instagram.com/api/v1/users/web_profile_info/?username={target_username}",
            headers={"User-Agent": "Instagram 275.0.0.27.98 Android", "X-IG-App-ID": "936619743392459"},
            timeout=4
        )
        if api_res.status_code == 200 and api_res.text.startswith('{'):
            user = api_res.json().get("data", {}).get("user")
            if user:
                fl_num = user.get("edge_followed_by", {}).get("count") or user.get("follower_count")
                fn_api = clean_display_name(user.get("full_name"))
                if fl_num is not None:
                    followers = format_count(fl_num)
                if fn_api != 'N/A':
                    full_name = fn_api
    except Exception:
        pass

    if followers != 'N/A' or full_name != 'N/A':
        acc_disp = format_account_display(full_name, target_username)
        PROFILE_CACHE[c_key] = {'acc': acc_disp, 'fl': followers}
        return {'done': True, 'data': {'stt': stt, 'url_goc': original_url, 'account_display': acc_disp, 'followers': followers, 'ngay_dang': post_date}}

    return {'done': False, 'stt': stt, 'url': original_url, 'username': target_username, 'post_date': post_date, 'full_name': full_name, 'followers': followers}


async def browser_fallback_worker(context, sem, item):
    async with sem:
        page = await context.new_page()
        stt = item['stt']
        url = item['url']
        post_date = item.get('post_date', 'N/A')
        full_name = item.get('full_name', 'N/A')
        followers = item.get('followers', 'N/A')
        username = item.get('username')

        try:
            target = f"https://www.instagram.com/{username}/" if username else url
            await page.goto(target, wait_until="domcontentloaded", timeout=8000)
            await asyncio.sleep(0.3)
            html = await page.content()

            if post_date == 'N/A':
                post_date = extract_date_from_html(html)
            if followers == 'N/A':
                followers = extract_followers_from_text_or_html(html)
            if full_name == 'N/A':
                t_m = re.search(r'<title>([^<]+)</title>', html, re.IGNORECASE)
                if t_m:
                    full_name = clean_display_name(t_m.group(1))
            if not username:
                u_m = re.search(r'instagram\.com/([a-zA-Z0-9_\.\-]+)/', page.url)
                if u_m and is_valid_username(u_m.group(1)):
                    username = u_m.group(1)

            acc_disp = format_account_display(full_name, username)
            if username and acc_disp != 'N/A':
                PROFILE_CACHE[username.lower()] = {'acc': acc_disp, 'fl': followers}
            return {'stt': stt, 'url_goc': url, 'account_display': acc_disp, 'followers': followers, 'ngay_dang': post_date}
        except Exception:
            return {'stt': stt, 'url_goc': url, 'account_display': format_account_display(full_name, username), 'followers': followers, 'ngay_dang': post_date}
        finally:
            await page.close()


async def process_batch_items(items_with_stt, filter_enabled=True):
    PROFILE_CACHE.clear()
    loop = asyncio.get_running_loop()

    with ThreadPoolExecutor(max_workers=20) as pool:
        tasks = [loop.run_in_executor(pool, fast_http_instagram, stt, url, filter_enabled) for stt, url in items_with_stt]
        http_results = await asyncio.gather(*tasks)

    final_raw = []
    need_browser = []
    for r in http_results:
        if r['done']:
            final_raw.append(r['data'])
        else:
            need_browser.append(r)

    if need_browser:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"])
            context = await browser.new_context(user_agent=HTTP_SESSION.headers["User-Agent"])
            await context.route("**/*", lambda route: route.abort() if route.request.resource_type in ["image", "media", "font", "stylesheet"] else route.continue_())
            sem = asyncio.Semaphore(10)
            b_results = await asyncio.gather(*[browser_fallback_worker(context, sem, it) for it in need_browser])
            final_raw.extend(b_results)
            await browser.close()

    final_raw.sort(key=natural_sort_key)

    valid_results = []
    skipped_results = []
    for res in final_raw:
        is_ok, reason = check_date_filter(res['ngay_dang'], filter_enabled)
        if is_ok:
            valid_results.append(res)
        else:
            skipped_results.append({'stt': res['stt'], 'url': res['url_goc'], 'reason': reason})

    return valid_results, skipped_results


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
    print(f"⚡ BOT @{me['result']['username']} ĐÃ SẴN SÀNG! Hôm nay: {get_vn_today().strftime('%d/%m/%Y')} | Mốc giữ bài: từ {get_cutoff_date().strftime('%d/%m/%Y')} trở lên")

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
                        f"⚡ Bot Siêu Tốc (Hôm nay: {today_str})\n"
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
                    send_telegram_message(token, chat_id, f"⚡ Bot đang chạy!\n📅 Hôm nay: {today_str}\n⚙️ Bộ lọc: {st}")
                    continue

                items = extract_stt_and_urls(text)
                if not items:
                    continue

                send_telegram_message(token, chat_id, f"⚡ Đang quét {len(items)} link (Mốc giữ bài: từ {cutoff_str} trở lên)...")
                t0 = time.time()
                valid_results, skipped_results = await process_batch_items(items, filter_enabled)
                elapsed = round(time.time() - t0, 1)

                send_telegram_message(token, chat_id,
                    f"🎉 XONG TRONG {elapsed}s!\n"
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
