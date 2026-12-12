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
