# -*- coding: utf-8 -*-
"""
Автосборка ZX-мода: запускается GitHub Actions после подтверждения оплаты.
1) читает build_order.json из release shopdeploy (бот пишет при ✅/оплате балансом)
2. компилирует gamemodes/ZX_PREMIUM.pwn компилятором из zx_pkg/pawno
3) результат .amx заливает в release shopamx как ZX_PREMIUM.amx
4) уведомляет клиента и овнера
"""
import json, os, subprocess, sys, urllib.request, zipfile

GH_TOKEN = os.environ.get('GH_TOKEN', '')
BOT_TOKEN = os.environ.get('BOT_TOKEN', '')
OWNER_CHAT_ID = os.environ.get('OWNER_CHAT_ID', '7982780883')
REPO = 'NedoPon/pizdunai'

# 0. распаковка пакета компиляции (zx_pkg.zip лежит в корне репо) — всегда, поверх частичных файлов
if os.path.exists('zx_pkg.zip'):
    with zipfile.ZipFile('zx_pkg.zip') as z:
        z.extractall('.')
    print('[build_zx] zx_pkg unpacked', flush=True)
if not os.path.exists('zx_pkg/pawno/pawncc.exe') or not os.path.exists('zx_pkg/pawno/include/a_samp.inc'):
    print('[build_zx] NO zx_pkg.zip / pawncc / includes', flush=True)
    sys.exit(1)
os.chmod('zx_pkg/pawno/pawncc.exe', 0o755)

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
    if a['name'] == 'build_order.json':
        st2, raw = gh(a['url'], accept='application/octet-stream')
        order = json.loads(raw.decode())
print('[build_zx] order:', order, flush=True)
SELFTEST = os.environ.get('ZX_SELFTEST') == '1'
if not order and SELFTEST:
    order = {'order_id': 0, 'user_id': None, 'cfg': {}}
    print('[build_zx] SELFTEST mode: компилирую без заказа', flush=True)
if not order:
    tg_send(OWNER_CHAT_ID, '❌ Автосборка ZX: не нашёл build_order.json в релизе shopdeploy.')
    sys.exit(1)

user_id = order.get('user_id')
order_id = order.get('order_id')
cfg = order.get('cfg') or {}
# 2. настройка мода под клиента: название и стартовые бонусы в zx_server_settings.ini
ini_path = os.path.join('zx_pkg', 'scriptfiles', 'zx_server_settings.ini')
try:
    lines = open(ini_path, encoding='utf-8', errors='replace').read().splitlines()
    upd = {}
    if cfg.get('srvName'):
        upd['nameserver'] = cfg['srvName']
    if cfg.get('bonusMoney'):
        upd['money'] = cfg['bonusMoney']
    if cfg.get('bonusLvl'):
        upd['lvl'] = cfg['bonusLvl']
    out = []
    for ln in lines:
        k = ln.split('=')[0].strip().lower()
        if k in upd:
            out.append(f'{k} = {upd[k]}')
            upd.pop(k)
        else:
            out.append(ln)
    out += [f'{k} = {v}' for k, v in upd.items()]
    open(ini_path, 'w', encoding='utf-8').write('\n'.join(out) + '\n')
    print('[build_zx] server settings patched:', {k: v for k, v in cfg.items()}, flush=True)
except Exception as e:
    print('[build_zx] ini patch err', e, flush=True)

# 3. компиляция
exe = os.path.join('zx_pkg', 'pawno', 'pawncc.exe')
src_dir = os.path.join('zx_pkg', 'gamemodes')
cmd = [exe, 'ZX_PREMIUM.pwn', '-S4096', '-O1', '-v2', '-d2',
       '-i../include', '-oZX_PREMIUM.amx']
print('[build_zx] run:', ' '.join(cmd), flush=True)
p = subprocess.run(cmd, cwd=src_dir, capture_output=True, text=True, errors='replace')
print(p.stdout[-4000:], p.stderr[-2000:], flush=True)
amx_path = os.path.join(src_dir, 'ZX_PREMIUM.amx')
if not os.path.exists(amx_path):
    tg_send(OWNER_CHAT_ID, f'❌ Автосборка ZX заказа #{order_id}: компиляция провалилась.\n' + (p.stdout or p.stderr)[-1500:])
    sys.exit(1)
amx = open(amx_path, 'rb').read()
print('[build_zx] compiled:', len(amx), 'bytes', flush=True)
if SELFTEST:
    print('[build_zx] SELFTEST OK: .amx собран, без заливки и уведомлений', flush=True)
    sys.exit(0)

# 4. заливка .amx в release shopamx
st, rel2 = gh(f'/repos/{REPO}/releases/tags/shopamx')
if st != 200:
    tg_send(OWNER_CHAT_ID, '❌ Автосборка ZX: нет релиза shopamx в репо.')
    sys.exit(1)
for a in rel2.get('assets', []):
    if a['name'] == 'ZX_PREMIUM.amx':
        gh(f"/releases/assets/{a['id']}", method='DELETE')
url = f"https://uploads.github.com/repos/{REPO}/releases/{rel2['id']}/assets?name=ZX_PREMIUM.amx"
st, d = gh(url, method='POST', body=amx, ctype='application/octet-stream')
print('[build_zx] upload:', st, flush=True)
if st != 201:
    tg_send(OWNER_CHAT_ID, f'❌ Автосборка ZX: не залил .amx в shopamx ({st}).')
    sys.exit(1)

# 5. уведомления
tg_send(user_id, f'📦 Заказ #{order_id}: твой мод ZX PREMIUM скомпилирован и готов!\n'
                 f'Файл ZX_PREMIUM.amx отправлен тебе ботом отдельным сообщением.')
tg_send(OWNER_CHAT_ID, f'✅ Автосборка ZX заказа #{order_id} УСПЕШНА: ZX_PREMIUM.amx ({len(amx)} байт) в shopamx. Клиент уведомлён.')
