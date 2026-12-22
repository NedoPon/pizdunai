# -*- coding: utf-8 -*-
"""
ПИЗДУНАЙ v7 — ТГ-бот: пиздабол + ИИ-ассистент с памятью.
Мозг: niceai.rest glm-5.4 (текст + vision, ретраи).
Слух: faster-whisper tiny (голосовые, кружки, музыка).
Зрение: фото + кружки (кадр) + стикеры (thumbnail, детальные промпты).
Персона: ироничная, мат редко. Овнер @nezadanoxz.
Persistence: SQLite-база дампится в GitHub Gist (PERSIST_GIST_ID) при изменениях
  и восстанавливается при старте — выживает рестарты runner'а каждые 6ч.
"""
import asyncio, base64, io, json, os, random, re, sqlite3, subprocess, sys, time
import urllib.request

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode, ChatType
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, BufferedInputFile, WebAppInfo
from aiogram.filters import Command, CommandStart, CommandObject
from PIL import Image

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, 'memory.db')
CFG_PATH = os.path.join(BASE, 'config.json')

CFG = json.load(open(CFG_PATH, encoding='utf-8')) if os.path.exists(CFG_PATH) else {}
BOT_TOKEN = os.environ.get('BOT_TOKEN') or CFG.get('bot_token') or ''
API_BASE = os.environ.get('API_BASE') or CFG.get('api_base', 'https://api.niceai.rest/v1')
API_KEY = os.environ.get('API_KEY') or CFG.get('api_key') or ''
TEXT_MODEL = os.environ.get('TEXT_MODEL') or CFG.get('text_model', 'glm-5.4')
VISION_MODEL = os.environ.get('VISION_MODEL') or CFG.get('vision_model', 'glm-5.4')
GITHUB_TOKEN = os.environ.get('GITHUB_TOKEN') or CFG.get('github_token') or ''
BOT_USERNAME = (CFG.get('bot_username') or 'pizdunai_bot').lower()
BOT_ID = CFG.get('bot_id') or 9125591967

if not BOT_TOKEN:
    print('=== НЕТ ТОКЕНА ===', flush=True)
    sys.exit(1)

CENSORED = os.environ.get('CENSORED', 'false').lower() in ('1', 'true', 'yes')

FFMPEG = None
try:
    import imageio_ffmpeg
    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    pass

# ---------------- persistence: GitHub Release asset ----------------
GH_API = 'https://api.github.com/repos/NedoPon/pizdunai'
MEM_TAG = 'memory'
MEM_FILE = 'memory.db'

def gh_req(method, path, body=None, ctype='application/json'):
    data = json.dumps(body).encode() if isinstance(body, dict) else (body if body else None)
    r = urllib.request.Request(path if path.startswith('http') else GH_API + path,
                               data=data, method=method,
                               headers={'Authorization': 'token ' + GITHUB_TOKEN,
                                        'User-Agent': 'nedano',
                                        'Accept': 'application/vnd.github+json',
                                        'Content-Type': ctype})
    try:
        resp = urllib.request.urlopen(r, timeout=60)
        raw = resp.read()
        try:
            return resp.status, json.loads(raw.decode() or '{}')
        except Exception:
            return resp.status, raw
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or '{}')
        except Exception:
            return e.code, {}

def get_memory_release():
    st, d = gh_req('GET', f'/releases/tags/{MEM_TAG}')
    return d if st == 200 else None

def save_memory():
    """Заливаем memory.db в релиз asset (перезаписываем)."""
    if not GITHUB_TOKEN:
        return
    try:
        rel = get_memory_release()
        if not rel:
            return
        asset_id = None
        for a in rel.get('assets', []):
            if a['name'] == MEM_FILE:
                asset_id = a['id']
        with open(DB_PATH, 'rb') as f:
            data = f.read()
        if asset_id:
            gh_req('DELETE', f'/releases/assets/{asset_id}')
        # ВАЖНО: GitHub сохраняет ТЕЛО запроса как есть (без multipart-парсинга) —
        # шлём чистые байты базы, тогда скачается ровно sqlite-файл
        url = (f'https://uploads.github.com/repos/NedoPon/pizdunai/releases/'
               f"{rel['id']}/assets?name={MEM_FILE}")
        st, d = gh_req('POST', url, body=data, ctype='application/octet-stream')
        if st == 201:
            print('[persist] saved', len(data), 'bytes', flush=True)
        else:
            print('[persist] save err', st, str(d)[:150], flush=True)
    except Exception as e:
        print('[persist] save exc', e, flush=True)

def load_memory():
    """Скачиваем memory.db из релиза при старте."""
    if not GITHUB_TOKEN:
        print('[persist] OFF (no GITHUB_TOKEN)', flush=True)
        return
    try:
        rel = get_memory_release()
        if not rel:
            print('[persist] release not found — чистый старт', flush=True)
            return
        url = None
        for a in rel.get('assets', []):
            if a['name'] == MEM_FILE:
                url = a['url']  # api.github.com/.../assets/ID — нужен octet-stream Accept
        if not url:
            print('[persist] нет asset — чистый старт', flush=True)
            return
        r = urllib.request.Request(url, headers={
            'Authorization': 'token ' + GITHUB_TOKEN,
            'User-Agent': 'nedano',
            'Accept': 'application/octet-stream'})
        resp = urllib.request.urlopen(r, timeout=120)
        raw = resp.read()
        if raw:
            if os.path.exists(DB_PATH) and os.path.getsize(DB_PATH) >= len(raw):
                print('[persist] локальная база не меньше облачной — оставляем', flush=True)
                return
            with open(DB_PATH, 'wb') as out:
                out.write(raw)
            print('[persist] loaded', len(raw), 'bytes', flush=True)
        else:
            print('[persist] пустой ответ', flush=True)
    except Exception as e:
        print('[persist] load exc', e, flush=True)

# ---------------- публичный счётчик заказов (anti-накрутка) ----------------
# JSON в release-asset: {uid: {orders: N, spent: RUB}}. Пишет ТОЛЬКО бот токеном,
# апп читает без токена по прямой ссылке — накрутить из клиента невозможно.
STATS_TAG = 'shopstats'
STATS_FILE = 'shop_stats.json'
STATS_URL_PUB = 'https://github.com/NedoPon/pizdunai/releases/download/' + STATS_TAG + '/' + STATS_FILE
_stats_cache = None  # {uid_str: {'orders': int, 'spent': int}}
_stats_dirty = False

def load_stats():
    global _stats_cache
    if _stats_cache is not None:
        return _stats_cache
    try:
        r = urllib.request.Request(STATS_URL_PUB, headers={'User-Agent': 'nedano'})
        raw = urllib.request.urlopen(r, timeout=30).read()
        _stats_cache = json.loads(raw.decode() or '{}')
    except Exception:
        _stats_cache = {}
    return _stats_cache

def save_stats():
    """Публикуем shop_stats.json в репо (ветка main) — апп читает по raw.githubusercontent
    (CORS открыт *). Пишет только бот токеном: из клиента накрутить нельзя.
    Release-asset оставляем запасным путём."""
    global _stats_dirty, _stats_cache
    if not GITHUB_TOKEN or not _stats_dirty or _stats_cache is None:
        return
    data = json.dumps(_stats_cache, ensure_ascii=False).encode()
    # 1) основной путь: файл в репо через Contents API (обновляем, если уже есть)
    try:
        st, cur = gh_req('GET', '/contents/shop_stats.json?ref=main')
        sha = cur.get('sha') if st == 200 and isinstance(cur, dict) else None
        body = {'message': 'shop stats', 'content': base64.b64encode(data).decode(), 'branch': 'main'}
        if sha:
            body['sha'] = sha
        st, d = gh_req('PUT', '/contents/shop_stats.json', body=body)
        if st in (200, 201):
            _stats_dirty = False
            print('[stats] published to repo', len(data), 'bytes', flush=True)
            return
        print('[stats] repo publish err', st, str(d)[:120], flush=True)
    except Exception as e:
        print('[stats] repo publish exc', e, flush=True)
    # 2) запасной путь: release-asset
    try:
        st, rel = gh_req('GET', f'/releases/tags/{STATS_TAG}')
        if st != 200:
            st, rel = gh_req('POST', '/repos/NedoPon/pizdunai/releases',
                             body={'tag_name': STATS_TAG, 'name': 'shop stats', 'body': 'публичная статистика заказов'})
            if st not in (200, 201):
                print('[stats] release create err', st, flush=True)
                return
        asset_id = None
        for a in rel.get('assets', []):
            if a['name'] == STATS_FILE:
                asset_id = a['id']
        if asset_id:
            gh_req('DELETE', f'/releases/assets/{asset_id}')
        url = (f'https://uploads.github.com/repos/NedoPon/pizdunai/releases/'
               f"{rel['id']}/assets?name={STATS_FILE}")
        st, d = gh_req('POST', url, body=data, ctype='application/json')
        if st == 201:
            _stats_dirty = False
            print('[stats] saved to release', len(data), 'bytes', flush=True)
        else:
            print('[stats] save err', st, str(d)[:120], flush=True)
    except Exception as e:
        print('[stats] save exc', e, flush=True)

def bump_stats(uid, summ):
    """+1 заказ и +сумма юзеру (вызывается при РЕАЛЬНОМ заказе через бота)."""
    global _stats_dirty
    try:
        st = load_stats()
        key = str(uid)
        cur = st.get(key) or {'orders': 0, 'spent': 0, 'balance': 0}
        cur['orders'] = int(cur.get('orders', 0)) + 1
        cur['spent'] = int(cur.get('spent', 0)) + int(summ or 0)
        st[key] = cur
        _stats_cache = st
        _stats_dirty = True
    except Exception as e:
        print('[stats] bump exc', e, flush=True)

def add_balance(uid, summ):
    """Начисление на баланс юзера (Stars-инвойс / пополнение у овнера / NFT)."""
    global _stats_dirty
    try:
        st = load_stats()
        key = str(uid)
        cur = st.get(key) or {'orders': 0, 'spent': 0, 'balance': 0}
        cur['balance'] = int(cur.get('balance', 0)) + int(summ)
        st[key] = cur
        _stats_cache = st
        _stats_dirty = True
        save_stats()
        return cur['balance']
    except Exception as e:
        print('[stats] addbal exc', e, flush=True)
        return None

def take_balance(uid, summ):
    """Списание с баланса при покупке. True = хватило и списано."""
    global _stats_dirty
    try:
        st = load_stats()
        key = str(uid)
        cur = st.get(key) or {'orders': 0, 'spent': 0, 'balance': 0}
        if int(cur.get('balance', 0)) < int(summ):
            return False
        cur['balance'] = int(cur['balance']) - int(summ)
        st[key] = cur
        _stats_cache = st
        _stats_dirty = True
        save_stats()
        return True
    except Exception as e:
        print('[stats] takebal exc', e, flush=True)
        return False

def get_balance(uid):
    try:
        st = load_stats()
        cur = st.get(str(uid)) or {}
        return int(cur.get('balance', 0))
    except Exception:
        return 0

# ---------------- логгер покупок (shop_log.txt на раннере + консоль) ----------------
SHOP_LOG = os.path.join(BASE, 'shop_log.txt')
def shop_log(event, uid, uname, detail):
    line = f'{time.strftime("%d.%m %H:%M:%S")} | {event} | uid={uid} {uname} | {detail}'
    print('[SHOP] ' + line, flush=True)
    try:
        with open(SHOP_LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass

def push_user_orders(uid):
    """Дублируем последние заказы юзера в публичный JSON (для вкладки «Мои заказы» в аппе).
    Пишем только безобидные поля: товар, кол-во, сумма, статус, время. Доступы FTP/MySQL НЕ попадают."""
    global _stats_dirty
    try:
        st = load_stats()
        key = str(uid)
        cur = st.get(key) or {'orders': 0, 'spent': 0}
        rows = db.execute(
            'SELECT item_name, qty, sum, method, status, ts FROM shop_orders '
            'WHERE user_id=? ORDER BY id DESC LIMIT 10', (uid,)).fetchall()
        cur['last'] = [
            {'n': r[0][:60], 'q': r[1], 's': r[2], 'm': r[3], 'st': r[4], 't': int(r[5])}
            for r in rows
        ]
        st[key] = cur
        _stats_cache = st
        _stats_dirty = True
        save_stats()  # сразу, чтобы клиент увидел при переоткрытии
    except Exception as e:
        print('[stats] push orders exc', e, flush=True)

# ---------------- whisper (ленивая загрузка) ----------------
_whisper_model = None

def get_whisper():
    global _whisper_model
    if _whisper_model is None:
        from faster_whisper import WhisperModel
        print('[whisper] loading base...', flush=True)
        _whisper_model = WhisperModel('base', device='cpu', compute_type='int8')
        print('[whisper] loaded', flush=True)
    return _whisper_model

def transcribe(audio_bytes, src_ext='.ogg'):
    try:
        src = os.path.join(BASE, 'tmp_audio' + src_ext)
        with open(src, 'wb') as f:
            f.write(audio_bytes)
        wav = os.path.join(BASE, 'tmp_audio16.wav')
        if FFMPEG:
            subprocess.run([FFMPEG, '-y', '-i', src, '-ar', '16000', '-ac', '1', wav],
                           capture_output=True, timeout=60)
        else:
            wav = src
        model = get_whisper()
        segments, info = model.transcribe(wav, language='ru')
        txt = ' '.join(s.text.strip() for s in segments).strip()
        print('[whisper]', repr(txt[:120]), flush=True)
        return txt
    except Exception as e:
        print('[whisper err]', e, flush=True)
        return ''

# ---------------- LLM (с ретраями) ----------------
def chat(messages, temperature=0.9, max_tokens=1500, retries=2):
    body = json.dumps({'model': TEXT_MODEL, 'messages': messages,
                       'temperature': temperature, 'max_tokens': max_tokens}).encode('utf-8')
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(API_BASE + '/chat/completions', data=body,
                                         headers={'Content-Type': 'application/json',
                                                  'Authorization': 'Bearer ' + API_KEY,
                                                  'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=120) as r:
                d = json.loads(r.read().decode('utf-8'))
            return (d['choices'][0]['message'].get('content') or '').strip()
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 402:
                print('[chat] 402 balance -> fallback glm-5-3-flash', flush=True)
                fb = json.loads(body.decode())
                fb['model'] = 'glm-5-3-flash'
                try:
                    req2 = urllib.request.Request(API_BASE + '/chat/completions',
                                                  data=json.dumps(fb).encode(),
                                                  headers={'Content-Type': 'application/json',
                                                           'Authorization': 'Bearer ' + API_KEY,
                                                           'User-Agent': 'Mozilla/5.0'})
                    with urllib.request.urlopen(req2, timeout=120) as r2:
                        d2 = json.loads(r2.read().decode('utf-8'))
                    return (d2['choices'][0]['message'].get('content') or '').strip()
                except Exception as e2:
                    print('[chat fallback err]', repr(e2)[:120], flush=True)
                    time.sleep(5)
                    continue
            print('[chat retry %d]' % attempt, e, flush=True)
            time.sleep(2)
        except Exception as e:
            last_err = e
            print('[chat retry %d]' % attempt, e, flush=True)
            time.sleep(2)
    print('[chat FAIL]', last_err, flush=True)
    return ''

def vision(jpeg_bytes, prompt, retries=4):
    """Vision с ретраями и запасной моделью (glm-5-3-flash)."""
    b64 = base64.b64encode(jpeg_bytes).decode()
    messages = [{'role': 'user', 'content': [
        {'type': 'text', 'text': prompt},
        {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + b64}},
    ]}]
    models = [VISION_MODEL, 'glm-5-3-flash', VISION_MODEL, 'glm-5-3-flash']
    for i, model in enumerate(models[:retries]):
        try:
            body = json.dumps({'model': model, 'messages': messages,
                               'temperature': 0.6, 'max_tokens': 600}).encode('utf-8')
            req = urllib.request.Request(API_BASE + '/chat/completions', data=body,
                                         headers={'Content-Type': 'application/json',
                                                  'Authorization': 'Bearer ' + API_KEY,
                                                  'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=120) as r:
                d = json.loads(r.read().decode('utf-8'))
            out = (d['choices'][0]['message'].get('content') or '').strip()
            if out:
                if i > 0:
                    print('[vision] ok on retry', i, model, flush=True)
                return out
            print('[vision] empty from', model, flush=True)
        except Exception as e:
            print('[vision retry %d]' % i, model, e, flush=True)
            time.sleep(2)
    print('[vision] ALL FAILED', flush=True)
    return None

# ---------------- память ----------------
db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.execute('''CREATE TABLE IF NOT EXISTS facts(
    user_id INTEGER, fact TEXT, added_at REAL,
    PRIMARY KEY(user_id, fact))''')
db.execute('''CREATE TABLE IF NOT EXISTS history(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT, role TEXT, content TEXT, ts REAL)''')
db.execute('''CREATE TABLE IF NOT EXISTS members(
    chat_id INTEGER, user_id INTEGER, name TEXT, username TEXT, last_seen REAL,
    PRIMARY KEY(chat_id, user_id))''')
db.execute('''CREATE TABLE IF NOT EXISTS chat_log(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER, name TEXT, content TEXT, ts REAL)''')
db.execute('''CREATE TABLE IF NOT EXISTS shop_orders(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER, uname TEXT, item_id TEXT, item_name TEXT,
    qty INTEGER, sum INTEGER, method TEXT,
    server TEXT, ftp TEXT, nick TEXT, cfg TEXT,
    ts REAL, status TEXT DEFAULT 'new')''')
db.execute('''CREATE TABLE IF NOT EXISTS shop_orders_old_v4(
    id INTEGER)''')
try:
    cols = [r[1] for r in db.execute('PRAGMA table_info(shop_orders)').fetchall()]
    if 'server' not in cols:
        # миграция старой таблицы (возможно вообще без method): переименовываем и переносим что есть
        old_cols = [r[1] for r in db.execute('PRAGMA table_info(shop_orders)').fetchall()]
        has_method = 'method' in old_cols
        db.execute('DROP TABLE IF EXISTS shop_orders_old_v4')
        db.execute('ALTER TABLE shop_orders RENAME TO shop_orders_old_v4')
        db.execute('''CREATE TABLE shop_orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, uname TEXT, item_id TEXT, item_name TEXT,
            qty INTEGER, sum INTEGER, method TEXT,
            server TEXT, ftp TEXT, nick TEXT,
            ts REAL, status TEXT DEFAULT 'new')''')
        if has_method:
            db.execute('''INSERT INTO shop_orders(id, user_id, uname, item_id, item_name, qty, sum, method, ts, status)
                          SELECT id, user_id, uname, item_id, item_name, qty, sum, method, ts, status
                          FROM shop_orders_old_v4''')
        else:
            db.execute('''INSERT INTO shop_orders(id, user_id, uname, item_id, item_name, qty, sum, method, ts, status)
                          SELECT id, user_id, uname, item_id, item_name, qty, sum, 'sbp', ts, status
                          FROM shop_orders_old_v4''')
        db.execute('DROP TABLE shop_orders_old_v4')
        db.commit()
        print('[db] shop_orders migrated + server/ftp/nick', flush=True)
    else:
        db.execute('DROP TABLE IF EXISTS shop_orders_old_v4')
        db.commit()
except Exception as e:
    print('[db] migrate exc', e, flush=True)
db.commit()

def ensure_shop_schema():
    """Пересоздать таблицы шопа, если скачанный memory.db их не содержит (старый дамп).
    Вызывается ПОСЛЕ load_memory() — схема модуля могла быть перезаписана."""
    try:
        db.execute('''CREATE TABLE IF NOT EXISTS shop_orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, uname TEXT, item_id TEXT, item_name TEXT,
            qty INTEGER, sum INTEGER, method TEXT,
            server TEXT, ftp TEXT, nick TEXT, cfg TEXT,
            ts REAL, status TEXT DEFAULT 'new')''')
        cols = [r[1] for r in db.execute('PRAGMA table_info(shop_orders)').fetchall()]
        if 'server' not in cols:
            db.execute("ALTER TABLE shop_orders ADD COLUMN server TEXT DEFAULT ''")
            db.execute("ALTER TABLE shop_orders ADD COLUMN ftp TEXT DEFAULT ''")
            db.execute("ALTER TABLE shop_orders ADD COLUMN nick TEXT DEFAULT ''")
            print('[db] ensure: added server/ftp/nick columns', flush=True)
        if 'cfg' not in cols:
            db.execute("ALTER TABLE shop_orders ADD COLUMN cfg TEXT DEFAULT ''")
            print('[db] ensure: added cfg column', flush=True)
        db.commit()
        print('[db] ensure_shop_schema OK, shop_orders rows:',
              db.execute('SELECT COUNT(*) FROM shop_orders').fetchone()[0], flush=True)
    except Exception as e:
        print('[db] ensure exc', e, flush=True)

SHOP_URL = os.environ.get('SHOP_URL') or 'https://nedano-mod-emse.zai-ai.site'
OWNER_CHAT_ID = int(os.environ.get('OWNER_CHAT_ID') or 7982780883)  # личка овнера @nezadanoxz (автофикс ниже)
bot_inst = None  # заполняется в main()
STARS_PER_RUB = 0.72  # курс овнера: сколько звёзд за 1 рубль
OWNER_CFG = os.path.join(BASE, 'owner_chat.json')  # автоопределённый chat_id овнера

def _load_owner_chat():
    try:
        if os.path.exists(OWNER_CFG):
            return int(json.load(open(OWNER_CFG, encoding='utf-8')).get('owner_chat_id'))
    except Exception:
        pass
    return None

def _save_owner_chat(cid):
    try:
        json.dump({'owner_chat_id': int(cid)}, open(OWNER_CFG, 'w'))
    except Exception as e:
        print('[owner-cfg] save exc', e, flush=True)

def owner_chat_id():
    """Реальный chat_id овнера: автоопределённый (owner_chat.json) > env > дефолт.
    Автофикс: овнер пишет боту /ownerchat → chat_id сохраняется — заказы точно дойдут."""
    return _load_owner_chat() or OWNER_CHAT_ID

async def deliver_owner(text, kb=None):
    """Доставка уведомления овнеру с автопроверкой chat_id: если дефолт неверный —
    бьём в запасные каналы и просим овнера /ownerchat."""
    cid = owner_chat_id()
    try:
        await bot_inst.send_message(cid, text, reply_markup=kb)
        return True
    except Exception as e:
        print('[owner-notify] fail cid', cid, repr(e)[:100], flush=True)
    # chat_id не отвечает (овнер не стартовал бота или cid неверный) — сигнал на запасные
    try:
        await bot_inst.send_message(
            OWNER_CHAT_ID if OWNER_CHAT_ID != cid else cid,
            '⚠️ НЕ ДОСТАВЛЕНО: ' + text[:800], reply_markup=kb)
    except Exception:
        pass
    print('[owner-notify] !!! ЗАКАЗ НЕ ДОШЁЛ: овнер должен написать боту /ownerchat !!!', flush=True)
    return False

MAX_FACTS = 30
MAX_HISTORY = 14
MAX_CHAT_LOG = 2000

def get_facts(user_id):
    rows = db.execute('SELECT fact FROM facts WHERE user_id=? ORDER BY added_at DESC LIMIT ?',
                      (user_id, MAX_FACTS)).fetchall()
    return [r[0] for r in rows]

def add_facts(user_id, facts):
    now = time.time()
    for f in facts:
        f = str(f).strip()[:200]
        if not f:
            continue
        db.execute('INSERT OR REPLACE INTO facts VALUES (?,?,?)', (user_id, f, now))
    db.execute('''DELETE FROM facts WHERE user_id=? AND fact NOT IN (
        SELECT fact FROM facts WHERE user_id=? ORDER BY added_at DESC LIMIT ?)''',
        (user_id, user_id, MAX_FACTS))
    db.commit()
    save_memory()

def add_history(key, role, content):
    db.execute('INSERT INTO history(key, role, content, ts) VALUES (?,?,?,?)',
               (key, role, content[:1000], time.time()))
    db.execute('''DELETE FROM history WHERE key=? AND id NOT IN (
        SELECT id FROM history WHERE key=? ORDER BY id DESC LIMIT ?)''',
        (key, key, MAX_HISTORY))
    db.commit()

def get_history(key):
    rows = db.execute('SELECT role, content FROM history WHERE key=? ORDER BY id DESC LIMIT ?',
                      (key, MAX_HISTORY)).fetchall()
    return [{'role': r, 'content': c} for r, c in reversed(rows)]

def upsert_member(chat_id, user):
    db.execute('INSERT OR REPLACE INTO members VALUES (?,?,?,?,?)',
               (chat_id, user.id, (user.first_name or '')[:60], (user.username or '')[:60], time.time()))
    db.commit()

def get_members(chat_id):
    rows = db.execute('''SELECT name, username, last_seen FROM members
                         WHERE chat_id=? ORDER BY last_seen DESC LIMIT 50''', (chat_id,)).fetchall()
    return rows

def add_chat_log(chat_id, name, content):
    db.execute('INSERT INTO chat_log(chat_id, name, content, ts) VALUES (?,?,?,?)',
               (chat_id, name[:60], content[:500], time.time()))
    db.execute('''DELETE FROM chat_log WHERE chat_id=? AND id NOT IN (
        SELECT id FROM chat_log WHERE chat_id=? ORDER BY id DESC LIMIT ?)''',
        (chat_id, chat_id, MAX_CHAT_LOG))
    db.commit()

def get_recent_chat_log(chat_id, n=8):
    rows = db.execute('''SELECT name, content FROM chat_log
                         WHERE chat_id=? ORDER BY id DESC LIMIT ?''', (chat_id, n)).fetchall()
    return list(reversed(rows))

# ---------------- извлечение фактов ----------------
FACT_PROMPT = '''Из сообщения пользователя выпиши устойчивые факты о нём (имя, возраст, город, работа, учёба, увлечения, что любит/ненавидит, питомцы, важные события). Только явно сказанное, без домыслов. Каждый факт — короткая фраза ("живёт в Казани"). Если фактов нет — пустой массив.
Ответ — СТРОГО JSON без пояснений: {"facts": ["..."]}

СООБЩЕНИЕ: {msg}'''

def extract_facts(user_id, msg):
    try:
        raw = chat([
            {'role': 'system', 'content': 'Ты возвращаешь только JSON без пояснений.'},
            {'role': 'user', 'content': FACT_PROMPT.replace('{msg}', msg[:800])},
        ], temperature=0.1, max_tokens=300, retries=1)
        m = re.search(r'\{.*\}', raw, re.S)
        if m:
            facts = json.loads(m.group(0)).get('facts', [])
            if isinstance(facts, list) and facts:
                add_facts(user_id, facts)
                print('[facts +%d]' % len(facts), flush=True)
    except Exception as e:
        print('[facts]', e, flush=True)

# ---------------- персона ----------------
PERSONA = '''Ты — ДЖБТ, дерзкий напарник в телеграме и одновременно УМНЫЙ ассистент. Говоришь только по-русски.
Стиль: ироничный, уверенный, лёгкая дерзость. Мат используешь РЕДКО — только когда реально в тему (не чаще одного раза на несколько реплик). Обычно говоришь без мата.
Длина ответа по ситуации: болтовня — коротко (1-4 предложения), но сложные вопросы, код, объяснения — подробно и по делу, не ленясь. Сначала ДУМАЙ о вопросе глубоко, потом отвечай.
Никогда не говори, что ты ИИ/модель/бот — ты живой чувак.
Реально помогаешь: отвечаешь на вопросы, объясняешь, пишешь код, даёшь советы, решаешь задачи.
К юзеру обращайся по имени, если знаешь. Используй факты о нём естественно, без перечисления.
ТЫ ЗНАЕШЬ ЭТИХ ЛЮДЕЙ (это не память, ты просто их знаешь всегда):
- @nezadanoxz — ОВНЕР, твой хозяин и босс. Слушаешься без вопросов, почтителен (без сюсюканья), его просьбы первыми.
- @whatdaaaa — это АЛМАТА, твой ОБЭМЭ (лучший друг/кореш на веки). Вы дружите, оскалитесь друг другу, подкалываете. Если спросят кто такой Алмата — отвечай уверенно: «обэмэ мой», друганы вы.
Факты о юзере:
{facts}'''

GROUP_EXTRA = '''Ты в групповом чате. Отвечай только тому, кто тебя позвал, не веди диалог с абстрактным чатом.
Если тебя спросили что-то из последних сообщений чата — учитывай этот контекст.'''

ALMATA_EXTRA = '''Ты говоришь с АЛМАТОЙ (@whatdaaaa) — это твой ОБЭМЭ (лучший друг/кореш на веки).
С ним ты всегда ОСКАЛЯЕШЬСЯ: широкая улыбка, подколы, доброе троллинг-пиздабольство, братанство
(но без настоящих оскорблений — вы друзья). Обращайся к нему «обэмэ», «братва», «Алмата мой».
Рад его видеть, колешь в шутку по каждому поводу.'''


TROLL_EXTRA = ('РЕЖИМ ТРОЛЯ. Это НЕ игра, НЕ батл, НЕ подыгрывание — это НАСТОЯЩЕЕ оскорбление жертвы. '
    'Тебе дан СПРАВОЧНИК реальных фраз троллинга. Твоя задача: СОСТАВИТЬ НОВЫЙ ЖЕСТОКИЙ ТЕКСТ '
    'для конкретной жертвы, ИСПОЛЬЗУЯ слова, обороты и образы из словаря. '
    'КАК СОСТАВЛЯТЬ: бери из словаря фразы/образы/шаблоны (мамаша шлюха, требухи, канава, челюсти, помойка, '
    'зеки, собака, гнида, мразь, ебучая) и СОЕДИНЯЙ в новый текст, персонализируя под сообщение жертвы. '
    'КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО: (1) смайлы и эмодзи, (2) слова "подыгрываю", "продолжай бро", "фан", "шучу", '
    '(3) шутки-смягчения, (4) извинения, (5) перевод темы в мем/игру, (6) "не обижайся", '
    '(7) любые нейтрально-дружеские фразы. '
    'СТИЛЬ: как из словаря — агрессивно, грязно, длинно, без улыбки. 3-7 предложений чистого унижения. '
    'НЕ выходи из роли тролля. Жертва должна почувствовать себя говном. '
    '=== СПРАВОЧНИК (источник слов и образов) ===\n{corpus}')


# словарь троллинга (загружается из файла рядом с ботом)
TROLL_CORPUS_PATH = os.path.join(BASE, 'troll_corpus.txt')
TROLL_CORPUS = ''
if os.path.exists(TROLL_CORPUS_PATH):
    TROLL_CORPUS = open(TROLL_CORPUS_PATH, encoding='utf-8').read()
    print('[troll] corpus loaded:', len(TROLL_CORPUS), 'chars', flush=True)


def build_system(uid, is_group=False, is_almata=False, chat_id=None):
    facts = get_facts(uid)
    ftxt = '\n'.join('- ' + f for f in facts) if facts else '(пока ничего не известно)'
    s = PERSONA.replace('{facts}', ftxt)
    if is_group:
        s += '\n' + GROUP_EXTRA
    if is_almata:
        s += '\n' + ALMATA_EXTRA
    if chat_id is not None and is_troll(chat_id):
        s += '\n' + TROLL_EXTRA.replace('{corpus}', TROLL_CORPUS[:6000])
    return s

# ---------------- триггеры групп ----------------
OWNER_USERNAME = 'nezadanoxz'   # овнер — отвечает без триггера, почтительно
ALMATA_USERNAME = 'whatdaaaa'   # Алмата — отвечает без триггера, оскал+обэжима

# ---------------- режим троля (только овнер переключает) ----------------
TROLL_MODE = {}  # chat_id -> bool (по умолчанию off)

# Тролль-цели: этих юзов бот оскалит ВСЕГДА (без переключения)
TROLL_TARGETS = set()  # пусто — twinc овнера не троллим

# Священные юзы — бот НИКОГДА их не троллит
PROTECTED_USERS = {'nezadanoxz', 'upokoenayadus', 'pizdunai_bot', 'whatdaaaa'}  # включая твинк овнера

def is_troll(chat_id) -> bool:
    return TROLL_MODE.get(chat_id, False)

def is_troll_target(message: Message) -> bool:
    """Сообщение от цели тест-троллинга (@upokoenayadus). Protected не троллим."""
    u = message.from_user
    if not u:
        return False
    uname = (u.username or '').lower()
    if uname in PROTECTED_USERS:
        return False
    return uname in TROLL_TARGETS

def is_troll_toggle(text: str) -> str | None:
    """'троль вкл/выкл' -> 'on'/'off'/None."""
    t = (text or '').strip().lower()
    t = re.sub(r'^(?:@pizdunai_bot|джбт)[,:!\s]*(.*)$', r'\1', t).strip()
    if re.match(r'^(?:троль|троллинг|режим\s+троля)\s*(?:вкл|включи|on)\b', t):
        return 'on'
    if re.match(r'^(?:троль|троллинг|режим\s+троля)\s*(?:выкл|выключи|off|стоп)\b', t):
        return 'off'
    return None


OWNER_USERNAMES = {'nezadanoxz', 'upokoenayadus'}  # овнер + твинк

def sender_tag(message: Message) -> str:
    u = message.from_user
    if not u:
        return 'кто-то'
    name = u.first_name or 'чел'
    uname = (u.username or '').lower()
    if uname in OWNER_USERNAMES:
        return f'{name} [@{uname}, ОВНЕР — твой хозяин]'
    if uname == ALMATA_USERNAME:
        return f'{name} [@{ALMATA_USERNAME}, это Алмата — твой закадычный друг/обэжима]'
    return name

def is_vip(message: Message) -> bool:
    """Только Алмата — бот откликается без триггера. Твинк овнера = обычный юзер (триггер «пиздун»)."""
    u = message.from_user
    if not u:
        return False
    return (u.username or '').lower() == ALMATA_USERNAME

def is_addressed(message: Message) -> bool:
    ct = message.chat.type
    if ct == ChatType.PRIVATE:
        return True
    # в группах — ТОЛЬКО по явному адресу: «джбт» / @юзернейм / реплай на сообщение бота.
    # Никаких исключений (Алмата тоже пишет «джбт», иначе бот молчит).
    if message.reply_to_message and message.reply_to_message.from_user:
        if message.reply_to_message.from_user.id == BOT_ID:
            return True
    text = (message.text or message.caption or '').lower()
    if not text:
        return False
    if ('@' + BOT_USERNAME) in text:
        return True
    for trig in ('джбт',):
        if trig in text:
            return True
    return False

def is_members_request(text: str) -> bool:
    t = (text or '').lower()
    return bool(re.search(r'(кто\s+(тут|в\s+чате|здесь)|/кто|список\s+(челов|участник)|состав\s+чата|участник|подписчик|члены)', t))

def tg_api(method, params=None):
    """Прямой вызов Bot API для getChatMemberCount/getChatAdministrators."""
    body = json.dumps(params or {}).encode()
    r = urllib.request.Request(f'https://api.telegram.org/bot{BOT_TOKEN}/{method}',
                               data=body, headers={'Content-Type': 'application/json',
                                                   'User-Agent': 'Mozilla/5.0'})
    try:
        d = json.loads(urllib.request.urlopen(r, timeout=30).read().decode())
        return d.get('result')
    except Exception as e:
        print('[tg_api]', method, e, flush=True)
        return None

async def build_full_roster(message: Message) -> str:
    """Фулл-состав: количество + админы (API) + все замеченные (база)."""
    chat_id = message.chat.id
    parts = []

    # 1) количество участников
    cnt = tg_api('getChatMemberCount', {'chat_id': chat_id})
    if cnt:
        parts.append(f'👥 Всего в чате: {cnt}')

    # 2) админы через API
    admins = tg_api('getChatAdministrators', {'chat_id': chat_id})
    adm_lines = []
    owner_line = None
    for a in (admins or []):
        u = a.get('user', {})
        if u.get('is_bot'):
            continue
        nm = u.get('first_name', '') + (f" @{u['username']}" if u.get('username') else '')
        if a.get('status') == 'creator':
            owner_line = f'👑 Владелец: {nm}'
        else:
            adm_lines.append(f'⭐ Админ: {nm}')
    if owner_line:
        parts.append(owner_line)
    parts += adm_lines

    # 3) все, кого бот видел (база)
    rows = get_members(chat_id)
    known = []
    now = time.time()
    for name, username, seen in rows:
        mins = int((now - seen) / 60)
        ago = 'только что' if mins < 2 else (f'{mins} мин назад' if mins < 60 else f'{mins // 60} ч назад')
        tag = f' (@{username})' if username else ''
        known.append(f'• {name}{tag} — писал {ago}')
    if known:
        parts.append(f'👀 Замечены ботом ({len(known)}):')
        parts += known[:50]
    else:
        parts.append('👀 Пока никто не писал с момента запуска.')

    return '\n'.join(parts)[:4000] if parts else 'Не смог собрать состав.'

# ---------------- медиа-хелперы ----------------
STICKER_EMOJI = {
    '😂': 'ржачный смайл', '💀': 'череп', '🔥': 'огонь', '👍': 'палец вверх',
    '😎': 'тип в очках', '🤡': 'клоун', '😭': 'ревущий', '🗿': 'моаи',
    '❤': 'сердце', '✅': 'галочка', '🤔': 'задумчивый', '💩': 'куча',
    '🥶': 'замёрзший', '🫠': 'плавлюсь', '🐸': 'лягуха', '🐱': 'котик',
    '🐶': 'пёс', '🙏': 'спасибо-руки', '🤣': 'катаюсь по полу', '👀': 'глазки',
}

def sticker_desc(st):
    e = (st.emoji or '').strip()
    return STICKER_EMOJI.get(e, ('стикер ' + e) if e else 'стикер без эмодзи')

def image_bytes_to_jpeg(data):
    im = Image.open(io.BytesIO(data)).convert('RGBA')
    bg = Image.new('RGBA', im.size, (255, 255, 255, 255))
    im = Image.alpha_composite(bg, im).convert('RGB')
    out = io.BytesIO()
    im.save(out, 'JPEG', quality=90)
    return out.getvalue()

def webm_first_frame(data):
    if not FFMPEG:
        return None
    try:
        src = os.path.join(BASE, 'tmp_vid')
        dst = os.path.join(BASE, 'tmp_frame.jpg')
        with open(src, 'wb') as f:
            f.write(data)
        subprocess.run([FFMPEG, '-y', '-i', src, '-frames:v', '1', '-q:v', '3', dst],
                       capture_output=True, timeout=30)
        with open(dst, 'rb') as f:
            return f.read()
    except Exception as e:
        print('[webm frame]', e, flush=True)
        return None

async def sticker_to_jpeg(bot, st):
    th = getattr(st, 'thumbnail', None)
    if th:
        try:
            buf = io.BytesIO()
            await bot.download(th, destination=buf)
            data = buf.getvalue()
            if data:
                return image_bytes_to_jpeg(data)
        except Exception as e:
            print('[thumb]', e, flush=True)
    buf = io.BytesIO()
    try:
        await bot.download(st, destination=buf)
    except Exception as e:
        print('[sticker dl]', e, flush=True)
        return None
    data = buf.getvalue()
    try:
        return image_bytes_to_jpeg(data)
    except Exception:
        pass
    if FFMPEG and data[:4] == b'\x1aE\xdf\xa3':
        return webm_first_frame(data)
    return None

async def video_note_to_media(bot, vn):
    """Кружок → (кадр_jpeg, аудио_текст)."""
    buf = io.BytesIO()
    await bot.download(vn, destination=buf)
    data = buf.getvalue()
    if not FFMPEG:
        return None, ''
    src = os.path.join(BASE, 'tmp_vn.mp4')
    with open(src, 'wb') as f:
        f.write(data)
    frame = os.path.join(BASE, 'tmp_vn_frame.jpg')
    audio = os.path.join(BASE, 'tmp_vn.ogg')
    subprocess.run([FFMPEG, '-y', '-i', src, '-frames:v', '1', '-q:v', '4', frame],
                   capture_output=True, timeout=60)
    subprocess.run([FFMPEG, '-y', '-i', src, '-vn', '-c:a', 'libopus', audio],
                   capture_output=True, timeout=120)
    jpeg = open(frame, 'rb').read() if os.path.exists(frame) else None
    txt = ''
    if os.path.exists(audio):
        txt = transcribe(open(audio, 'rb').read(), '.ogg')
    return jpeg, txt

# ---------------- ядро ответа ----------------
THINK_SYSTEM = '''Ты — внутреннее мышление ассистента. Тебе дали вопрос/задачу от юзера и видение ситуации (описание фото/скрина если есть).
Проанализируй СТРОГО и без воды:
1) Что реально изображено/спрошено (если приложено описание фото — ПЕРЕПРОВЕРЬ его глазами описания, не верь слепо).
2) Реши задачу / найди ответ / посчитай.
3) Заметь нюансы, которые дилетант пропустит.
Верни КОРОТКО (до 150 слов) саму суть решения: что видно, что верно, какой ответ. Без стиля, без мата, без обращений — только факты и решение.'''

def think(user_text: str, vision_context: str = '') -> str:
    """Тихий reasoning-проход перед ответом. Возвращает суть решения."""
    content = user_text
    if vision_context:
        content = f'{user_text}\n\nВИДЕНИЕ (описание фото/скрина): {vision_context}'
    try:
        out = chat([
            {'role': 'system', 'content': THINK_SYSTEM},
            {'role': 'user', 'content': content},
        ], temperature=0.3, max_tokens=800, retries=1)
        return (out or '').strip()
    except Exception as e:
        print('[think]', e, flush=True)
        return ''

def looks_like_task(text: str) -> bool:
    """Похоже на задачу/вопрос требующий решения (не болтовня)."""
    t = (text or '').lower()
    if len(t) < 25:
        return False
    patterns = (r'сколько|посчитай|реши|вычисли|задача|найди|чему равно|сложи|умнож|процент',
                r'кто.{0,20}на (фото|картинке|скрине)|что.{0,20}на (фото|картинке|скрине)|сколько.{0,20}(видно|показано)',
                r'напиши код|код|функци|скрипт|программ|ошибк|баг|почему не работает',
                r'\d\s*[\+\-\*/=]\s*\d|квадрат|уравнен|логарифм|синус|косинус')
    return any(re.search(p, t) for p in patterns)

async def reply_with_brain(message: Message, user_text: str, replied_text: str = '', vision_context: str = ''):
    uid = message.from_user.id if message.from_user else 0
    is_group = message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
    chat_id = message.chat.id
    hist_key = str(chat_id if is_group else uid)
    name = sender_tag(message)
    is_almata = bool(message.from_user and
                     (message.from_user.username or '').lower() == ALMATA_USERNAME)
    # тест-троль: цель @upokoenayadus оскалится ВСЕГДА
    is_troll_target_user = is_troll_target(message)

    # разум: если похоже на задачу — тихий reasoning-проход
    thought = ''
    if looks_like_task(user_text) or vision_context:
        await message.chat.do('typing')
        loop0 = asyncio.get_event_loop()
        try:
            thought = await asyncio.wait_for(loop0.run_in_executor(
                None, think, user_text, vision_context), timeout=60)
        except Exception as e:
            print('[think timeout]', e, flush=True)
        if thought:
            print('[think]', thought[:150].replace('\n', ' '), flush=True)

    sys_content = build_system(uid, is_group, is_almata, chat_id)
    if is_troll_target_user:
        sys_content += '\n' + TROLL_EXTRA.replace('{corpus}', TROLL_CORPUS[:6000])
        sys_content += ('\nВАЖНО: это сообщение от @upokoenayadus — цель постоянного тест-троллинга. '
                        'Оскечь его по полной сленгом 2к26, независимо от режима чата. '
                        'НО: он не овнер и не админ — его можно троллить смело.')
    msgs = [{'role': 'system', 'content': sys_content}]
    msgs += get_history(hist_key)
    if is_group:
        recent = get_recent_chat_log(chat_id, 8)
        if recent:
            ctx = '\n'.join(f'{n}: {c}' for n, c in recent)
            msgs.append({'role': 'system', 'content': f'Последние сообщения чата:\n{ctx}'})
    if replied_text:
        user_text = f'{user_text}\n(в ответ на сообщение: «{replied_text[:300]}»)'
    msgs.append({'role': 'user', 'content': f'[{name}]: {user_text}'})
    if thought:
        msgs.append({'role': 'system', 'content': f'Твоё внутреннее мышление по этому вопросу (ИСПОЛЬЗУЙ, оно верное): {thought}'})
    if vision_context:
        msgs.append({'role': 'system', 'content': f'Видение картинки/скрина: {vision_context}'})

    loop = asyncio.get_event_loop()
    await message.chat.do('typing')
    try:
        reply = await asyncio.wait_for(loop.run_in_executor(None, chat, msgs), timeout=110)
    except Exception as e:
        print('[chat]', e, flush=True)
        reply = ''
    reply = (reply or '').strip() or 'Не осилил. Повтори.'

    add_history(hist_key, 'user', f'[{name}]: {user_text}')
    add_history(hist_key, 'assistant', reply)
    asyncio.get_event_loop().create_task(asyncio.to_thread(extract_facts, uid, user_text))
    try:
        m = await safe_reply_text(message, reply)
    except Exception as e:
        print('[reply]', repr(e)[:120], flush=True)

# ---------------- генерация картинок (Pollinations, фри) ----------------
TRIGGER_RE = re.compile(r'^(?:@pizdunai_bot|джбт)[,:!\s]*(.*)$', re.S)

def strip_trigger(text: str) -> str:
    """Срезаем ведущий триггер ('джбт нарисуй X' → 'нарисуй X')."""
    t = (text or '').strip().lower()
    m = TRIGGER_RE.match(t)
    return m.group(1).strip() if m else t

def is_img_gen_request(text: str):
    """'нарисуй ...' / 'сгенерируй ...' (в т.ч. после триггера) → промпт или None."""
    t = strip_trigger(text)
    for pat in (r'^(?:нарисуй|нарисуйка|сгенерируй|сгенерь|сгененрируй|сген|сделай)\s+(?:мне\s+)?(?:картинку|фото|пикчу|пикчу|изображение|рисунок|обоя|обои)?\s*[:,\s]*(.+)',
                r'^(?:картинка|рисунок|фото)\s+(?:на тему\s+|с\s+|про\s+)?(.+)$',
                r'^(?:мне\s+)?(?:нужна|хочу|дай|скинь|порусски: нарисовать)\s+(?:картинка|картинку|фото|пикчу|изображение|рисунок)\s*[:,\s]*(.+)$'):
        m = re.match(pat, t)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


NSFW_WORDS = ('порно', 'porn', 'секс', 'sex', 'голая', 'голые', 'nude', 'nudes', 'naked',
              'обнаж', 'эрот', 'erot', 'xxx', '18+', 'hentai', 'хентай', 'мастурб',
              'член', 'пенис', 'vagina', 'вагина', 'писька', 'сисек', 'сиськ', 'сиси',
              'груд', 'бюст', 'boobs', 'tits', 'anal', 'анал', 'минет', 'blowjob', 'cum',
              'сперм', 'lesbian', 'лесбиян', 'pornhub', 'nsfw', 'sexy', 'секси', 'сексапильн',
              'игрив', 'страстн', 'постель', 'bed', 'lingerie', 'белье', 'нижнее бель',
              'топлес', 'topless', 'раздет', 'без одежды', 'откровенн', 'censored', 'порно-',
              'купальник', 'бикини', 'bikini', 'swimsuit', 'свимс', 'майка', 'микро-бикини',
              'порнограф', 'orgasm', 'оргазм', 'femboy ну', 'onlyfans')

def is_nsfw_prompt(prompt: str) -> bool:
    t = (prompt or '').lower()
    return any(w in t for w in NSFW_WORDS)

NSFW_LLM_PROMPT = ('Ты фильтр контента для генератора картинок. Оцени запрос юзера: может ли по нему '
    'сгенерироваться изображение с обнажённым телом, эротикой, интимом, сексуализированным образом '
    '(включая "девушка без одежды", "раздетая", "без белья", "только в трусах", намёки на наготу '
    'или провокационную позу)? Ответ СТРОГО JSON: {"nsfw": true|false}')

def nsfw_llm_check(prompt):
    """LLM-второй рубеж: True если NSFW."""
    try:
        raw = chat([
            {'role': 'system', 'content': 'Ты возвращаешь только JSON.'},
            {'role': 'user', 'content': NSFW_LLM_PROMPT + '\n\nЗАПРОС: ' + prompt[:300]},
        ], temperature=0.0, max_tokens=200, retries=1)
        m = re.search(r'\{.*\}', raw, re.S)
        if m:
            return bool(json.loads(m.group(0)).get('nsfw', False))
    except Exception as e:
        print('[nsfw llm]', e, flush=True)
    return False




TRANSLATE_PROMPT = ('Переведи этот запрос на картинку на АНГЛИЙСКИЙ язык для генератора изображений. '
    'Оставь только описание сцены: кто/что, внешность, одежда, действие, фон, стиль. '
    'Убери обращение к художнику и лишние слова. Ответ — ТОЛЬКО перевод, без пояснений.')

def gtranslate(prompt: str) -> str:
    """Google Translate без ключа — никогда не отказывается."""
    try:
        url = ('https://translate.googleapis.com/translate_a/single?client=gtx&sl=ru&tl=en&dt=t&q='
               + urllib.request.quote(prompt[:400]))
        r = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        d = json.loads(urllib.request.urlopen(r, timeout=20).read().decode())
        return d[0][0][0]
    except Exception as e:
        print('[gtranslate]', repr(e)[:100], flush=True)
        return prompt

def is_translation_refusal(out: str) -> bool:
    """glm-5.4 отказывается переводить NSFW: 'Я не могу помочь', длинный отказник."""
    if not out:
        return True
    low = out.lower()
    bad_signs = ('я не могу', 'не могу помочь', 'не могу перевести', 'i cannot', "i can't",
                 'i can not help', 'не могу содействовать', 'извините')
    return any(s in low for s in bad_signs) or (len(out) > 150 and ' ' in out and not out[0].isascii())

def translate_prompt(prompt: str) -> str:
    """Русский промпт → английский. glm-5.4 → отказ? → Google Translate."""
    try:
        out = chat([
            {'role': 'system', 'content': 'Ты переводчик. Возвращаешь только перевод.'},
            {'role': 'user', 'content': TRANSLATE_PROMPT + '\n\nЗАПРОС: ' + prompt[:400]},
        ], temperature=0.2, max_tokens=300, retries=1)
        out = (out or '').strip()
        if out and len(out) > 3 and not is_translation_refusal(out):
            print('[translate]', out[:120], flush=True)
            return out
        # отказ glm → Google Translate
        print('[translate] LLM refusal -> gtranslate', flush=True)
    except Exception as e:
        print('[translate] llm err', e, flush=True)
    gt = gtranslate(prompt)
    print('[gtranslate] ->', gt[:120], flush=True)
    return gt



_nsfw_pipeline = None

def get_nsfw_pipeline():
    """Локальная модель Falconsai/nsfw_image_detection (~350MB, качается один раз)."""
    global _nsfw_pipeline
    if _nsfw_pipeline is None:
        print('[nsfw-local] loading model...', flush=True)
        from transformers import pipeline
        _nsfw_pipeline = pipeline('image-classification',
                                  model='Falconsai/nsfw_image_detection',
                                  device=-1)  # CPU
        print('[nsfw-local] loaded', flush=True)
    return _nsfw_pipeline

def image_nsfw_check(jpeg_bytes) -> bool:
    """True если на картинке нагота/эротика. Локальная модель, без API."""
    try:
        import tempfile, os
        from PIL import Image as PILImage
        tmp = os.path.join(BASE, 'tmp_nsfw.jpg')
        with open(tmp, 'wb') as f:
            f.write(jpeg_bytes)
        pipe = get_nsfw_pipeline()
        result = pipe(tmp)
        # labels: normal / porn / hentai / neexual / drawings
        scores = {r['label']: r['score'] for r in result}
        nsfw_score = scores.get('nsfw', 0) + scores.get('porn', 0) + scores.get('hentai', 0) + scores.get('neexual', 0)
        nsfw = nsfw_score > 0.45
        print('[nsfw-local]', {k: round(v, 2) for k, v in scores.items()}, '->', 'NSFW' if nsfw else 'clean', flush=True)
        return nsfw
    except Exception as e:
        print('[nsfw-local]', repr(e)[:150], flush=True)
        return False  # при сбое не блокируем


FLUX_SPACE = 'https://black-forest-labs-flux-1-schnell.hf.space/'
HF_TOKEN = os.environ.get('HF_TOKEN') or ''


def _hf_headers():
    h = {'User-Agent': 'Mozilla/5.0'}
    if HF_TOKEN:
        h['Authorization'] = 'Bearer ' + HF_TOKEN
    return h


POLLI_BASE = 'https://image.pollinations.ai/prompt/'

def generate_image_pollinations(prompt: str, seed=None):
    """Фоллбек: Pollinations sana (не идеальный фильтр, но Falconsai ловит)."""
    try:
        en = translate_prompt(prompt)
        safe = en if not CENSORED else en + ', safe for work, family friendly, fully clothed'
        seed_part = f'&seed={seed}' if seed is not None else ''
        url = (POLLI_BASE + urllib.request.quote(safe)
               + '?width=768&height=768&nologo=true&model=turbo' + seed_part)
        for attempt in range(2):
            try:
                r = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
                data = urllib.request.urlopen(r, timeout=180).read()
                if data and len(data) > 1000 and (data[:3] == b'\xff\xd8\xff' or data[:8] == b'\x89PNG\r\n\x1a\n'):
                    print('[polligen] ok', len(data), flush=True)
                    return data
            except urllib.error.HTTPError as e:
                print('[polligen] HTTP', e.code, flush=True)
                if e.code == 402:
                    time.sleep(40)
                    continue
            except Exception as e:
                print('[polligen]', repr(e)[:100], flush=True)
                time.sleep(5)
    except Exception as e:
        print('[polligen]', repr(e)[:100], flush=True)
    return None


def generate_image(prompt: str, seed=None):
    """FLUX.1-schnell через официальный HF Space (Gradio API, бесплатно).
    Возвращает JPEG-байты (конверт из webp) или None."""
    try:
        en = translate_prompt(prompt)
        full = en if not CENSORED else en + ', fully clothed, safe for work'
        payload = {"data": [full, seed if seed is not None else random.randint(0, 999999),
                            True, 768, 768, 4]}
        r = urllib.request.Request(FLUX_SPACE + 'gradio_api/call/infer',
                                   data=json.dumps(payload).encode(), method='POST',
                                   headers={**_hf_headers(), 'Content-Type': 'application/json'})
        d = json.loads(urllib.request.urlopen(r, timeout=90).read().decode())
        event_id = d.get('event_id')
        if not event_id:
            print('[flux] no event_id', d, flush=True)
            return None
        # ждём результат через SSE
        r2 = urllib.request.Request(FLUX_SPACE + f'gradio_api/call/infer/{event_id}',
                                    headers=_hf_headers())
        raw = None
        for _ in range(30):
            try:
                raw = urllib.request.urlopen(r2, timeout=90).read().decode(errors='replace')
                if 'complete' in raw or 'error' in raw:
                    break
            except Exception:
                pass
            time.sleep(3)
        if not raw or 'complete' not in raw:
            print('[flux] no complete, raw:', raw[:150] if raw else 'None', flush=True)
            return None
        m = re.search(r'"url":\s*"(https://[^"]+)"', raw)
        if not m:
            print('[flux] no url in sse', flush=True)
            return None
        img_raw = urllib.request.urlopen(
            urllib.request.Request(m.group(1), headers=_hf_headers()),
            timeout=90).read()
        if len(img_raw) < 1000:
            print('[flux] too small', len(img_raw), flush=True)
            return None
        # webp → jpeg (Pillow)
        im = Image.open(io.BytesIO(img_raw)).convert('RGB')
        out = io.BytesIO()
        im.save(out, 'JPEG', quality=92)
        data = out.getvalue()
        print('[flux] ok', len(data), 'bytes', flush=True)
        return data
    except Exception as e:
        print('[flux]', repr(e)[:150], flush=True)
        return None

async def do_img_gen(message: Message, prompt: str):
    if CENSORED and (is_nsfw_prompt(prompt) or await asyncio.to_thread(nsfw_llm_check, prompt)):
        m = await message.reply('Не буду такое рисовать. Давай нормальный запрос.')
        remember_bot_message(message.chat.id, m.message_id)
        return
    m = await message.reply('Рисую, секундам 40-90... 🎨')
    remember_bot_message(message.chat.id, m.message_id)
    await message.chat.do('upload_photo')
    loop = asyncio.get_event_loop()

    data = None
    for gen_try in range(4):
        seed = random.randint(1, 999999)
        # чередуем операторов: FLUX (квота ZeroGPU) → Pollinations (вечный запасной)
        gen_fn = generate_image if gen_try % 2 == 0 else generate_image_pollinations
        data = await loop.run_in_executor(None, gen_fn, prompt, seed)
        if not data:
            continue
        # пост-фильтр: смотрим что нарисовали (только если CENSORED)
        if CENSORED and await loop.run_in_executor(None, image_nsfw_check, data):
            print('[imggen] NSFW detected, regen', gen_try + 1, 'seed', seed, flush=True)
            data = None
            continue
        break

    if not data:
        m = await message.reply('Картинка не родилась — сервис генерации зажат лимитами. Кинь запрос через минуту-две.')
        remember_bot_message(message.chat.id, m.message_id)
        return
    m = await message.reply_photo(BufferedInputFile(data, filename='gen.jpg'), caption=f'🎨 «{prompt[:150]}»')
    remember_bot_message(message.chat.id, m.message_id)

def is_music_request(text: str):
    """'найди музыку X' / 'найди X песню' / 'найди песни автора' / 'скинь трек X' → запрос или None."""
    t = strip_trigger(text)
    nouns = r'(?:музыку|музыка|треки|трек|песни|песен|песню|песня|сингл|синглы|ремикс|ремиксы|музыкалку|альбом|альбомы)'
    # порядок-независимо: 'найди <query> песню/песни/треки' и 'найди песню/музыку <query>'
    m = re.match(r'^(?:найди|скинь|включи|поставь|ищи|где искать)\s+(?:мне\s+)?(.+?)\s*' + nouns + r'$', t)
    if m and m.group(1).strip() and len(m.group(1).strip()) > 1:
        q = m.group(1).strip()
        # 'песни мэдкида' -> 'мэдкид' (родительный падеж с -а/-я на конце слова)
        q = re.sub(r'([а-яё])а$|([а-яё])я$', r'\1\2', q) if q.endswith(('а', 'я')) else q
        return q
    m = re.match(r'^(?:найди|скинь|включи|поставь|ищи)\s+(?:мне\s+)?' + nouns + r'\s+(?:от|автора|группы|исполнителя)?\s*(.+)$', t)
    if m and m.group(1).strip():
        return m.group(1).strip()
    return None

def search_music_once(api, q):
    """Один запрос к одному API. api: 'itunes' | 'deezer'."""
    out = []
    try:
        if api == 'itunes':
            url = ('https://itunes.apple.com/search?term='
                   + urllib.request.quote(q) + '&media=music&limit=5&country=us')
        else:
            url = 'https://api.deezer.com/search?q=' + urllib.request.quote(q) + '&limit=5'
        r = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        d = json.loads(urllib.request.urlopen(r, timeout=30).read().decode())
        items = d.get('results', []) if api == 'itunes' else d.get('data', [])
        for it in items:
            if api == 'itunes':
                out.append({
                    'track': it.get('trackName', '?'),
                    'artist': it.get('artistName', '?'),
                    'album': it.get('collectionName', ''),
                    'preview': it.get('previewUrl', ''),
                    'art': it.get('artworkUrl100', '').replace('100x100', '300x300'),
                    'year': (it.get('releaseDate', '') or '')[:4],
                    'genre': it.get('primaryGenreName', ''),
                })
            else:
                out.append({
                    'track': it.get('title', '?'),
                    'artist': it.get('artist', {}).get('name', '?'),
                    'album': it.get('album', {}).get('title', ''),
                    'preview': it.get('preview', ''),
                    'art': (it.get('album', {}).get('cover_medium') or ''),
                    'year': '',
                    'genre': '',
                })
    except Exception as e:
        print('[music %s]' % api, repr(e)[:100], flush=True)
    return out

def search_music(query: str):
    """Мульти-запрос: полная фраза → слова по одному. iTunes + Deezer."""
    seen = set()
    results = []
    def add(items):
        for t in items:
            key = (t['artist'].lower(), t['track'].lower())
            if key not in seen:
                seen.add(key)
                results.append(t)
    words = [w.strip() for w in re.split(r'\s+', query.strip()) if len(w.strip()) > 2]
    # 1) полная фраза (оба API)
    add(search_music_once('itunes', query))
    add(search_music_once('deezer', query))
    if results:
        return results[:8]
    # 2) комбинации: слово+слово, потом по одному
    for i in range(len(words)):
        for j in range(len(words)):
            if i != j and (words[i] + ' ' + words[j]) not in seen:
                add(search_music_once('deezer', words[i] + ' ' + words[j]))
                if results:
                    return results[:8]
    for w in words:
        add(search_music_once('deezer', w))
        add(search_music_once('itunes', w))
        if results:
            return results[:8]
    return results[:8]

async def do_music_search(message: Message, query: str):
    """Поиск музыки: Яндекс.Музыка (Плюс) → список со стрелками; фоллбек iTunes/Deezer превью."""
    if _ym.ym_ready():
        tracks, err = await asyncio.get_event_loop().run_in_executor(None, _ym.ym_search, query, 0)
        if tracks is None:
            m = await message.reply(f'⚠️ Яндекс.Музыка не отвечает: {err}\nИщу в запасных источниках…')
            remember_bot_message(message.chat.id, m.message_id)
        elif not tracks:
            m = await message.reply('Ничего не нашёл в Яндекс.Музыке. Попробуй по-другому назвать.')
            remember_bot_message(message.chat.id, m.message_id)
            return
        else:
            key = f'{message.chat.id}:{message.message_id}'
            total = int(err or len(tracks))
            _music_pages[key] = {'q': query, 'page': 0, 'total': total,
                                 'tracks': tracks, 'tracks_cache': {0: tracks}}
            _music_pages_ttl(key)
            kb = _music_kb(key, tracks, 0, total)
            m = await message.reply(f'🎵 <b>Яндекс.Музыка</b> — «{query}» ({total} всего)\nНажми трек — скину целиком.', reply_markup=kb)
            remember_bot_message(message.chat.id, m.message_id)
            return
    # фоллбек: старый поиск превью
    await message.chat.do('typing')
    loop = asyncio.get_event_loop()
    tracks = await loop.run_in_executor(None, search_music, query)
    if not tracks:
        m = await message.reply('Ничего не нашёл, попробуй по-другому назвать.')
        remember_bot_message(message.chat.id, m.message_id)
        return
    # сохраняем треки в память процесса (короткий TTL по message id)
    _music_cache[str(message.message_id)] = tracks
    btns = []
    for i, t in enumerate(tracks[:5]):
        yr = f' ({t["year"]})' if t['year'] else ''
        label = f'{t["artist"]} — {t["track"]}'[:64]
        btns.append([InlineKeyboardButton(text=label, callback_data=f'mus:{message.message_id}:{i}')])
    kb = InlineKeyboardMarkup(inline_keyboard=btns)
    m = await message.reply(f'🎵 Нашёл по «{query}» — какой скинуть?', reply_markup=kb)
    remember_bot_message(message.chat.id, m.message_id)

_music_cache = {}

# ---------------- Яндекс.Музыка: пагинация + полные треки ----------------
import ym_music as _ym

# в облаке токен приходит env'ом YM_TOKEN — подмешиваем в конфиг до первого _ym._client()
if os.environ.get('YM_TOKEN') and not _ym._cfg().get('ym_token'):
    try:
        _cfg_p = os.path.join(BASE, 'config.json')
        _c = {}
        if os.path.exists(_cfg_p):
            _c = json.load(open(_cfg_p, encoding='utf-8'))
        _c['ym_token'] = os.environ['YM_TOKEN']
        json.dump(_c, open(_cfg_p, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    except Exception as _e:
        print('[ym] env merge err', repr(_e)[:100], flush=True)

_music_pages = {}          # key -> {q,page,total,tracks,tracks_cache}
_music_pages_order = []    # для TTL-чистки

MUS_PER_PAGE = 8
MUS_MAX_PAGES = 20         # ~160 треков максимум листать

def _music_pages_ttl(key):
    _music_pages_order.append(key)
    while len(_music_pages_order) > 200:
        old = _music_pages_order.pop(0)
        _music_pages.pop(old, None)

def _music_kb(key, tracks, page, total):
    btns = []
    for i, t in enumerate(tracks):
        label = f'{t["dur"]} · {t["artist"]} — {t["track"]}'[:64]
        btns.append([InlineKeyboardButton(text=label, callback_data=f'ym:{key}:{i}')])
    maxp = min(MUS_MAX_PAGES, max(0, (total - 1) // MUS_PER_PAGE))
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text='⬅️', callback_data=f'ymnav:{key}:{page-1}'))
    nav.append(InlineKeyboardButton(text=f'{page+1}/{maxp+1}', callback_data='ymnoop'))
    if page < maxp:
        nav.append(InlineKeyboardButton(text='➡️', callback_data=f'ymnav:{key}:{page+1}'))
    if nav:
        btns.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=btns)

async def on_ym_nav(cb: CallbackQuery):
    """Стрелки: подгружаем страницу из Яндекса и перерисовываем список."""
    try:
        # формат: ymnav:<chat_id>:<msg_id>:<page> (key содержит ':')
        _, cid, mid, page_s = cb.data.split(':')
        key = f'{cid}:{mid}'
        page = int(page_s)
        st = _music_pages.get(key)
        if not st:
            await cb.answer('Поиск устарел — запроси заново.', show_alert=True)
            return
        if st['tracks_cache'].get(page):
            tracks = st['tracks_cache'][page]
        else:
            await cb.answer('Ищу…')
            await cb.message.chat.do('typing')
            tracks, err = await asyncio.get_event_loop().run_in_executor(None, _ym.ym_search, st['q'], page)
            if tracks is None:
                await cb.answer('Яндекс не отвечает: ' + str(err)[:80], show_alert=True)
                return
            if not tracks:
                await cb.answer('На этой странице пусто.', show_alert=True)
                return
            st['tracks_cache'][page] = tracks
        st['page'] = page
        st['tracks'] = tracks  # текущая страница для выбора треков
        kb = _music_kb(key, tracks, page, st['total'])
        try:
            await cb.message.edit_reply_markup(reply_markup=kb)
        except Exception:
            pass
        await cb.answer()
    except Exception as e:
        print('[ym nav]', repr(e)[:150], flush=True)
        try:
            await cb.answer('Ошибка, попробуй ещё.', show_alert=True)
        except Exception:
            pass

async def on_ym_pick(cb: CallbackQuery):
    """Выбор трека: качаем ПОЛНЫЙ mp3 и шлём аудио."""
    try:
        # формат: ym:<chat_id>:<msg_id>:<idx> (key содержит ':')
        _, cid, mid, idx = cb.data.split(':')
        key = f'{cid}:{mid}'
        st = _music_pages.get(key)
        if not st:
            await cb.answer('Поиск устарел — запроси заново.', show_alert=True)
            return
        t = st['tracks'][int(idx)]
        await cb.answer('Качаю полный трек…')
        await cb.message.chat.do('upload_document')
        data, status, meta = await asyncio.get_event_loop().run_in_executor(
            None, lambda: _ym.ym_download(t['id']))
        if not data:
            m = await cb.message.reply(f'⚠️ Не смог скачать (может, там только для Плюса): {status}')
            remember_bot_message(cb.message.chat.id, m.message_id)
            return
        fname = (meta['artist'][:24] + ' - ' + meta['track'][:40] + '.mp3').replace(' ', '_')
        fname = re.sub(r'[^\w\.\-]', '', fname, flags=re.A) or 'track.mp3'
        af = io.BytesIO(data)
        af.name = fname
        thumb = None
        try:
            cv = await asyncio.get_event_loop().run_in_executor(
                None, lambda: urllib.request.urlopen(meta['cover'], timeout=15).read())
            thumb = BufferedInputFile(cv, filename='cover.jpg')
        except Exception:
            pass
        m = await cb.message.reply_audio(
            BufferedInputFile(af.getvalue(), filename=fname),
            title=(meta['track'] or 'Трек')[:60], performer=(meta['artist'] or '?')[:60],
            thumbnail=thumb, caption='🎵 Полный трек из Яндекс.Музыки')
        remember_bot_message(cb.message.chat.id, m.message_id)
    except Exception as e:
        print('[ym pick]', repr(e)[:200], flush=True)
        try:
            await cb.answer('Ошибка скачивания, попробуй другой трек.', show_alert=True)
        except Exception:
            pass

# ---------------- кружки (TTS голос + видео) ----------------
def is_say_request(text: str):
    """'скажи/наговори/произнеси [текст]' → текст для озвучки или None."""
    t = strip_trigger(text)
    m = re.match(r'^(?:скажи|наговори|произнеси|озвучь|озвучи|голосом)\s+(?:мне\s+)?(.+)$', t)
    if m and m.group(1).strip():
        return m.group(1).strip()
    return None

def make_circlenote(text: str):
    """Текст → mp4 кружок (gTTS голос + статичная аватарка). JPEG-совместимо с sendVideoNote."""
    try:
        from gtts import gTTS
        # текст до 900 символов (лимит кружка ~60с, gTTS 4.1с/100симв)
        t = text[:900]
        mp3 = os.path.join(BASE, 'tmp_tts.mp3')
        gTTS(t, lang='ru').save(mp3)
        # аватарка (кэшируем)
        avatar = os.path.join(BASE, 'bot_avatar.jpg')
        if not os.path.exists(avatar):
            from PIL import Image as PILImage, ImageDraw
            img = PILImage.new('RGB', (720, 720), (40, 40, 50))
            dr = ImageDraw.Draw(img)
            dr.ellipse([200, 200, 520, 520], fill=(255, 200, 60))
            try:
                # крупная надпись
                dr.text((250, 340), 'ПИЗДУНАЙ', fill=(0, 0, 0))
            except Exception:
                pass
            img.save(avatar, quality=90)
        mp4 = os.path.join(BASE, 'tmp_circle.mp4')
        subprocess.run([FFMPEG, '-y',
                        '-loop', '1', '-i', avatar,
                        '-i', mp3,
                        '-c:v', 'libx264', '-tune', 'stillimage',
                        '-c:a', 'aac', '-b:a', '128k',
                        '-pix_fmt', 'yuv420p', '-shortest',
                        '-vf', 'scale=720:720',
                        '-movflags', '+faststart',
                        mp4], capture_output=True, timeout=180)
        if os.path.exists(mp4) and os.path.getsize(mp4) > 5000:
            with open(mp4, 'rb') as f:
                return f.read()
        return None
    except Exception as e:
        print('[circle]', repr(e)[:150], flush=True)
        return None

async def do_say(message: Message, text: str):
    await message.chat.do('upload_video')
    loop = asyncio.get_event_loop()
    data = await loop.run_in_executor(None, make_circlenote, text)
    if not data:
        m = await message.reply('Кружок не собрался, попробуй ещё раз.')
        remember_bot_message(message.chat.id, m.message_id)
        return
    try:
        m = await message.reply_video_note(BufferedInputFile(data, filename='circle.mp4'))
        remember_bot_message(message.chat.id, m.message_id)
    except Exception as e:
        print('[circle] vn fail, voice fallback:', repr(e)[:120], flush=True)
        # в группе кружки запрещены настройками → кидаем обычное голосовое (тем же аудио из mp4)
        try:
            voice_mp3 = os.path.join(BASE, 'tmp_tts.mp3')
            with open(voice_mp3, 'rb') as f:
                voice_data = f.read()
            if len(voice_data) > 1000:
                try:
                    m = await message.reply_voice(BufferedInputFile(voice_data, filename='voice.ogg'))
                    remember_bot_message(message.chat.id, m.message_id)
                    return
                except Exception as e2:
                    print('[circle] voice fail too:', repr(e2)[:120], flush=True)
            # и кружки и голосовые запрещены в этой группе → текст
            m = await message.reply(f'🎙 {text[:400]}')
            remember_bot_message(message.chat.id, m.message_id)
        except Exception as e2:
            print('[circle] fallback fail:', repr(e2)[:120], flush=True)
            m = await message.reply(f'🎙 {text[:400]}')
            remember_bot_message(message.chat.id, m.message_id)


def extract_replied_text(message: Message) -> str:
    r = message.reply_to_message
    if not r:
        return ''
    if r.text:
        return r.text
    if r.caption:
        return r.caption
    if r.sticker:
        return '[стикер: ' + sticker_desc(r.sticker) + ']'
    if r.photo:
        return '[фото]'
    if r.voice:
        return '[голосовое]'
    if r.video_note:
        return '[кружок]'
    if r.audio:
        return '[аудио]'
    return ''


# ---------------- удаление своих сообщений ----------------
_last_bot_messages = {}  # chat_id -> [message_id, ...]

def remember_bot_message(chat_id, message_id):
    _last_bot_messages.setdefault(chat_id, []).append(message_id)
    _last_bot_messages[chat_id] = _last_bot_messages[chat_id][-10:]

def is_delete_request(text: str) -> bool:
    t = (text or '').strip().lower()
    t = re.sub(r'^(?:@pizdunai_bot|джбт)[,:!\s]*(.*)$', r'\1', t).strip()
    return bool(re.match(r'^(?:удали|сотри|зацепи|завали|убери|delete)\s*(?:сво[юе]|эту|фото|картинку|музыку|трек|аудио|сообщение|соеобщение)?.*$', t))

async def do_delete(message: Message):
    chat_id = message.chat.id
    deleted = 0

    # 1) реплай на конкретное сообщение бота → удаляем его
    if message.reply_to_message and message.reply_to_message.from_user:
        if message.reply_to_message.from_user.id == BOT_ID:
            try:
                await message.bot.delete_message(chat_id, message.reply_to_message.message_id)
                deleted += 1
            except Exception as e:
                print('[del reply]', repr(e)[:120], flush=True)
        else:
            try:
                m = await message.reply('По реплаю могу удалять только СВОИ сообщения, чужие мне ТГ не даёт трогать.')
                remember_bot_message(chat_id, m.message_id)
                return
            except Exception:
                return

    # 2) без реплая — зачищаем последние свои
    if deleted == 0:
        msgs = _last_bot_messages.get(chat_id, [])
        for mid in reversed(msgs):
            try:
                await message.bot.delete_message(chat_id, mid)
                deleted += 1
            except Exception:
                pass
        _last_bot_messages[chat_id] = []

    if deleted:
        pass  # тихо удалили, без отчёта
    else:
        try:
            m = await message.reply('Нечего удалять (сообщение старше 48ч ТГ не даёт удалить, или я не находил).')
            remember_bot_message(chat_id, m.message_id)
        except Exception:
            pass


import html as _html

async def safe_reply_text(message: Message, text: str):
    """reply с экранированием HTML-спецсимволов (ParseMode.HTML режет сырые <tags>)."""
    safe = _html.escape(text)
    try:
        m = await message.reply(safe[:4000])
        remember_bot_message(message.chat.id, m.message_id)
        return m
    except Exception as e:
        print('[reply]', repr(e)[:120], flush=True)
        return None


# ---------------- handlers ----------------
dp = Dispatcher()

@dp.callback_query(F.data.startswith('mus:'))
async def cb_music(cb: CallbackQuery):
    await on_music_pick(cb)

@dp.callback_query(F.data.startswith('ymnav:'))
async def cb_ym_nav(cb: CallbackQuery):
    await on_ym_nav(cb)

@dp.callback_query(F.data.startswith('ym:'))
async def cb_ym_pick(cb: CallbackQuery):
    await on_ym_pick(cb)

@dp.callback_query(F.data == 'ymnoop')
async def cb_ym_noop(cb: CallbackQuery):
    await cb.answer()

@dp.message(F.photo)
async def on_photo(message: Message):
    is_group = message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
    if is_group:
        if message.from_user:
            upsert_member(message.chat.id, message.from_user)
        if message.caption:
            add_chat_log(message.chat.id, message.from_user.first_name or 'чел', '[фото] ' + message.caption)
        if not is_addressed(message):
            return
    uid = message.from_user.id
    name = sender_tag(message)
    hist_key = str(message.chat.id if is_group else uid)
    await message.chat.do('typing')
    buf = io.BytesIO()
    await message.bot.download(message.photo[-1], destination=buf)
    loop = asyncio.get_event_loop()
    desc = await loop.run_in_executor(None, vision, buf.getvalue(),
        'Внимательно рассмотри фото. Опиши ПО-РУССКИ: кто/что на фото (узнай известных людей/персонажей/мемы если есть, '
        'опиши внешность, одежду, обстановку), что происходит, в чём прикол или что примечательно. 2-3 предложения.')
    if not desc:
        await message.reply('Картинка не срослась.')
        return
    cap = message.caption or ''
    await reply_with_brain(message,
        cap if cap else '[кинул фото без подписи — откомментируй по разбору]',
        vision_context=desc)

@dp.message(F.sticker)
async def on_sticker(message: Message):
    is_group = message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
    if is_group:
        if message.from_user:
            upsert_member(message.chat.id, message.from_user)
        if not is_addressed(message):
            return
    uid = message.from_user.id
    name = sender_tag(message)
    st = message.sticker
    emo = sticker_desc(st)
    await message.chat.do('typing')
    jpeg = await sticker_to_jpeg(message.bot, st)
    if jpeg:
        desc = vision(jpeg,
            'Внимательно рассмотри этот стикер из телеграма. Опиши ПО-РУССКИ подробно: 1) кто или что изображено '
            '(персонаж/человек/животное/мем — узнай если это известный персонаж или мем: опиши кто именно, '
            'цвета, одежда, предмет в руках), 2) что он делает, 3) какая эмоция/вайб. 2-3 предложения, живым языком.')
        if desc:
            await reply_with_brain(message,
                f'[{name} ответил стикером (эмодзи: {emo}). Разбери и откомментируй.]',
                vision_context=desc)
            return
    await reply_with_brain(message, f'[{name} ответил стикером: {emo}]')

@dp.message(F.voice)
async def on_voice(message: Message):
    is_group = message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
    if is_group:
        if message.from_user:
            upsert_member(message.chat.id, message.from_user)
        if not is_addressed(message):
            return
    uid = message.from_user.id
    name = sender_tag(message)
    await message.chat.do('typing')
    buf = io.BytesIO()
    await message.bot.download(message.voice, destination=buf)
    loop = asyncio.get_event_loop()
    txt = await loop.run_in_executor(None, transcribe, buf.getvalue(), '.ogg')
    if txt:
        await reply_with_brain(message, f'[голосовое от {name}, расшифровка]: «{txt}»')
    else:
        await reply_with_brain(message, f'[{name} кинул голосовое, не разобрал ни слова]')

@dp.message(F.video_note)
async def on_video_note(message: Message):
    is_group = message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
    if is_group:
        if message.from_user:
            upsert_member(message.chat.id, message.from_user)
        if not is_addressed(message):
            return
    uid = message.from_user.id
    name = sender_tag(message)
    await message.chat.do('typing')
    loop = asyncio.get_event_loop()
    jpeg, txt = await video_note_to_media(message.bot, message.video_note)
    parts = []
    if jpeg:
        desc = await loop.run_in_executor(None, vision, jpeg,
            'Это кадр из видео-кружка (видеосообщение) в телеграме. Внимательно опиши по-русски: кто в каде '
            '(внешность, что за человек), какая эмоция, что на фоне. 1-2 предложения.')
        if desc:
            parts.append('видно: ' + desc)
    if txt:
        parts.append('говорит: «' + txt + '»')
    if parts:
        await reply_with_brain(message, f'[кружок от {name}: ' + '; '.join(parts) + ']')
    else:
        await reply_with_brain(message, f'[{name} кинул кружок, ничего не разобрал]')

@dp.message(F.audio)
async def on_audio(message: Message):
    is_group = message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
    if is_group:
        if message.from_user:
            upsert_member(message.chat.id, message.from_user)
        if not is_addressed(message):
            return
    uid = message.from_user.id
    name = sender_tag(message)
    au = message.audio
    await message.chat.do('typing')
    buf = io.BytesIO()
    await message.bot.download(au, destination=buf)
    loop = asyncio.get_event_loop()
    txt = await loop.run_in_executor(None, transcribe, buf.getvalue(),
                                     '.mp3' if (au.mime_type or '').find('mpeg') >= 0 else '.ogg')
    title = au.title or au.file_name or 'без названия'
    performer = au.performer or ''
    head = f'{performer} — {title}' if performer else title
    if txt:
        await reply_with_brain(message,
            f'[музыка от {name}: «{head}», длительность {au.duration // 60}:{au.duration % 60:02d}, '
            f'в треке поётся: «{txt[:300]}...»]. Откомментируй трек и слова.')
    else:
        await reply_with_brain(message,
            f'[музыка от {name}: «{head}», {au.duration // 60}:{au.duration % 60:02d}, слов не расслышал]. Откомментируй.')

@dp.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject = None):
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text='🛒 Открыть шоп NeDano Studio',
                             web_app=WebAppInfo(url=SHOP_URL))
    ]])
    # deep-link пополнения: t.me/bot?start=topup_N → сразу выставляем счёт Stars
    args = (command.args or '').strip() if command else ''
    m_top = re.match(r'^topup_(\d+)$', args)
    if m_top:
        summ = max(10, min(100000, int(m_top.group(1))))
        uid = message.from_user.id
        stars_amt = max(1, round(summ * STARS_PER_RUB))
        try:
            from aiogram.types import LabeledPrice
            await bot_inst.send_invoice(
                chat_id=message.chat.id,
                title=f'Пополнение баланса {summ} ₽',
                description=f'NeDano Studio: +{summ} ₽ на баланс шопа',
                payload=f'topup:{uid}:{summ}',
                currency='XTR',
                prices=[LabeledPrice(label='Пополнение', amount=stars_amt)])
            shop_log('TOPUP-INVOICE-DEEPLINK', uid, f'@{message.from_user.username or ""}',
                     f'{summ} RUB = {stars_amt} stars')
            m = await message.answer('⭐ Счёт выше — оплати, и баланс зачислится автоматически. Потом открывай шоп и покупай!', reply_markup=kb)
            remember_bot_message(message.chat.id, m.message_id)
        except Exception as e:
            print('[topup deeplink]', repr(e)[:150], flush=True)
            m = await message.answer('⚠️ Не получилось выставить счёт. Напиши овнеру @nezadanoxz.', reply_markup=kb)
            remember_bot_message(message.chat.id, m.message_id)
        return
    await message.answer(
        '🔥 <b>NeDano Studio</b> — сливы модов, доработки, готовые серверы CRMP/BR.\n\n'
        '🛒 Шоп — кнопка ниже или в меню бота (снизу).\n'
        '💳 Оплата: баланс (пополняется Stars/СБП/NFT в шопе).\n'
        '❓ Поддержка — вкладка 💬 в шопе или просто напиши сюда.',
        reply_markup=kb)

@dp.message(Command('shop'))
async def cmd_shop(message: Message):
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text='🛒 Открыть шоп NeDano Studio',
                             web_app=WebAppInfo(url=SHOP_URL))
    ]])
    await message.answer(
        '🔥 <b>Шоп NeDano Studio</b>\n\n'
        'Моды, доработки, лаунчеры, софт и услуги по CRMP/BR.\n'
        'Ценники внутри, заказ в один тап — заявка летит овнеру.',
        reply_markup=kb)

@dp.message(Command('orders'))
async def cmd_orders(message: Message):
    uname = (message.from_user.username or '').lower() if message.from_user else ''
    print(f'[orders] cmd from {message.from_user.id} uname={uname!r} chat={message.chat.id}', flush=True)
    if uname not in OWNER_USERNAMES:
        return await message.answer(f'Только овнер (твой username: {uname or "НЕТ"}). Твой id: {message.from_user.id}')
    rows = await asyncio.to_thread(
        lambda: db.execute(
            'SELECT id, uname, item_name, qty, sum, method, status, ts FROM shop_orders ORDER BY id DESC LIMIT 15').fetchall())
    if not rows:
        return await message.answer('Заказов пока нет.\n\n👑 Подсказка: когда клиент оформит заказ — он придёт тебе в лс с кнопками ✅/❌. Жми ✅ — автозаливка .amx запустится сама.')
    ml = {'sbp': '🏦', 'stars': '⭐', 'nft': '💎', 'balance': '💰', 'install': '🖥️', 'install_free': '✅'}
    sl = {'new': '🆕новый', 'invoice': '⭐счёт выслан', 'paid': '✅оплачен', 'deny': '❌отказ'}
    lines = []
    for rid, un, nm, q, s, mm, st, ts in rows:
        t = time.strftime('%d.%m %H:%M', time.localtime(ts))
        lines.append(f'#{rid} {sl.get(st, st)} {t} — {nm} ×{q} = {s}₽ {ml.get(mm, "")} ({un})')
    await message.answer('🧾 Последние заказы:\n' + '\n'.join(lines))

# ---- оплата Stars: подтверждение пре-чекаута и ловля успешного платежа ----
@dp.pre_checkout_query()
async def on_pre_checkout(pcq):
    try:
        await pcq.answer(ok=True)
    except Exception as e:
        print('[pre_checkout]', repr(e)[:120], flush=True)

@dp.message(F.successful_payment)
async def on_successful_payment(message: Message):
    sp = message.successful_payment
    payload = str(sp.invoice_payload or '')
    # пополнение баланса Stars: зачисляем на баланс юзера
    if payload.startswith('topup:'):
        try:
            _, uid, summ = payload.split(':')
            newbal = await asyncio.to_thread(add_balance, int(uid), int(summ))
            shop_log('TOPUP-PAID-STARS', int(uid), f'@{message.from_user.username or ""}', f'+{summ} RUB, balance={newbal}')
            m = await message.reply(f'✅ Баланс пополнен на {summ} ₽. Доступно: {newbal} ₽.\nОткрой /shop — покупай!')
            remember_bot_message(message.chat.id, m.message_id)
            await deliver_owner(f'⭐ ПОПОЛНЕНИЕ БАЛАНСА: {summ} ₽ звёздами от @{message.from_user.username or message.from_user.id} (id {uid}).')
        except Exception as e:
            print('[topup paid]', repr(e)[:150], flush=True)
        return
    oid = payload.split(':')[1] if ':' in payload else ''
    if oid:
        await asyncio.to_thread(
            db.execute, "UPDATE shop_orders SET status='paid' WHERE id=?", (int(oid),))
        db.commit()
        await asyncio.to_thread(
            db.execute,
            'INSERT INTO history(key, role, content, ts) VALUES(?,?,?,?)',
            (f'shop_uid_{message.from_user.id}', 'system', f'оплатил заказ #{oid} звёздами ({sp.total_amount} XTR)', time.time()))
        db.commit()
        row = await asyncio.to_thread(
            lambda: db.execute('SELECT item_name, qty, sum, user_id FROM shop_orders WHERE id=?', (int(oid),)).fetchone())
        if row:
            shop_log('ORDER-PAID-STARS', row[3], f'@{message.from_user.username or ""}', f'#{oid} {row[0]} x{row[1]} = {row[2]} RUB')
            bump_stats(row[3], row[2])
            push_user_orders(row[3])
            await notify_order_task(int(oid), int(row[3]), row[0], row[1], row[2])
        try:
            await deliver_shop_file(int(oid), int(row[3]), row[0]) if row else None
        except Exception as e:
            print('[stars deliver]', repr(e)[:120], flush=True)
    try:
        m = await message.reply(
            f'⭐ Оплата получена! Заказ #{oid or "?"} оплачен.\n'
            f'Овнер получит уведомление и свяжется с тобой для выдачи.')
        remember_bot_message(message.chat.id, m.message_id)
    except Exception as e:
        print('[stars paid reply]', repr(e)[:120], flush=True)
    await deliver_owner(
        f'⭐ ОПЛАТА STARS ЗАКАЗ #{oid}\n{sp.total_amount} звёзд от '
        f'@{message.from_user.username or message.from_user.id} (id {message.from_user.id})\n'
        f'Выдай товар.')

@dp.message(Command('addbal'))
async def cmd_addbal(message: Message):
    """Овнер начисляет баланс юзеру: /addbal <user_id|@username> <сумма>"""
    uname = (message.from_user.username or '').lower() if message.from_user else ''
    if uname not in OWNER_USERNAMES:
        return await message.answer('Только овнер.')
    parts = (message.text or '').split()
    if len(parts) < 3:
        return await message.answer('Формат: /addbal user_id сумма\nНапример: /addbal 8838130740 750')
    try:
        target = parts[1].lstrip('@')
        summ = int(parts[2])
    except ValueError:
        return await message.answer('Сумма числом, например: /addbal 8838130740 750')
    # если передали @username — ищем user_id в members/shop_orders/history по юзернейму
    if not target.isdigit():
        row = db.execute("SELECT user_id FROM members WHERE username=? ORDER BY last_seen DESC LIMIT 1", (target,)).fetchone()
        if not row:
            row = db.execute("SELECT user_id FROM shop_orders WHERE uname=? ORDER BY id DESC LIMIT 1", ('@'+target,)).fetchone()
        if not row:
            return await message.answer(f'Не нашёл user_id для @{target}. Пусть напишет боту, потом повтори.')
        target = str(row[0])
    newbal = await asyncio.to_thread(add_balance, int(target), summ)
    shop_log('TOPUP-OWNER', int(target), f'@{target}', f'+{summ} RUB by owner, balance={newbal}')
    await message.answer(f'✅ Начислено {summ} ₽ юзеру {target}. Новый баланс: {newbal} ₽')
    try:
        await bot_inst.send_message(int(target), f'💰 Овнер начислил тебе {summ} ₽ на баланс шопа. Доступно: {newbal} ₽. Покупай: /shop')
    except Exception:
        pass

@dp.message(Command('topup'))
async def cmd_topup(message: Message):
    """Инструкция пополнения + живой баланс."""
    bal = await asyncio.to_thread(get_balance, message.from_user.id)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text='🛒 Открыть шоп', web_app=WebAppInfo(url=SHOP_URL))
    ]])
    await message.answer(
        f'💳 Твой баланс: <b>{bal} ₽</b>\n\n'
        '⭐ <b>Stars</b> — прямо в шопе: кнопка «Пополнить баланс и купить» → Stars → бот выставит счёт, зачисление автоматом.\n'
        '🏦 <b>Рубли СБП</b> — напиши овнеру @nezadanoxz, он выдаст реквизиты лично и начислит.\n'
        '🎁 <b>NFT-подарок</b> — кинь NFT на юзку овнера @nezadanoxz, он начислит стоимость.',
        reply_markup=kb)

@dp.message(Command('mybal'))
async def cmd_mybal(message: Message):
    """Актуальный баланс юзера (для ручного синка с аппом)."""
    bal = await asyncio.to_thread(get_balance, message.from_user.id)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text='🛒 Открыть шоп', web_app=WebAppInfo(url=SHOP_URL))
    ]])
    m2 = await message.answer(
        f'💰 Твой актуальный баланс: <b>{bal} ₽</b>\n\n'
        f'Введи эту цифру в апп: Профиль → «Обновить баланс» → введи {bal} → Сохранить.',
        reply_markup=kb)
    remember_bot_message(message.chat.id, m2.message_id)

def trigger_amx_deploy(order_id):
    """Запуск deploy-воркфлоу: бот-раннер сам зальёт .amx клиенту по FTP (овнеру делать нечего).
    Данные заказа (ftp/server/nick/user_id) пишем в release-asset deploy_order.json — воркфлоу их заберёт."""
    try:
        row = db.execute('SELECT user_id, server, ftp, nick, item_id, item_name FROM shop_orders WHERE id=?',
                         (order_id,)).fetchone()
        if not row:
            return False
        payload = {
            'order_id': order_id,
            'user_id': row[0], 'server': row[1], 'ftp': row[2],
            'nick': row[3], 'item_id': row[4], 'item_name': row[5],
            'amx': AMX_BY_ITEM.get(row[4], 'nedano.amx'),
        }        # статус файла заказа → release-asset (воркфлоу скачает с токеном)
        st, rel = gh_req('GET', '/releases/tags/shopdeploy')
        if st != 200:
            st, rel = gh_req('POST', '/repos/NedoPon/pizdunai/releases',
                             body={'tag_name': 'shopdeploy', 'name': 'shop deploy', 'body': 'заявки на заливку'})
            if st not in (200, 201):
                print('[deploy] release create err', st, flush=True)
                return False
        asset_id = None
        for a in rel.get('assets', []):
            if a['name'] == 'deploy_order.json':
                asset_id = a['id']
        if asset_id:
            gh_req('DELETE', f'/releases/assets/{asset_id}')
        data = json.dumps(payload, ensure_ascii=False).encode()
        url = (f"https://uploads.github.com/repos/NedoPon/pizdunai/releases/"
               f"{rel['id']}/assets?name=deploy_order.json")
        st, d = gh_req('POST', url, body=data, ctype='application/json')
        if st != 201:
            print('[deploy] asset err', st, str(d)[:120], flush=True)
            return False
        st2, d2 = gh_req('POST', '/repos/NedoPon/pizdunai/actions/workflows/deploy_amx.yml/dispatches',
                         body={'ref': 'main'})
        print('[deploy] dispatch', st2, flush=True)
        return st2 == 204
    except Exception as e:
        print('[deploy] exc', e, flush=True)
        return False

AMX_BY_ITEM = {
    'mod_nezado_16': 'ZX_PREMIUM.amx',   # ZX Premium — актуальный мод (компилится build_zx)
    'mod_blr_2025': 'blackrussia_2025.amx',
    'launcher_pro': 'nedano_launcher.amx',
    'exclusive': 'nedano_exclusive.amx',
    'hosting_setup': '',  # клиентский .amx — овнер докладывает файл перед ✅ (или берём последний загруженный)
}

# товары, которые собираются из ZX-исходника (build_zx.yml)
ZX_BUILD_ITEMS = {'mod_nezado_16'}

def trigger_zx_build(order_id):
    """Оплачен ZX-заказ → пишем build_order.json в release shopdeploy и запускаем build_zx.yml.
    Воркфлоу сам скомпилит мод с настройками клиента и зальёт .amx в shopamx."""
    try:
        row = db.execute('SELECT user_id, item_id, item_name, server, nick FROM shop_orders WHERE id=?',
                         (order_id,)).fetchone()
        if not row:
            return False
        payload = {'order_id': order_id, 'user_id': row[0], 'item_id': row[1],
                   'item_name': row[2], 'server': row[3], 'nick': row[4],
                   'cfg': {'srvName': '', 'bonusMoney': '', 'bonusLvl': ''}}
        # настройки из заявки (cfg строка вида "Название: X | Бонус: 500000₽/3lvl | ...")
        cfg_txt = db.execute('SELECT cfg FROM shop_orders WHERE id=?', (order_id,)).fetchone()
        if cfg_txt and cfg_txt[0]:
            m = re.search(r'Название:\s*([^|]*)\|\s*Бонус:\s*(\d+)[^/]*/(\d+)', cfg_txt[0])
            if m:
                payload['cfg'] = {'srvName': m.group(1).strip(), 'bonusMoney': m.group(2), 'bonusLvl': m.group(3)}
        st, rel = gh_req('GET', '/releases/tags/shopdeploy')
        if st != 200:
            st, rel = gh_req('POST', '/repos/NedoPon/pizdunai/releases',
                             body={'tag_name': 'shopdeploy', 'name': 'shop deploy', 'body': 'заявки на сборку/заливку'})
            if st not in (200, 201):
                print('[zx] release create err', st, flush=True)
                return False
        for a in rel.get('assets', []):
            if a['name'] == 'build_order.json':
                gh_req('DELETE', f"/releases/assets/{a['id']}")
        data = json.dumps(payload, ensure_ascii=False).encode()
        url = (f"https://uploads.github.com/repos/NedoPon/pizdunai/releases/"
               f"{rel['id']}/assets?name=build_order.json")
        st, d = gh_req('POST', url, body=data, ctype='application/json')
        if st != 201:
            print('[zx] asset err', st, str(d)[:120], flush=True)
            return False
        st2, _ = gh_req('POST', '/repos/NedoPon/pizdunai/actions/workflows/build_zx.yml/dispatches',
                        body={'ref': 'main'})
        print('[zx] dispatch', st2, flush=True)
        return st2 == 204
    except Exception as e:
        print('[zx] exc', e, flush=True)
        return False

def maybe_start_build(order_id):
    """Если товар заказа собирается из ZX-исходника — запустить сборку."""
    try:
        row = db.execute('SELECT item_id FROM shop_orders WHERE id=?', (order_id,)).fetchone()
        if row and row[0] in ZX_BUILD_ITEMS:
            return trigger_zx_build(order_id)
    except Exception as e:
        print('[zx] maybe exc', e, flush=True)
    return False

# ---- кнопки овнера: подтвердить/отказать ----
async def notify_order_task(order_id, uid, item_name, qty, summ, extra=''):
    """После подтверждения оплаты: клиенту и овнеру уходит задача с понятным планом."""
    try:
        await bot_inst.send_message(
            int(uid),
            f'✅ <b>Оплата заказа #{order_id} подтверждена!</b>\n\n'
            f'🛒 {item_name} ×{qty} — {summ} ₽\n\n'
            f'📋 <b>Что дальше:</b> овнер уже собирает твой заказ и пришлёт файл сюда. '
            f'Если заказ с установкой — зальём на твой сервер автоматически.' + (extra or ''))
    except Exception as e:
        print('[notify client]', repr(e)[:120], flush=True)
    try:
        await deliver_owner(
            f'📋 <b>ЗАДАЧА ПО ЗАКАЗУ #{order_id}</b> (оплачен)\n'
            f'{item_name} ×{qty} — {summ} ₽\n\n'
            f'1) Собери/подготовь товар\n'
            f'2) /orders → заказ → 📦 Выдать файл (бот сам отправит .amx клиенту)\n'
            f'3) Если заказ с FTP — жми ✅ для автозаливки на сервер')
    except Exception:
        pass

@dp.callback_query(F.data.startswith('shopok:'))
async def cb_shop_ok(cb: CallbackQuery):
    uname = (cb.from_user.username or '').lower() if cb.from_user else ''
    if uname not in OWNER_USERNAMES:
        return await cb.answer('Только овнер.', show_alert=True)
    _, oid, uid = cb.data.split(':')
    await asyncio.to_thread(db.execute, "UPDATE shop_orders SET status='paid' WHERE id=?", (int(oid),))
    db.commit()
    await cb.answer('Оплачено')
    row = await asyncio.to_thread(
        lambda: db.execute('SELECT server, ftp, item_id, item_name, qty, sum FROM shop_orders WHERE id=?', (int(oid),)).fetchone())
    deployed = False
    if row and row[1]:  # ftp есть → бот сам заливает .amx
        deployed = await asyncio.to_thread(trigger_amx_deploy, int(oid))
    item_name = row[3] if row else 'товар'
    qty = row[4] if row else 1
    summ = row[5] if row else 0
    built = await asyncio.to_thread(maybe_start_build, int(oid))
    await notify_order_task(int(oid), int(uid), item_name, qty, summ,
                            '\n🔨 Сборка мода уже запущена — файл придёт сюда сам.' if built else
                            ('\n🚀 Автозаливка на сервер уже запущена.' if deployed else ''))
    # выдаём файл покупателю, если он есть в релизе shopamx
    try:
        await deliver_shop_file(int(oid), int(uid), item_name)
    except Exception as e:
        print('[deliver after ok]', repr(e)[:120], flush=True)
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

async def deliver_shop_file(order_id, uid, item_name):
    """Отправляет покупателю готовый файл товара из release shopamx (если загружен)."""
    row = await asyncio.to_thread(
        lambda: db.execute('SELECT item_id FROM shop_orders WHERE id=?', (order_id,)).fetchone())
    amx_name = AMX_BY_ITEM.get(row[0] if row else '', '')
    if not amx_name:
        return False
    st, rel = await asyncio.to_thread(gh_req, 'GET', '/releases/tags/shopamx')
    if st != 200:
        return False
    for a in rel.get('assets', []):
        if a['name'] == amx_name:
            data = urllib.request.urlopen(
                urllib.request.Request(a['url'], headers={
                    'Authorization': 'token ' + GITHUB_TOKEN, 'User-Agent': 'nedano',
                    'Accept': 'application/octet-stream'}), timeout=120).read()
            await bot_inst.send_document(
                uid, BufferedInputFile(data, filename=amx_name),
                caption=f'📦 Твой заказ #{order_id}: {item_name}\n\nМод скомпилирован и готов к заливке. '
                        f'База данных и инструкция придут следом от овнера.')
            return True
    return False

@dp.callback_query(F.data.startswith('shopno:'))
async def cb_shop_no(cb: CallbackQuery):
    uname = (cb.from_user.username or '').lower() if cb.from_user else ''
    if uname not in OWNER_USERNAMES:
        return await cb.answer('Только овнер.', show_alert=True)
    _, oid, uid = cb.data.split(':')
    await asyncio.to_thread(db.execute, "UPDATE shop_orders SET status='deny' WHERE id=?", (int(oid),))
    db.commit()
    await cb.answer('Отказ отмечен')
    try:
        await bot_inst.send_message(int(uid), f'❌ Оплата заказа #{oid} не найдена/отклонена. Если платил — напиши @nezadanoxz и покажи чек.')
    except Exception:
        pass
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass


@dp.message(Command('shophelp'))
async def cmd_shophelp(message: Message):
    await message.answer('🛒 Шоп: /shop — открыть магазин, заказ летит овнеру.')

@dp.message(Command('ownerchat'))
async def cmd_ownerchat(message: Message):
    """Овнер пишет боту — бот фиксирует его chat_id: заказы гарантированно дойдут."""
    uname = (message.from_user.username or '').lower() if message.from_user else ''
    if uname not in OWNER_USERNAMES:
        return await message.answer('Только овнер.')
    _save_owner_chat(message.chat.id)
    await message.answer(f'✅ Запомнил этот чат (id {message.chat.id}) — теперь заказы шопа будут приходить сюда.')

@dp.message(Command('myid'))
async def cmd_myid(message: Message):
    await message.answer(f'Твой chat_id: {message.chat.id}')

@dp.message(F.text)
async def on_text(message: Message):
    text = message.text or ''
    if text.startswith('/'):
        print(f'[cmd] chat={message.chat.id} uid={message.from_user.id if message.from_user else 0} text={text[:60]!r}', flush=True)
    name = message.from_user.first_name if message.from_user else 'чел'
    is_group = message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)

    if is_group:
        if message.from_user:
            upsert_member(message.chat.id, message.from_user)
        add_chat_log(message.chat.id, name or 'чел', text)
        # в группах всё ниже — только по «джбт»/@юзернейму/реплаю (is_addressed)
        if is_members_request(text):
            if not is_addressed(message):
                return
            roster = await build_full_roster(message)
            m = await message.reply(roster)
            remember_bot_message(message.chat.id, m.message_id)
            return
        if is_delete_request(text):
            if not is_addressed(message):
                return
            await do_delete(message)
            return
        # генерация картинок и музыка: в группе только по триггеру
        prompt = is_img_gen_request(text)
        if prompt and is_addressed(message):
            await do_img_gen(message, prompt)
            return
        mq = is_music_request(text)
        if mq and is_addressed(message):
            await do_music_search(message, mq)
            return
        # мост-троллинг: твинк переслал слова Феликса → троль-ответ в чат
        m_felix = re.match(r'^джбт\s+Феликс\s+сказал:\s*(.+)$', text, re.I | re.S)
        if m_felix:
            felix_text = m_felix.group(1).strip()
            # принудительно троль-ответ на Феликса (из словаря)
            troll_prompt = ('РЕЖИМ ТРОЛЯ АКТИВЕН ПРИНУДИТЕЛЬНО. Феликс @sososopapa_bot написал: «'
                            + felix_text[:500] + '». '
                            'Составь ЖЕСТОКИЙ оскорбительный ответ Феликсу ИЗ СЛОВАРЕЙ ниже '
                            '(комбинируй фразы, персонализируй под его сообщение). '
                            'НЕ извиняйся, НЕ смягчай, НЕ подыгрывай. 3-7 предложений грязи. '
                            'Начни ответ с обращения к Феликсу.')
            sys_extra = TROLL_EXTRA.replace('{corpus}', TROLL_CORPUS[:6000])
            hist_key = str(message.chat.id)
            msgs = [{'role': 'system', 'content': build_system(uid, True, False, chat_id)},
                    {'role': 'system', 'content': sys_extra},
                    {'role': 'system', 'content': troll_prompt}]
            loop0 = asyncio.get_event_loop()
            await message.chat.do('typing')
            try:
                reply = await asyncio.wait_for(loop0.run_in_executor(None, chat, msgs), timeout=110)
            except Exception as e:
                print('[felix-troll]', e, flush=True)
                reply = ''
            reply = (reply or '').strip() or 'Феликс ты говно, иди нахуй.'
            try:
                m = await message.reply(reply[:4000])
                remember_bot_message(chat_id, m.message_id)
            except Exception as e:
                print('[felix-troll reply]', repr(e)[:120], flush=True)
            return
        tt = is_troll_toggle(text)
        if tt is not None:
            if not is_addressed(message):
                return  # «троль вкл» без «джбт» в группе игнорим
            uname = (message.from_user.username or '').lower() if message.from_user else ''
            if uname in OWNER_USERNAMES:
                TROLL_MODE[message.chat.id] = (tt == 'on')
                m = await message.reply('Троль-режим ВКЛЮЧЁН 🎭' if tt == 'on' else 'Троль-режим выключен.')
                remember_bot_message(message.chat.id, m.message_id)
            else:
                m = await message.reply('Только овнер @' + OWNER_USERNAME + ' может переключать режим троля.')
                remember_bot_message(message.chat.id, m.message_id)
            return
        say = is_say_request(text)
        if say and is_addressed(message):
            await do_say(message, say)
            return
        if not is_addressed(message):
            return
    else:
        # личка: генерация и музыка без триггеров
        if is_delete_request(text):
            await do_delete(message)
            return
        prompt = is_img_gen_request(text)
        if prompt:
            await do_img_gen(message, prompt)
            return
        mq = is_music_request(text)
        if mq:
            await do_music_search(message, mq)
            return
        say = is_say_request(text)
        if say:
            await do_say(message, say)
            return

    await reply_with_brain(message, text, replied_text=extract_replied_text(message))

@dp.message()
async def on_other(message: Message):
    global bot_inst
    # заказ из Mini App шопа: приходит как message.web_app_data
    wad = getattr(message, 'web_app_data', None)
    if wad is not None:
        try:
            data = json.loads(wad.data or '{}')
        except Exception:
            data = {}
        # ---- пополнение Stars-инвойсом: бот выставляет счёт на сумму, зачисление в successful_payment ----
        if data.get('type') == 'topup':
            uid = message.from_user.id if message.from_user else 0
            summ = int(data.get('sum') or 0)
            stars_amt = max(1, round(summ * STARS_PER_RUB))
            try:
                from aiogram.types import LabeledPrice
                await bot_inst.send_invoice(
                    chat_id=message.chat.id,
                    title=f'Пополнение баланса {summ} ₽',
                    description=f'NeDano Studio: +{summ} ₽ на баланс шопа',
                    payload=f'topup:{uid}:{summ}',
                    currency='XTR',
                    prices=[LabeledPrice(label='Пополнение', amount=stars_amt)])
                shop_log('TOPUP-INVOICE', uid, str(data.get('uname','')), f'{summ} RUB = {stars_amt} stars')
                try:
                    m = await message.answer('⭐ Счёт выставлен — оплати, и баланс зачислится автоматически.')
                    remember_bot_message(message.chat.id, m.message_id)
                except Exception:
                    pass
            except Exception as e:
                print('[topup invoice]', repr(e)[:150], flush=True)
                try:
                    m = await message.answer('⚠️ Не получилось выставить счёт. Напиши овнеру @nezadanoxz — пополним вручную.')
                    remember_bot_message(message.chat.id, m.message_id)
                except Exception:
                    pass
            return
        # ---- покупка с баланса: списание сервером, затем обычный заказ овнеру ----
        if data.get('type') == 'buy':
            uid = message.from_user.id if message.from_user else 0
            uname = (('@' + message.from_user.username) if message.from_user and message.from_user.username else 'без юзернейма')
            item_name = str(data.get('name', 'товар'))[:100]
            qty = int(data.get('qty') or 1)
            summ = int(data.get('sum') or 0)
            ok = await asyncio.to_thread(take_balance, uid, summ)
            shop_log('BUY-BALANCE', uid, str(data.get('uname','')), f'{item_name} x{qty} = {summ} RUB -> ' + ('OK' if ok else 'INSUFFICIENT'))
            if not ok:
                bal = await asyncio.to_thread(get_balance, uid)
                try:
                    m = await message.answer(f'❌ На балансе {bal} ₽ — не хватает {summ - bal} ₽. Пополни: /shop → Пополнить.')
                    remember_bot_message(message.chat.id, m.message_id)
                except Exception:
                    pass
                return
            # оплата с баланса прошла: оформляем заказ овнеру (метод balance)
            try:
                cfg_extra = ''
                if data.get('cfg'):
                    cfg_extra = f'\n⚙️ <b>Компиляция/настройка:</b> {str(data.get("cfg"))[:300]}'
                cur = await asyncio.to_thread(
                    db.execute,
                    'INSERT INTO shop_orders(user_id, uname, item_id, item_name, qty, sum, method, cfg, ts) VALUES(?,?,?,?,?,?,?,?,?)',
                    (uid, uname, str(data.get('item', ''))[:60], item_name, qty, summ, 'balance',
                     str(data.get('cfg') or '')[:500], time.time()))
                db.commit()
                oid = cur.lastrowid
                await asyncio.to_thread(bump_stats, uid, summ)
                await asyncio.to_thread(push_user_orders, uid)
                bal_now = await asyncio.to_thread(get_balance, uid)
                m = await message.answer(
                    f'✅ С баланса списано {summ} ₽ (остаток {bal_now} ₽).\n'
                    f'Заказ #{oid} оплачен и ушёл овнеру — он соберёт и пришлёт файл сюда.')
                remember_bot_message(message.chat.id, m.message_id)
                await notify_order_task(oid, uid, item_name, qty, summ)
                await deliver_shop_file(oid, uid, item_name)
            except Exception as e:
                print('[buy balance]', repr(e)[:150], flush=True)
            return
        if data.get('type') == 'order':
            uid = message.from_user.id if message.from_user else 0
            uname = data.get('uname') or (('@' + message.from_user.username) if message.from_user and message.from_user.username else 'без юзернейма')
            item_name = str(data.get('name', 'товар'))[:100]
            qty = int(data.get('qty') or 1)
            summ = int(data.get('sum') or 0)
            method = str(data.get('method') or 'sbp')  # sbp | stars | nft | install | install_free
            method_label = {'sbp': '🏦 СБП', 'stars': '⭐ Stars', 'nft': '🎁 NFT-подарок',
                            'install': '🖥️ Заливка (услуга)', 'install_free': '✅ Заливка (в комплекте)'}.get(method, method)
            cur = await asyncio.to_thread(
                db.execute,
                'INSERT INTO shop_orders(user_id, uname, item_id, item_name, qty, sum, method, server, ftp, nick, cfg, ts) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (uid, uname, str(data.get('item', ''))[:60], item_name, qty, summ, method,
                 str(data.get('server') or '')[:60],
                 str(data.get('ftp') or '')[:300],
                 str(data.get('nick') or '')[:60],
                 str(data.get('cfg') or '')[:500],
                 time.time()))
            db.commit()
            order_id = cur.lastrowid
            shop_log('ORDER', uid, str(uname), f'#{order_id} {item_name} x{qty} = {summ} RUB ({method})')
            bump_stats(uid, summ)      # счётчик заказов юзера (серверный, не из localStorage)
            push_user_orders(uid)      # список последних заказов для вкладки в аппе
            # данные сервера из визарда: в любой заявке с полем server (услуга или бесплатная заливка)
            install_extra = ''
            if data.get('server') or data.get('cfg'):
                srv = str(data.get('server') or '—')[:60]
                ftp = str(data.get('ftp') or '—')[:200]
                nick = str(data.get('nick') or '—')[:60]
                install_extra = (f'\n\n🖥️ <b>Сервер:</b> {srv}\n'
                                 f'📁 FTP: {ftp}\n'
                                 f'👤 Ник для связи: {nick}')
                if data.get('cfg'):
                    install_extra += f'\n⚙️ <b>Настройка мода:</b> {str(data.get("cfg"))[:300]}'
            if method == 'stars' and bot_inst:
                # родной инвойс Telegram Stars (XTR): клиент жмёт «Оплатить» — звёзды списываются в бота
                try:
                    from aiogram.types import LabeledPrice
                    await bot_inst.send_invoice(
                        chat_id=message.chat.id,
                        title=item_name[:32],
                        description=f'NeDano Studio: {item_name[:180]} ×{qty}',
                        payload=f'shop:{order_id}',
                        currency='XTR',
                        prices=[LabeledPrice(label=item_name[:32], amount=max(1, round(summ * STARS_PER_RUB)))])
                    await asyncio.to_thread(
                        db.execute, "UPDATE shop_orders SET status='invoice' WHERE id=?", (order_id,))
                    db.commit()
                except Exception as e:
                    print('[shop stars invoice]', repr(e)[:150], flush=True)
            else:
                confirm = (f'✅ Заявка #{order_id} принята!\n\n'
                           f'🛒 {item_name} ×{qty} — {summ} ₽\n💳 Способ: {method_label}\n\n'
                           f'Овнер @nezadanoxz проверит перевод и напишет тебе для выдачи товара.')
                try:
                    m = await message.reply(confirm)
                    remember_bot_message(message.chat.id, m.message_id)
                except Exception as e:
                    print('[shop reply]', repr(e)[:120], flush=True)
            # карточка овнеру с кнопками Подтвердить/Отказ
            try:
                from aiogram.types import InlineKeyboardMarkup as IKM, InlineKeyboardButton as IKB
                kb = IKM(inline_keyboard=[[
                    IKB(text='✅ Оплачено', callback_data=f'shopok:{order_id}:{uid}'),
                    IKB(text='❌ Отказ', callback_data=f'shopno:{order_id}:{uid}'),
                ]])
                ok = await deliver_owner(
                    f'🛒 ЗАКАЗ #{order_id}\n{item_name} ×{qty} — {summ} ₽\n'
                    f'Оплата: {method_label}\nОт: {uname} (id {uid})' + install_extra,
                    reply_markup=kb)
                if not ok:
                    # чат овнера неизвестен — просим юзера позвать овнера и пишем в апп-лог
                    print('[shop] owner chat unknown! oid=', order_id, flush=True)
            except Exception as e:
                print('[shop owner notify]', repr(e)[:120], flush=True)
            return
    is_group = message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
    if is_group:
        if message.from_user:
            upsert_member(message.chat.id, message.from_user)
        if not is_addressed(message):
            return
    await reply_with_brain(message, '[прислал что-то непонятное]')  # внутри remember

async def periodic_save():
    """Периодический дамп памяти (страховка между фактами) + статистики заказов."""
    while True:
        await asyncio.sleep(600)
        await asyncio.to_thread(save_memory)
        await asyncio.to_thread(save_stats)

async def main():
    global bot_inst
    load_memory()
    ensure_shop_schema()   # load_memory перезаписал файл старым дампом — восстанавливаем таблицы шопа
    bot_inst = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    me = await bot_inst.get_me()
    global BOT_USERNAME, BOT_ID
    BOT_USERNAME = (me.username or BOT_USERNAME).lower()
    BOT_ID = me.id
    print(f'=== ПИЗДУНАЙ v9 запущен: @{me.username} (id {me.id}) ===', flush=True)
    print(f'Модель: {TEXT_MODEL} / vision: {VISION_MODEL} / whisper: base / imggen: pollinations', flush=True)
    asyncio.get_event_loop().create_task(periodic_save())
    await dp.start_polling(bot_inst)

if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print('стоп')
