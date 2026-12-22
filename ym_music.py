# -*- coding: utf-8 -*-
"""
NeDano Music — Яндекс.Музыка для пиздуная.
Токен Плюс-аккаунта в config.json ('ym_token').
Поиск → список с стрелками (пагинация) → полная песня mp3 (не превью).
Публичные функции:
  ym_ready()                — есть ли токен
  ym_search(query, page)    → (tracks, total) tracks: [{id,kind,track,artist,dur,album,year,art}]
  ym_download(track_id, kind) → (bytes, 'mp3', meta{artist,track}) или (None, err, None)
"""
import io, json, os, re, sys

_state = {'client': None, 'err': None}

def _cfg():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config.json')
    try:
        cfg = json.load(open(p, encoding='utf-8'))
    except Exception:
        cfg = {}
    env_tok = os.environ.get('YM_TOKEN')
    if env_tok and not cfg.get('ym_token'):
        cfg['ym_token'] = env_tok
    return cfg

def ym_ready() -> bool:
    return bool(_cfg().get('ym_token'))

def _client():
    """Ленивая инициализация клиента. При ошибке — кеш ошибки."""
    if _state['client'] is not None or _state['err'] is not None:
        return _state['client']
    tok = _cfg().get('ym_token') or ''
    if not tok:
        _state['err'] = 'нет токена'
        return None
    try:
        from yandex_music import Client
        cl = Client(tok).init()
        me = cl.me  # проверка живости токена
        _state['client'] = cl
        return cl
    except Exception as e:
        _state['err'] = repr(e)[:200]
        print('[ym] init err', _state['err'], flush=True)
        return None

def ym_error() -> str:
    _client()
    return _state['err'] or ''

def _fmt_dur(ms):
    s = int((ms or 0) / 1000)
    return f'{s//60}:{s%60:02d}'

def ym_search(query: str, page: int = 0):
    """Поиск треков по YM. Возвращает (tracks, total)."""
    cl = _client()
    if not cl:
        return None, _state['err'] or 'клиент не готов'
    try:
        res = cl.search(query, type_='track', page=page, nocorrect=False)
        tr = res.tracks if res else None
        if tr is None:
            return [], 0
        out = []
        for t in (tr.results or [])[:10]:
            a = ', '.join(x.name for x in (t.artists or [])[:2]) or '?'
            al = (t.albums[0].title if t.albums else '') or ''
            yr = str(getattr(t.albums[0], 'year', '') or '') if t.albums else ''
            cover = ''
            try:
                cover = t.get_cover_url('200x200') or ''
            except Exception:
                pass
            out.append({
                'id': t.id, 'track': (t.title or '?')[:64],
                'artist': a[:64], 'album': al[:60], 'year': yr,
                'dur': _fmt_dur(t.duration_ms), 'ms': t.duration_ms or 0,
                'explicit': bool(getattr(t, 'explicit', False)),
                'art': cover,
            })
        return out, tr.total or len(out)
    except Exception as e:
        print('[ym] search err', repr(e)[:200], flush=True)
        return None, repr(e)[:200]

def ym_download(track_id, album_id=None):
    """Полный трек: скачивает mp3 с Плюс-аккаунта (макс битрейт)."""
    cl = _client()
    if not cl:
        return None, _state['err'] or 'клиент не готов', None
    try:
        tr = cl.tracks([str(track_id)])[0]
        dl = tr.get_download_info()
        best = None
        for d in dl:
            if d.codec == 'mp3' and not getattr(d, 'preview', False):
                if best is None or (d.bitrate_in_kbps or 0) > (best.bitrate_in_kbps or 0):
                    best = d
        if best is None and dl:
            best = dl[0]
        if best is None:
            return None, 'нет ссылок на скачивание', None
        data = best.download_bytes()
        meta = {'artist': ' — '.join(x.name for x in (tr.artists or [])[:1]) or '?',
                'track': tr.title or '?',
                'cover': tr.get_cover_url('400x400')}
        return data, 'ok', meta
    except Exception as e:
        print('[ym] dl err', repr(e)[:200], flush=True)
        return None, repr(e)[:200], None

if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    print('ready:', ym_ready())
    if ym_ready():
        ts, tot = ym_search('кино группа кровь на молу')
        print('total:', tot)
        for t in (ts or [])[:3]:
            print(' ', t['artist'], '—', t['track'], t['dur'])
