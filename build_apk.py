# -*- coding: utf-8 -*-
"""
NeDano Studio — облачная сборка лаунчера под заказ (GitHub Actions windows-latest).
Вход:  apk_order.json в release shopdeploy: {order_id, user_id, item_name, server_ip, server_port, server_name}
       ( пишет bot.py при заказе launcher_pro )
Работа:
  1) скачать BR-лаунчер-базу: release shopapk -> asset launcher_base.zip
     (декодированное дерево ldec + zx-утилиты; один раз залить руками)
  2) распаковать, применить патчи:
     - Settings.smali: API URL -> http://<ip>:<port>/ (сервер клиента)
     - strings.xml: app_name -> <server_name> (или NeDano Studio)
     - иконки/сплеш: вшитые бренд-ассеты NeDano Studio (apk_brand/)
     - versionCode = 1635 (фикс автообновления)
  3) apktool b -> zipalign -> apksigner (debug.keystore из секрета KS/JKS_BASE64)
  4) загрузить APK в release shopapk: nedano_launcher_<order>.apk
  5) уведомления в ТГ (BOT_TOKEN): клиенту — готово, овнеру — статус
Env: BOT_TOKEN, GH_TOKEN, OWNER_CHAT_ID, KS_BASE64, KS_PASS(optional, default android)
Selftest: env APK_SELFTEST=1 — сборка без заказа и без ТГ (проверка конвейера).
"""
import base64, io, json, os, re, shutil, ssl, subprocess, sys, time
import urllib.request, urllib.error

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
sys.stderr.reconfigure(encoding='utf-8', errors='replace')

GH = 'https://api.github.com/repos/NedoPon/pizdunai'
GH_UP = 'https://uploads.github.com/repos/NedoPon/pizdunai'
TOKEN = os.environ.get('GH_TOKEN') or ''
BOT_TOKEN = os.environ.get('BOT_TOKEN') or ''
OWNER_CHAT = os.environ.get('OWNER_CHAT_ID') or '7982780883'
SELFTEST = os.environ.get('APK_SELFTEST', '0') == '1'

WORK = r'C:\tmp_apkbuild' if os.name == 'nt' else '/tmp/apkbuild'
os.makedirs(WORK, exist_ok=True)

def gh_req(method, path, body=None, ctype='application/json', raw=False, retries=5):
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else (body if body else None)
    last = None
    for i in range(retries):
        r = urllib.request.Request(path if path.startswith('http') else GH + path,
            data=data, method=method, headers={'Authorization': 'token ' + TOKEN,
            'User-Agent': 'nedano', 'Content-Type': ctype,
            'Accept': 'application/vnd.github+json'})
        try:
            resp = urllib.request.urlopen(r, timeout=120)
            b = resp.read()
            return resp.status, (b if raw else json.loads(b.decode()))
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode('utf-8', 'replace')[:400]
        except Exception as e:
            last = e
            print('  gh retry', i + 1, repr(e)[:90], flush=True)
            time.sleep(5)
    return 0, str(last)

def tg(chat, text):
    if not BOT_TOKEN:
        return
    try:
        body = json.dumps({'chat_id': chat, 'text': text[:3800]}).encode()
        r = urllib.request.Request(f'https://api.telegram.org/bot{BOT_TOKEN}/sendMessage',
            data=body, headers={'Content-Type': 'application/json'})
        urllib.request.urlopen(r, timeout=30)
    except Exception as e:
        print('[tg]', repr(e)[:120], flush=True)

# ---------- вход: заказ ----------
order = None
st, rel = gh_req('GET', '/releases/tags/shopdeploy')
if st == 200:
    for a in rel.get('assets', []):
        if a['name'] == 'apk_order.json':
            st2, data = gh_req('GET', a['url'], raw=True, retries=1)
            # asset API нужен Accept: octet-stream
            if st2 == 200:
                try:
                    order = json.loads(data.decode())
                except Exception as e:
                    print('order parse err', repr(e)[:100], flush=True)
            else:
                r2 = urllib.request.Request(a['url'], headers={
                    'Authorization': 'token ' + TOKEN, 'User-Agent': 'nedano',
                    'Accept': 'application/octet-stream'})
                try:
                    order = json.loads(urllib.request.urlopen(r2, timeout=60).read().decode())
                except Exception as e:
                    print('order fetch err', repr(e)[:120], flush=True)

if SELFTEST:
    order = {'order_id': 0, 'user_id': 0, 'server_ip': '188.127.241.8',
             'server_port': 1249, 'server_name': 'NeDano Studio'}
    print('=== SELFTEST MODE (без заказа, без ТГ) ===', flush=True)

if not order:
    print('Нет apk_order.json — делать нечего (selftest off).', flush=True)
    sys.exit(0)

oid = order.get('order_id', 0)
ip = order.get('server_ip') or '188.127.241.8'
port = int(order.get('server_port') or 1249)
name = (order.get('server_name') or 'NeDano Studio').strip()[:30]
print(f'ЗАКАЗ #{oid}: сервер {ip}:{port} имя "{name}"', flush=True)

if not SELFTEST and BOT_TOKEN:
    tg(OWNER_CHAT, f'🔨 Сборка лаунчера по заказу #{oid} начата: {ip}:{port} «{name}»')

# ---------- база: launcher_base.zip из release shopapk ----------
base_zip = os.path.join(WORK, 'launcher_base.zip')
st, rel = gh_req('GET', '/releases/tags/shopapk')
base_asset = None
if st == 200:
    for a in rel.get('assets', []):
        if a['name'] == 'launcher_base.zip':
            base_asset = a
if not base_asset:
    msg = '❌ В release shopapk нет launcher_base.zip — залей базу (декод ldec).'
    print(msg, flush=True)
    if not SELFTEST:
        tg(OWNER_CHAT, msg)
    sys.exit(1)

def gh_download_asset(url, dest, timeout=900):
    """Asset API: первый хоп с токеном -> 302 на S3 (без токена, иначе цикл)."""
    r = urllib.request.Request(url, headers={
        'Authorization': 'token ' + TOKEN, 'User-Agent': 'nedano',
        'Accept': 'application/octet-stream'})
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    op = urllib.request.build_opener(NoRedirect)
    try:
        op.open(r, timeout=timeout)
        raise RuntimeError('expected 302, got direct body')
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 303, 307):
            raise
        loc = e.headers.get('Location')
    r2 = urllib.request.Request(loc, headers={'User-Agent': 'nedano',
        'Accept': 'application/octet-stream'})
    with open(dest, 'wb') as f:
        for chunk in iter(lambda: urllib.request.urlopen(r2, timeout=timeout).read(1 << 20), b''):
            f.write(chunk)

gh_download_asset(base_asset['url'], base_zip)
print('base downloaded:', os.path.getsize(base_zip), 'bytes', flush=True)

# ---------- распаковка ----------
dec = os.path.join(WORK, 'dec')
if os.path.isdir(dec):
    shutil.rmtree(dec)
with __import__('zipfile').ZipFile(base_zip) as z:
    z.extractall(WORK)
print('base unpacked', flush=True)

# ---------- AI-ассистент сборки (niceai, опционально) ----------
ai_note = ''
API_BASE = 'https://api.niceai.rest/v1'
API_KEY = os.environ.get('AI_API_KEY') or ''
if API_KEY:
    try:
        ctx = json.dumps(order, ensure_ascii=False)
        body = json.dumps({
            'model': 'glm-5.4', 'max_tokens': 200,
            'messages': [{'role': 'user', 'content':
                'Сборка лаунчера: сервер %s:%s, название "%s", заказ #%s. '
                'Сгенерируй ОДНУ короткую строчку описания для клиента (1 предложение, живым языком, по-русски, без кавычек): '
                'что он получит в АПК.' % (ip, port, name, oid)}]}).encode()
        req = urllib.request.Request(API_BASE + '/chat/completions', data=body,
            headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + API_KEY})
        d = json.loads(urllib.request.urlopen(req, timeout=40).read().decode())
        ai_note = (d.get('choices') or [{}])[0].get('message', {}).get('content', '').strip()[:200]
        print('AI note:', ai_note[:100], flush=True)
    except Exception as e:
        print('[ai]', repr(e)[:120], flush=True)

# ---------- ПАТЧИ ----------
# 1) Settings.smali — API URL на сервер клиента
set_p = None
for root, dn, fn in os.walk(dec):
    for f in fn:
        if f == 'Settings.smali' and 'bronline' in root and 'launcher' in root:
            set_p = os.path.join(root, f)
            break
if set_p:
    t = open(set_p, encoding='utf-8').read()
    api_url = f'http://{ip}:{port}/client/'
    n0 = t.count('api.')
    t = t.replace('https://api.blackrussia.online/client/', api_url)
    t = t.replace('https://api-black-russia.com/client/', api_url)
    t = t.replace('https://api-russia.com/client/', api_url)
    t = t.replace('https://api-backup111.blackrussia.online/client/', api_url)
    t = t.replace('https://pay.blackhub.team/', f'http://{ip}:{port}/')
    open(set_p, 'w', encoding='utf-8', newline='').write(t)
    print(f'Settings.smali patched -> {api_url} (refs {t.count(ip)})', flush=True)
else:
    print('!! Settings.smali не найден', flush=True)

# 2) strings.xml — имя приложения
str_p = os.path.join(dec, 'res', 'values', 'strings.xml')
if os.path.exists(str_p):
    t = open(str_p, encoding='utf-8', errors='replace').read()
    t = re.sub(r'(<string name="app_name">)[^<]*(</string>)',
               lambda m: m.group(1) + name + m.group(2), t, count=1)
    open(str_p, 'w', encoding='utf-8', newline='').write(t)
    print('app_name ->', name, flush=True)

# 3) бренд-ассеты: иконки + сплеш
brand = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'apk_brand')
mp = {'mdpi': 48, 'hdpi': 72, 'xhdpi': 96, 'xxhdpi': 144, 'xxxhdpi': 192}
cnt = 0
for dpi, size in mp.items():
    d = os.path.join(dec, 'res', f'mipmap-{dpi}')
    if not os.path.isdir(d):
        continue
    for src, dst in (
            (f'ic_launcher_{dpi}.png', 'ic_launcher.png'),
            (f'ic_launcher_round_{dpi}.png', 'ic_launcher_round.png'),
            (f'ic_ny_launcher_{dpi}.webp', 'ic_ny_launcher.webp'),
            (f'ic_ny_launcher_round_{dpi}.webp', 'ic_ny_launcher_round.webp'),
            (f'ic_ny_launcher_foreground_{dpi}.webp', 'ic_ny_launcher_foreground.webp')):
        s = os.path.join(brand, src)
        if os.path.exists(s):
            shutil.copy(s, os.path.join(d, dst))
            cnt += 1
    fgd = os.path.join(dec, 'res', f'mipmap-{dpi}', 'ic_launcher_foreground.png')
    if os.path.exists(os.path.join(brand, 'ic_launcher_foreground.png')):
        shutil.copy(os.path.join(brand, 'ic_launcher_foreground.png'), fgd)
        cnt += 1
nodpi = os.path.join(dec, 'res', 'drawable-nodpi')
for f in ('img_logo_br_big.png', 'img_logo_br_small.png'):
    if os.path.exists(os.path.join(brand, f)) and os.path.isdir(nodpi):
        shutil.copy(os.path.join(brand, f), os.path.join(nodpi, f))
        cnt += 1
print('brand assets copied:', cnt, flush=True)

# 4) versionCode (фикс автообновления)
mf_p = os.path.join(dec, 'AndroidManifest.xml')
if os.path.exists(mf_p):
    t = open(mf_p, encoding='utf-8', errors='replace').read()
    if 'android:versionCode' in t:
        t = re.sub(r'android:versionCode="\d+"', 'android:versionCode="1635"', t)
    else:
        t = t.replace('<manifest ', '<manifest android:versionCode="1635" ', 1)
    open(mf_p, 'w', encoding='utf-8', newline='').write(t)
    print('versionCode=1635', flush=True)

# ---------- СБОРКА ----------
JAVA = os.environ.get('JAVA_HOME')
java_exe = os.path.join(JAVA, 'bin', 'java.exe') if JAVA else 'java'
APKTOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'apktool.jar')
BT = os.environ.get('BUILD_TOOLS') or ''
unaligned = os.path.join(WORK, 'out_unaligned.apk')
aligned = os.path.join(WORK, 'out_aligned.apk')
signed = os.path.join(WORK, 'out_signed.apk')

log = open(os.path.join(WORK, 'build.log'), 'w', encoding='utf-8')
def run(cmd, tag):
    print('>>', tag, flush=True)
    p = subprocess.run(cmd, stdout=log, stderr=log)
    if p.returncode != 0:
        log.close()
        tail = open(os.path.join(WORK, 'build.log'), encoding='utf-8', errors='replace').read()[-2000:]
        print('FAIL', tag, tail[-600:], flush=True)
        if not SELFTEST:
            tg(OWNER_CHAT, f'❌ Сборка лаунчера #{oid} упала на «{tag}»:\n{tail[-800:]}')
        sys.exit(1)

run([java_exe, '-Xmx3g', '-jar', APKTOOL, 'b', '-f', '--use-aapt2', '-o', unaligned, dec], 'apktool b')
run([os.path.join(BT, 'zipalign.exe'), '-f', '-p', '4', unaligned, aligned], 'zipalign')

# keystore из секрета
ks_path = os.path.join(WORK, 'nedano.jks')
ks_b64 = os.environ.get('KS_BASE64') or ''
if ks_b64:
    open(ks_path, 'wb').write(base64.b64decode(ks_b64))
else:
    ks_path = os.path.join(os.path.expanduser('~'), '.android', 'debug.keystore')
ks_pass = os.environ.get('KS_PASS') or 'android'
run([java_exe, '-cp', os.path.join(BT, 'lib', 'apksigner.jar'), 'com.android.apksigner.ApkSignerTool',
     'sign', '--ks', ks_path, '--ks-pass', 'pass:' + ks_pass,
     '--ks-key-alias', 'androiddebugkey', '--out', signed, aligned], 'apksigner')
log.close()

print('SIGNED OK:', os.path.getsize(signed), 'bytes', flush=True)

# ---------- выкладка ----------
apk_name = f'nedano_launcher_{oid or "selftest"}.apk'
data = open(signed, 'rb').read()
if len(data) > 190 * 1024 * 1024:
    print('APK > 190MB — asset limit 2GB, ок', flush=True)
url = f'{GH_UP}/releases/{rel["id"]}/assets?name={apk_name}'
st, d = gh_req('POST', url, body=data, ctype='application/octet-stream')
print('upload', st, flush=True)

if st != 201:
    print('upload FAIL', str(d)[:300], flush=True)
    if not SELFTEST:
        tg(OWNER_CHAT, f'❌ Сборка #{oid}: аплоад APK не прошёл ({st}).')
    sys.exit(1)

print('=== APK UPLOADED:', apk_name, flush=True)
if not SELFTEST:
    if order.get('user_id'):
        cap = ('✅ Лаунчер собран под твой сервер!\n'
               f'🖥 {name} — {ip}:{port}\n'
               f'📦 {apk_name} — ставь как обычное приложение и играй.\n')
        if ai_note:
            cap += '\n' + ai_note
        tg(order['user_id'], cap)
    tg(OWNER_CHAT, f'✅ Лаунчер #{oid} готов и отправлен клиенту: {apk_name}')
print('DONE', flush=True)
