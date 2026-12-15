# -*- coding: utf-8 -*-
"""
Автозаливка .amx на сервер клиента (запускается GitHub Actions, не на ноутбуке овнера).
1) читает deploy_order.json из release shopdeploy (туда пишет бот при подтверждении оплаты)
2) скачивает готовый .amx из release shopamx
3) заливает по FTP в /gamemodes/
4) уведомляет клиента и овнера в Telegram
"""
import ftplib, json, os, sys, urllib.request

GH_TOKEN = os.environ.get('GH_TOKEN', '')
BOT_TOKEN = os.environ.get('BOT_TOKEN', '')
OWNER_CHAT_ID = os.environ.get('OWNER_CHAT_ID', '7982780883')
REPO = 'NedoPon/pizdunai'

def tg_send(chat_id, text):
    try:
        body = json.dumps({'chat_id': chat_id, 'text': text[:4000]}).encode()
        r = urllib.request.Request(f'https://api.telegram.org/bot{BOT_TOKEN}/sendMessage',
                                   data=body, method='POST',
                                   headers={'Content-Type': 'application/json'})
        urllib.request.urlopen(r, timeout=30)
    except Exception as e:
        print('[tg]', repr(e)[:150], flush=True)

def gh(path, method='GET', body=None, ctype='application/json', accept='application/vnd.github+json'):
    r = urllib.request.Request(path if path.startswith('http') else f'https://api.github.com{path}',
                               data=json.dumps(body).encode() if isinstance(body, dict) else (body or None),
                               method=method,
                               headers={'Authorization': 'token ' + GH_TOKEN, 'User-Agent': 'nedano',
                                        'Accept': accept, 'Content-Type': ctype})
    try:
        resp = urllib.request.urlopen(r, timeout=60)
        raw = resp.read()
        try: return resp.status, json.loads(raw.decode() or '{}')
        except Exception: return resp.status, raw
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read().decode() or '{}')
        except Exception: return e.code, {}

# 1. заказ
st, rel = gh(f'/repos/{REPO}/releases/tags/shopdeploy')
order = None
for a in rel.get('assets', []):
    if a['name'] == 'deploy_order.json':
        st2, raw = gh(a['url'], accept='application/octet-stream')
        order = json.loads(raw.decode())
print('[deploy] order:', order, flush=True)
if not order:
    tg_send(OWNER_CHAT_ID, '❌ Автозаливка: не нашёл deploy_order.json в релизе shopdeploy.')
    sys.exit(1)

ftp_raw = order.get('ftp', '')  # формат: "ftp://1.2.3.4 · login · password" или "host login password"
server = order.get('server', '')
amx_name = order.get('amx') or ''
user_id = order.get('user_id')
nick = order.get('nick', '')
item_name = order.get('item_name', 'мод')

# 2. .amx из release shopamx
if not amx_name:
    tg_send(OWNER_CHAT_ID, f"⚠️ Заказ #{order.get('order_id')}: для '{item_name}' нет сопоставления .amx. Залей файл вручную или добавь в AMX_BY_ITEM.")
    sys.exit(1)
st, rel2 = gh(f'/repos/{REPO}/releases/tags/shopamx')
amx_bytes = None
for a in rel2.get('assets', []):
    if a['name'] == amx_name:
        st2, raw = gh(a['url'], accept='application/octet-stream')
        amx_bytes = raw if st2 == 200 else None
if not amx_bytes:
    tg_send(OWNER_CHAT_ID, f"❌ Заказ #{order.get('order_id')}: файл {amx_name} не найден в release shopamx. Загрузи его в релиз и перезапусти.")
    sys.exit(1)
print('[deploy] amx downloaded:', len(amx_bytes), 'bytes', flush=True)

# 3. парсинг FTP-строки: поддерживаем "host login password", "ftp://host login password", "host:port login password"
parts = [p.strip() for p in ftp_raw.replace('ftp://', '').split() if p.strip()]
if len(parts) < 3:
    tg_send(OWNER_CHAT_ID, f"❌ Заказ #{order.get('order_id')}: не разобрал FTP-строку '{ftp_raw}'. Формат: host логин пароль")
    sys.exit(1)
host = parts[0].split(':')[0]
port = int(parts[0].split(':')[1]) if ':' in parts[0] else 21
login, pwd = parts[1], parts[2]

# 4. заливка: пробуем /gamemodes/, затем корень
def ftp_upload(host, port, login, pwd, fname, data):
    errors = []
    for target_dir in ('/gamemodes', '/gamemodes/', '/', ''):
        try:
            f = ftplib.FTP()
            f.connect(host, port, timeout=30)
            f.login(login, pwd)
            try: f.cwd(target_dir)
            except Exception: pass
            bio = __import__('io').BytesIO(data)
            f.storbinary('STOR ' + fname, bio)
            f.quit()
            return (target_dir or '/'), None
        except Exception as e:
            errors.append(f'{target_dir or "/"}: {repr(e)[:80]}')
    return None, errors

dst, err = ftp_upload(host, port, login, pwd, amx_name, amx_bytes)
if dst:
    print('[deploy] uploaded to', dst, flush=True)
    tg_send(user_id, f"✅ Готово! Файл мода {amx_name} залит на твой сервер ({server or host}) в папку {dst}.\n\n"
                     f"Если сервер запущен — сделай рестарт в панели хостинга (или попроси овнера). "
                     f"Прописать gamemode0 в server.cfg? Напиши овнеру @nezadanoxz.")
    tg_send(OWNER_CHAT_ID, f"✅ Автозаливка заказа #{order.get('order_id')} УСПЕХ: {amx_name} → {host}:{port}{dst} (клиент {nick or user_id} уведомлён).")
else:
    tg_send(OWNER_CHAT_ID, f"❌ Автозаливка заказа #{order.get('order_id')} ПРОВАЛ:\n" + "\n".join(err[:4]) +
            f"\nЗалей руками: файл {amx_name} в release shopamx, доступы в заказе.")
