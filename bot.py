import os, re, json, time, logging, sys, getpass, stat, tempfile
from pathlib import Path
from datetime import datetime, date, timezone, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit, urlunsplit, quote
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import requests

VN = timezone(timedelta(hours=7))
LOG = logging.getLogger('bot')
ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'
HOSTS = {'instagram.com':'Instagram','www.instagram.com':'Instagram','m.instagram.com':'Instagram', 'facebook.com':'Facebook','www.facebook.com':'Facebook','m.facebook.com':'Facebook','fb.watch':'Facebook','threads.net':'Threads','www.threads.net':'Threads','threads.com':'Threads','www.threads.com':'Threads'}
CONFIG = Path.home() / '.config' / 'telegram-social-bot' / 'config.json'
CONFIG_KEYS = ('TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID', 'IG_SESSIONID')

def load_config(path=None):
    path = Path(path or CONFIG)
    if not path.exists(): return
    if path.is_symlink() or not path.is_file():
        raise SystemExit('Tệp cấu hình không an toàn.')
    if os.name == 'posix' and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise SystemExit('Tệp cấu hình phải có quyền 600.')
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict): raise ValueError()
        for k in CONFIG_KEYS:
            if isinstance(data.get(k), str):
                os.environ[k] = data[k].strip()
    except (OSError, ValueError):
        raise SystemExit('Không đọc được cấu hình. Chạy --configure để thiết lập lại.') from None

def configure(path=None):
    path = Path(path or CONFIG)
    if not sys.stdin.isatty(): raise SystemExit('Cần chạy --configure trong Terminal tương tác.')
    load_config(path)
    data = {}
    print('Không gửi thông tin đăng nhập qua Telegram. Enter giữ cấu hình hiện có.')
    data['TELEGRAM_BOT_TOKEN'] = getpass.getpass('Telegram Bot Token mới (ẩn): ').strip() or os.getenv('TELEGRAM_BOT_TOKEN','').strip()
    data['TELEGRAM_CHAT_ID'] = input('Chat ID cá nhân (Enter giữ ID hiện có): ').strip() or os.getenv('TELEGRAM_CHAT_ID','').strip()
    data['IG_SESSIONID'] = getpass.getpass('IG_SESSIONID được phép sử dụng (ẩn, Enter giữ hoặc bỏ trống): ').strip() or os.getenv('IG_SESSIONID','').strip()
    if not re.fullmatch(r'\d+:[A-Za-z0-9_-]+',data['TELEGRAM_BOT_TOKEN']) or not data['TELEGRAM_CHAT_ID'].isdigit():
        raise SystemExit('Token hoặc Chat ID không đúng định dạng; chưa lưu.')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink(): raise SystemExit('Thư mục cấu hình không an toàn.')
    if os.name == 'posix': path.parent.chmod(0o700)
    fd, tmp = tempfile.mkstemp(prefix='.config-',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f: json.dump(data,f)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
    print('Đã lưu cấu hình riêng. Chưa xác minh quyền truy cập Instagram.')

def check_config():
    load_config()
    for k in CONFIG_KEYS:
        print(k + ': ' + ('DA CAU HINH' if os.getenv(k,'').strip() else 'CHUA CAU HINH'))

class DataError(Exception): pass
class TemporaryError(DataError): pass
class AccessError(DataError): pass

def today_vn(): return datetime.now(VN).date()

def parse_date(value):
    if value is None or isinstance(value,bool): return None
    try:
        if isinstance(value, (int,float)) or re.fullmatch(r'\d{10}|\d{13}',str(value)):
            n=float(value); n=n/1000 if n>=1e12 else n
            return datetime.fromtimestamp(n,VN).date()
        s=str(value).strip()
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}',s): return date.fromisoformat(s)
        if re.fullmatch(r'\d{2}/\d{2}/\d{4}',s): return datetime.strptime(s,'%d/%m/%Y').date()
        dt=datetime.fromisoformat(s.replace('Z','+00:00'))
        if dt.tzinfo is None: return None
        return dt.astimezone(VN).date()
    except (ValueError, TypeError, OverflowError, OSError): return None

def age_days(d, check=None): return ((check or today_vn())-d).days if d else None

def parse_followers(value):
    # (count, approximate). Unknown is None; zero is a legitimate count.
    if isinstance(value,bool) or value is None: return None,False
    if isinstance(value,int): return (value,False) if value>=0 else (None,False)
    s=str(value).strip().lower().replace('\u00a0',' ').replace('\u202f',' ')
    m=re.fullmatch(r'(\d[\d., ]*)\s*(k|m|b|n|nghìn|ngàn|triệu|tỷ|tr)?',s)
    if not m: return None,False
    n,suffix=m.groups(); n=n.strip()
    try:
        if suffix:
            if not re.fullmatch(r'\d+(?:[.,]\d+)?',n): return None,False
            scale={'k':1000,'n':1000,'nghìn':1000,'ngàn':1000,'m':1000000,'tr':1000000,'triệu':1000000,'b':1000000000,'tỷ':1000000000}[suffix]
            return int(Decimal(n.replace(',','.'))*scale),True
        if re.fullmatch(r'\d+',n): return int(n),False
        if re.fullmatch(r'\d{1,3}([., ])\d{3}(?:\1\d{3})*',n): return int(re.sub(r'[., ]','',n)),False
    except (ValueError,InvalidOperation): pass
    return None,False

def format_followers(n, approx=False):
    return 'Không xác định' if n is None else ('≈ ' if approx else '')+f'{n:,}'.replace(',','.')

def first_count(obj):
    for val in (obj.get('follower_count'),obj.get('followers_count'),(obj.get('edge_followed_by') or {}).get('count')):
        count,approx=parse_followers(val)
        if count is not None: return count,approx
    return None,False

def canonical(url):
    p=urlsplit(url); host=(p.hostname or '').lower()
    if p.scheme!='https' or host not in HOSTS or p.username or p.password or p.port not in (None,443): raise DataError('URL không được hỗ trợ')
    path=p.path.rstrip('/') or '/'; platform=HOSTS[host]
    if platform=='Instagram':
        m=re.search(r'/(?:p|reel|reels|tv)/([A-Za-z0-9_-]{1,20})(?:/|$)',path)
        if not m: raise DataError('Cần URL bài viết/Reel Instagram, không phải hồ sơ')
        return platform, 'https://www.instagram.com/p/'+m.group(1)+'/',m.group(1)
    if platform=='Threads':
        m=re.fullmatch(r'/(@[A-Za-z0-9._]+)/post/([A-Za-z0-9_-]+)',path)
        if not m: raise DataError('Cần URL bài viết Threads')
        return platform,'https://www.threads.com'+path,m.group(2)
    # Facebook query may contain the actual post ID. Keep it.
    return platform,urlunsplit(('https',host,path,p.query,'')),None

def get(url, **kwargs):
    try: r=requests.get(url,timeout=(8,15),**kwargs)
    except requests.RequestException: raise TemporaryError('Kết nối nguồn dữ liệu thất bại') from None
    if r.status_code in (401,403,429): raise AccessError(f'Nguồn giới hạn truy cập (HTTP {r.status_code})')
    if r.status_code>=500: raise TemporaryError('Nguồn dữ liệu tạm lỗi')
    if r.status_code!=200: raise DataError(f'Nguồn trả HTTP {r.status_code}')
    return r

def ig_json(path):
    # Existing unofficial adapter, only with a session the operator is authorized to use.
    sid=os.getenv('IG_SESSIONID','').strip()
    if not sid: raise DataError('Chưa cấu hình IG_SESSIONID')
    r=get('https://i.instagram.com/api/v1/'+path,headers={'Accept':'application/json'},cookies={'sessionid':sid},allow_redirects=False)
    try: obj=r.json()
    except ValueError: raise AccessError('Instagram không trả dữ liệu JSON') from None
    if not isinstance(obj,dict) or obj.get('status')=='fail' or obj.get('challenge') or obj.get('checkpoint_url'): raise AccessError('Instagram yêu cầu xác minh hoặc từ chối truy cập')
    return obj

def media_id(code):
    n=0
    for c in code: n=n*64+ALPHABET.index(c)
    return str(n)

def instagram(code):
    mid=media_id(code); items=ig_json('media/'+mid+'/info/').get('items') or []
    if not isinstance(items,list) or len(items)!=1 or not isinstance(items[0],dict): raise DataError('Không xác định được đúng bài viết')
    item=items[0]
    if item.get('code')!=code and str(item.get('pk') or item.get('id') or '').split('_')[0]!=mid: raise DataError('Mã bài viết trả về không khớp')
    user=item.get('user') or {}; username=user.get('username'); name=user.get('full_name'); pk=str(user.get('pk') or user.get('id') or '')
    d=parse_date(item.get('taken_at')); count,approx=first_count(user)
    if d is None: raise DataError('Instagram không trả ngày xuất bản xác minh được')
    if d and 0<=age_days(d)<=30 and (count is None or not name) and pk.isdigit():
        try:
            profile=ig_json('users/'+pk+'/info/').get('user') or {}
            if str(profile.get('pk') or profile.get('id') or '')==pk and (not username or (profile.get('username') or '').lower()==username.lower()):
                n,a=first_count(profile)
                if n is not None: count,approx=n,a
                name=profile.get('full_name') or name
        except DataError as e: LOG.info('Chưa lấy đủ thông tin hồ sơ: %s',str(e))
    return dict(date=d,username=username,name=name,followers=count,approx=approx)

class Structured(HTMLParser):
    def __init__(self): super().__init__(convert_charrefs=True); self.active=False; self.buf=[]; self.nodes=[]
    def handle_starttag(self, tag, attrs):
        if tag=='script' and dict(attrs).get('type','').lower()=='application/ld+json': self.active=True; self.buf=[]
    def handle_data(self,data):
        if self.active: self.buf.append(data)
    def handle_endtag(self,tag):
        if tag=='script' and self.active:
            self.active=False
            try: self.nodes.append(json.loads(''.join(self.buf)))
            except ValueError: pass

def walk(x):
    if isinstance(x,dict):
        yield x
        for v in x.values(): yield from walk(v)
    elif isinstance(x,list):
        for v in x: yield from walk(v)

def same_url(a,b):
    try: return canonical(a)[1]==canonical(b)[1]
    except (DataError,ValueError,TypeError): return False

def public_data(url, platform):
    r=get(url,allow_redirects=False,headers={'Accept':'text/html'})
    parser=Structured(); parser.feed(r.text)
    for obj in walk(parser.nodes):
        types=obj.get('@type',[]); types=[types] if isinstance(types,str) else types
        if not isinstance(types,list) or not any(t in ('SocialMediaPosting','BlogPosting','Article','VideoObject','ImageObject') for t in types): continue
        link=obj.get('url') or obj.get('mainEntityOfPage') or obj.get('@id')
        if isinstance(link,dict): link=link.get('@id') or link.get('url')
        if not isinstance(link,str) or not same_url(link,url): continue
        d=parse_date(obj.get('datePublished') or obj.get('uploadDate'))
        author=obj.get('author') or {}; author=author if isinstance(author,dict) else {}
        au=author.get('url'); username=author.get('alternateName'); name=author.get('name')
        if not username and isinstance(au,str):
            p=urlsplit(au); parts=p.path.strip('/').split('/')
            if HOSTS.get(p.hostname)==platform and len(parts)==1 and parts[0] and parts[0]!='profile.php': username=parts[0].lstrip('@')
        return dict(date=d,username=username,name=name,followers=None,approx=False)
    raise DataError('Không có dữ liệu xuất bản công khai khớp đúng URL')

def scrape(platform,url,code):
    if platform=='Instagram' and os.getenv('IG_SESSIONID','').strip(): return instagram(code)
    return public_data(url,platform)

def scrape_retry(platform,url,code):
    for i in range(3):
        try: return scrape(platform,url,code)
        except TemporaryError:
            if i==2: raise
            time.sleep(2**i)

class Telegram:
    def __init__(self,token): self.base='https://api.telegram.org/bot'+token+'/'
    def call(self,method,**payload):
        try:
            r=requests.post(self.base+method,json=payload,timeout=40)
            data=r.json()
        except (requests.RequestException,ValueError): raise TemporaryError('Telegram tạm lỗi') from None
        if not data.get('ok'):
            code=data.get('error_code',r.status_code)
            if code==429:
                time.sleep(min(60,int(data.get('parameters',{}).get('retry_after',3))))
                raise TemporaryError('Telegram giới hạn tần suất')
            raise DataError(f'Telegram HTTP {code}')
        return data.get('result')
    def send(self,chat,text):
        for i in range(3):
            try: return self.call('sendMessage',chat_id=chat,text=text[:3900],disable_web_page_preview=True)
            except TemporaryError:
                if i==2: raise
                time.sleep(2**i)

def links(text):
    return list(dict.fromkeys(u.rstrip('.,;:!?)]') for u in re.findall(r'https://[^\s<>"\']+',text)))

def handle(tg,chat,text):
    if text.strip() in ('/start','/help','/status'):
        tg.send(chat,'Bot đang hoạt động. Gửi một hoặc nhiều URL HTTPS. Lọc ngày 0–30 theo GMT+7. Không sử dụng Sheet. Instagram: '+('đã cấu hình phiên' if os.getenv('IG_SESSIONID') else 'chỉ dữ liệu công khai')+'. Facebook/Threads: thử dữ liệu công khai, có thể thiếu.'); return
    seen=set()
    for raw in links(text):
        try:
            platform,url,code=canonical(raw)
            if url in seen: continue
            seen.add(url)
            x=scrape_retry(platform,url,code); d=x.get('date'); age=age_days(d)
            if age is None: msg='⚠️ Không xác định ngày đăng; không đưa vào kết quả lọc.\n'+raw
            elif age<0 or age>30: msg=f'⏭ Bỏ qua: tuổi bài {age} ngày, ngoài 0–30.\n'+raw
            else:
                name=x.get('name') or 'Không xác định'; un=x.get('username') or 'Không xác định'
                msg=f"✅ {platform}\n1. Tài khoản: {name} ({un})\n2. Số follow: {format_followers(x.get('followers'),x.get('approx',False))}\n3. URL bài viết: {raw}\n4. Ngày đăng: {d:%d/%m/%Y} ({age} ngày trước)"
        except DataError as e: msg='⚠️ '+str(e)+'\n'+raw
        except Exception as e: LOG.warning('Lỗi xử lý link: %s',type(e).__name__); msg='⚠️ Lỗi xử lý link.\n'+raw
        try: tg.send(chat,msg)
        except DataError as e: LOG.warning('Không gửi được kết quả: %s',str(e))

def run():
    token=os.environ.get('TELEGRAM_BOT_TOKEN','').strip(); owner=os.environ.get('TELEGRAM_CHAT_ID','').strip()
    if not token or not owner.isdigit(): raise SystemExit('Cần TELEGRAM_BOT_TOKEN và TELEGRAM_CHAT_ID cá nhân trong Secrets')
    tg=Telegram(token); offset=None
    while True:
        try:
            updates=tg.call('getUpdates',offset=offset,timeout=25,limit=20,allowed_updates=['message'])
            for upd in updates or []:
                m=upd.get('message') or {}; c=m.get('chat') or {}
                if c.get('type')=='private' and str(c.get('id'))==owner:
                    try: handle(tg,owner,m.get('text') or m.get('caption') or '')
                    except DataError as e: LOG.warning('Lỗi gửi phản hồi: %s',str(e))
                offset=upd['update_id']+1
        except DataError as e: LOG.warning('%s',str(e)); time.sleep(5)

class Health(BaseHTTPRequestHandler):
    def do_GET(self): self.send_response(200); self.end_headers(); self.wfile.write(b'Bot process running')
    def log_message(self,*args): pass
if __name__=='__main__':
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    if sys.argv[1:] == ['--configure']:
        configure()
    elif sys.argv[1:] == ['--check-config']:
        check_config()
    elif not sys.argv[1:]:
        load_config()
        if os.getenv('PORT'): Thread(target=ThreadingHTTPServer(('0.0.0.0',int(os.environ['PORT'])),Health).serve_forever,daemon=True).start()
        run()
    else:
        raise SystemExit('Dùng: python bot.py [--configure | --check-config]')
