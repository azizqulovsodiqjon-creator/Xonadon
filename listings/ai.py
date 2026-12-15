"""
AI helpers for Jizzax-Joy.

Four features, all optional (the site works with no AI key at all):

1. price_estimate  - when the seller has added photos, a model that can see
                     pictures looks at them and suggests a range (rough, and
                     labelled so). Without photos, or when no such model
                     answers, the range is computed from comparable listings
                     on the site and the AI only explains it. The seller is
                     free to ignore either.
2. describe        - writes the listing description from the form fields.
3. assistant       - buyers type what they want in plain words; the AI turns
                     it into filters and the server finds matching listings.
4. moderation      - every new/edited listing is checked in the background
                     (AI check + simple rules); suspicious ones show up in
                     the admin panel's "AI tekshiruv" tab. Nothing is deleted
                     automatically.

Any service with an OpenAI-compatible API works, including free ones
(Groq, Google Gemini, OpenRouter). Up to three are tried in order, so when
a free service runs out of its allowance the next one answers instead.

Settings (environment):
    AI_API_KEY             first service. Its kind is recognised from the key
                           (gsk_... Groq, AIza... Gemini, sk-or-... OpenRouter)
                           or set it with AI_PROVIDER=groq|gemini|openrouter|openai
    AI_MODEL, AI_BASE_URL  optional overrides for the first service
    AI_VISION_MODEL, AI2_VISION_MODEL, OPENAI_VISION_MODEL
                           the model that looks at photos, when the usual one cannot
    AI2_API_KEY, AI2_PROVIDER, AI2_MODEL, AI2_BASE_URL
                           optional second (backup) service
    OPENAI_API_KEY, OPENAI_TEXT_MODEL, OPENAI_BASE_URL
                           the original settings; still work and are tried last
    AI_LIMIT_DESCRIBE / AI_LIMIT_CHAT / AI_LIMIT_PRICE
                           per user (or per IP) per day

`python manage.py ai_check` shows which services are connected and whether
their models answer.
"""
import hashlib
import json
import os
import re
import sys
import threading
import urllib.error
import urllib.request

from django.core.cache import cache
from django.db import close_old_connections
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAdminUser
from rest_framework.response import Response

from .models import Listing

DISTRICTS = [
    'Jizzax shahri', 'Arnasoy tumani', 'Baxmal tumani', "Do'stlik tumani", 'Forish tumani',
    "G'allaorol tumani", "Mirzacho'l tumani", 'Paxtakor tumani', 'Sh. Rashidov tumani',
    'Yangiobod tumani', 'Zafarobod tumani', 'Zarbdor tumani', 'Zomin tumani',
]
TYPE_KEYS = {'kvartira': 'Kvartira', 'hovli': 'Hovli/dacha', 'tijorat': 'Tijorat binolari', 'yer': 'Yer'}
DEALS = ('sotuv', 'ijara', 'kunlik')
LANG_NAMES = {'uz': 'Uzbek (Latin script)', 'ru': 'Russian', 'en': 'English'}
DEFAULT_LIMITS = {'describe': 20, 'chat': 60, 'price': 60}

NOT_CONFIGURED = "AI hozircha ulanmagan."


class AIError(Exception):
    status = None  # HTTP status of the failed call, when there was one


# ------------------------------------------------------------------ AI services
PRESETS = {
    # tokens_x: Gemini counts its hidden "thinking" against max_tokens, so it gets more room.
    'gemini': {'base': 'https://generativelanguage.googleapis.com/v1beta/openai', 'model': 'gemini-2.5-flash-lite',
               'extra': {'reasoning_effort': 'none'}, 'tokens_x': 4},
    # gpt-oss "thinks" before it answers and the thinking is counted too: keep it short, leave room.
    'groq': {'base': 'https://api.groq.com/openai/v1', 'model': 'openai/gpt-oss-120b',
             'extra': {'reasoning_effort': 'low'}, 'tokens_x': 4},
    'openrouter': {'base': 'https://openrouter.ai/api/v1', 'model': 'meta-llama/llama-3.3-70b-instruct:free'},
    'openai': {'base': 'https://api.openai.com/v1', 'model': 'gpt-4o-mini'},
}


def _guess_provider(key):
    if key.startswith('gsk_'):
        return 'groq'
    if key.startswith('AIza'):
        return 'gemini'
    if key.startswith('sk-or-'):
        return 'openrouter'
    return 'openai'


def providers():
    """The connected AI services, in the order they are tried."""
    out = []
    for prefix in ('AI', 'AI2'):
        key = os.environ.get(f'{prefix}_API_KEY', '').strip()
        if not key:
            continue
        name = os.environ.get(f'{prefix}_PROVIDER', '').strip().lower() or _guess_provider(key)
        preset = PRESETS.get(name, PRESETS['openai'])
        out.append({'name': name, 'slot': prefix, 'key': key,
                    'base': (os.environ.get(f'{prefix}_BASE_URL', '').strip() or preset['base']).rstrip('/'),
                    'model': os.environ.get(f'{prefix}_MODEL', '').strip() or preset['model'],
                    'extra': dict(preset.get('extra') or {}), 'tokens_x': preset.get('tokens_x', 1)})
    key = os.environ.get('OPENAI_API_KEY', '').strip()
    if key:
        out.append({'name': 'openai', 'slot': 'OPENAI', 'key': key,
                    'base': (os.environ.get('OPENAI_BASE_URL', '').strip() or PRESETS['openai']['base']).rstrip('/'),
                    'model': os.environ.get('OPENAI_TEXT_MODEL', '').strip() or PRESETS['openai']['model'],
                    'extra': {}, 'tokens_x': 1})
    return out


def api_key():
    found = providers()
    return found[0]['key'] if found else ''


def configured():
    return bool(providers())


def _is_openai(provider):
    return 'api.openai.com' in provider['base']


# Some services (Groq, behind Cloudflare) refuse Python's default "Python-urllib" client name
# with "403 error code: 1010" before the key is even looked at, so every request names itself.
USER_AGENT = 'site-ai-client/1.0'


def _send(req, timeout, provider):
    req.add_header('Authorization', f"Bearer {provider['key']}")
    req.add_header('User-Agent', USER_AGENT)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode('utf-8', 'replace')[:500]
        err = AIError(f"{provider['name']} HTTP {exc.code}: {body}")
        err.status = exc.code
        raise err from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise AIError(f"{provider['name']} unreachable: {exc}") from exc


def _first_provider():
    found = providers()
    if not found:
        raise AIError(NOT_CONFIGURED)
    return found[0]


def post_json(path, payload, timeout=60, provider=None):
    provider = provider or _first_provider()
    req = urllib.request.Request(f"{provider['base']}{path}", data=json.dumps(payload).encode('utf-8'),
                                 headers={'Content-Type': 'application/json'}, method='POST')
    return _send(req, timeout, provider)


def get_json(path, timeout=30, provider=None):
    provider = provider or _first_provider()
    return _send(urllib.request.Request(f"{provider['base']}{path}", method='GET'), timeout, provider)


def _strip_fence(text):
    """Some models wrap JSON in ```json ... ``` even when asked not to."""
    t = (text or '').strip()
    if t.startswith('```'):
        t = re.sub(r'^```[a-zA-Z]*\s*', '', t)
        t = re.sub(r'\s*```$', '', t)
    return t.strip()


def _rest_key(provider):
    return 'ai:rest:' + hashlib.sha1(f"{provider['base']}|{provider['key']}".encode('utf-8')).hexdigest()[:16]


def _complete(provider, messages, json_mode, max_tokens, temperature):
    plain = {'model': provider['model'], 'messages': messages, 'temperature': temperature, 'max_tokens': max_tokens}
    payload = dict(plain, **provider.get('extra') or {})
    if json_mode:
        payload['response_format'] = {'type': 'json_object'}
    try:
        data = post_json('/chat/completions', payload, provider=provider)
    except AIError as exc:
        # A model that does not know one of the optional fields answers 400: ask again without them.
        if exc.status != 400 or payload == plain:
            raise
        data = post_json('/chat/completions', plain, provider=provider)
    try:
        text = (data['choices'][0]['message']['content'] or '').strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise AIError(f"{provider['name']}: unexpected answer") from exc
    return _strip_fence(text) if json_mode else text


def ask(provider, messages, json_mode=False, max_tokens=500, temperature=0.3):
    """One question to one service. Raises AIError."""
    budget = max_tokens * provider.get('tokens_x', 1)
    text = _complete(provider, messages, json_mode, budget, temperature)
    if not text:
        # A "thinking" model can spend the whole allowance before it writes a word: give it more, once.
        text = _complete(provider, messages, json_mode, max(1500, budget * 4), temperature)
    if not text:
        raise AIError(f"{provider['name']}: empty answer")
    return text


# The model of each service that can look at pictures, where the usual one cannot
# (None: the service has no free one - set <slot>_VISION_MODEL to use it for photos).
VISION_MODELS = {'groq': 'qwen/qwen3.8-27b', 'openrouter': None}  # groq: the same one the importer checks photos with
PHOTO_ESTIMATE_TOKENS = 450  # Groq's free tier allows 1000 output tokens a minute for this model
PHOTO_ESTIMATE_MAX = 3  # the picture model on Groq takes no more than three

# Which model names to prefer when a service's configured model is gone (first match wins).
PREFER_MODELS = {
    'gemini': ['flash-lite', 'flash'],
    'groq': ['gpt-oss-120b', 'llama-3.3-70b', '70b', 'gpt-oss-20b', 'qwen', 'llama'],
    'openrouter': [':free'],
    'openai': ['gpt-4o-mini', 'mini'],
}
NOT_CHAT_MODELS = ('embed', 'whisper', 'tts', 'audio', 'image', 'guard', 'live', 'imagen', 'veo', 'aqa', 'orpheus', 'speech')


def model_ids(provider):
    """Chat models the key can use, best guesses first."""
    data = get_json('/models', provider=provider)
    ids = [str(m.get('id', '')).replace('models/', '') for m in (data.get('data') or []) if isinstance(m, dict)]
    ids = [i for i in ids if i and not any(x in i.lower() for x in NOT_CHAT_MODELS)]
    first = []
    for word in PREFER_MODELS.get(provider['name'], []):
        first += [i for i in ids if word in i.lower() and i not in first]
    return first + [i for i in ids if i not in first]


def _model_key(provider):
    return 'ai:model:' + hashlib.sha1(f"{provider['base']}|{provider['key']}|{provider['model']}".encode('utf-8')).hexdigest()[:16]


def _ask_other_model(provider, messages, **kw):
    """The configured model no longer exists: find one that answers and remember it for a day."""
    last = AIError(f"{provider['name']}: no usable model")
    for model in model_ids(provider)[:5]:
        if model == provider['model']:
            continue
        try:
            text = ask(dict(provider, model=model), messages, **kw)
        except AIError as exc:
            last = exc
            continue
        cache.set(_model_key(provider), model, 60 * 60 * 24)
        print(f"[ai] {provider['name']}: model {provider['model']} is gone, using {model}")
        return text
    raise last


def chat(messages, json_mode=False, max_tokens=500, temperature=0.3):
    """Asks the connected services in order and returns the first answer."""
    last = AIError(NOT_CONFIGURED)
    for provider in providers():
        if cache.get(_rest_key(provider)):
            last = AIError(f"{provider['name']}: resting after a limit or key error")
            continue
        kw = {'json_mode': json_mode, 'max_tokens': max_tokens, 'temperature': temperature}
        remembered = cache.get(_model_key(provider))
        try:
            try:
                return ask(dict(provider, model=remembered) if remembered else provider, messages, **kw)
            except AIError as exc:
                if exc.status != 404:
                    raise
                cache.delete(_model_key(provider))
                return _ask_other_model(provider, messages, **kw)
        except AIError as exc:
            last = exc
            print(f"[ai] {provider['name']} ({provider['model']}): {exc}")
            if exc.status == 429:
                cache.set(_rest_key(provider), 1, 60)       # out of allowance: skip it for a minute
            elif exc.status in (401, 403):
                cache.set(_rest_key(provider), 1, 600)      # bad or blocked key
    raise last


# ------------------------------------------------------------------ shared helpers
def _views():
    from . import views  # imported lazily: views is big and imports this app's models
    return views


def _lang(value):
    v = str(value or 'uz').lower()[:2]
    return v if v in LANG_NAMES else 'uz'


def _take_quota(request, kind, profile=None):
    """True if this user/IP may make one more `kind` request today."""
    limit = int(os.environ.get(f'AI_LIMIT_{kind.upper()}', DEFAULT_LIMITS[kind]))
    who = f'p{profile.id}' if profile else 'ip' + (request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
                                                    or request.META.get('REMOTE_ADDR', ''))
    key = f'ai:{kind}:{who}:{timezone.now().date().isoformat()}'
    used = cache.get(key, 0)
    if used >= limit:
        return False
    cache.set(key, used + 1, 60 * 60 * 26)
    return True


def _limit_response():
    return Response({'ok': False, 'error': "Bugungi AI limiti tugadi. Ertaga qayta urinib ko'ring."}, status=429)


def _numbers(text):
    return {round(float(n.replace(',', '.'))) for n in re.findall(r'\d+(?:[.,]\d+)?', str(text or ''))}


def grounded(text, allowed_text):
    """AI text may only contain numbers that appear in its input (or tiny ones like 1-3)."""
    allowed = _numbers(allowed_text) | {0, 1, 2, 3}
    return all(n in allowed for n in _numbers(text))


def parse_price(raw):
    """'45 000', '45000$', '45.000' -> 45000.0; ranges and junk -> None."""
    s = str(raw or '').strip()
    if not s or '-' in s.strip('-') or '–' in s:
        return None
    digits = re.sub(r'[^\d]', '', s)
    if not digits:
        return None
    value = float(digits)
    return value if value > 0 else None


def _to_usd(value, currency, rate):
    return value / rate if currency == 'uzs' else value


def _round_nice(value, currency):
    if currency == 'uzs':
        step = 1_000_000 if value >= 50_000_000 else 100_000 if value >= 2_000_000 else 10_000
    else:
        step = 1000 if value >= 50_000 else 100 if value >= 2000 else 10
    return int(round(value / step) * step)


def _quantile(sorted_vals, q):
    if not sorted_vals:
        return None
    pos = (len(sorted_vals) - 1) * q
    lo, hi = int(pos), min(int(pos) + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _drop_outliers(values):
    vals = sorted(values)
    if len(vals) < 5:
        return vals
    q1, q3 = _quantile(vals, 0.25), _quantile(vals, 0.75)
    iqr = q3 - q1
    return [v for v in vals if q1 - 1.5 * iqr <= v <= q3 + 1.5 * iqr]


# ------------------------------------------------------------------ status
@api_view(['GET'])
@permission_classes([AllowAny])
def ai_status(request):
    on = configured()
    return Response({'ok': True, 'configured': on,
                     'features': {'describe': on, 'assistant': on, 'price': True, 'priceExplain': on}})


# ------------------------------------------------------------------ 1. price estimate
def estimate_price(deal, type_key, rooms=None, area=0, district='', repair='', condition='', currency='ye', exclude_id=None):
    """Market range from comparable listings on the site. Returns a dict; `enough` is False
    when there are fewer than 3 comparable listings (then no number is given)."""
    rate = _views()._usd_uzs_rate()
    qs = Listing.objects.filter(deal=deal, type_key=type_key, is_wanted=False)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    comps = []
    for l in qs.only('id', 'title', 'price', 'currency', 'area', 'rooms', 'district', 'repair', 'condition', 'sold'):
        p = parse_price(l.price)
        if p is None:
            continue
        comps.append({'l': l, 'usd': _to_usd(p, l.currency, rate)})

    per_m2 = deal == 'sotuv' and (area or 0) > 0

    def value(c):
        if per_m2:
            return c['usd'] / c['l'].area if c['l'].area else None
        return c['usd']

    def near_rooms(c, spread):
        return rooms is None or c['l'].rooms is None or abs(c['l'].rooms - rooms) <= spread

    def near_area(c):
        return not area or not c['l'].area or 0.6 <= c['l'].area / area <= 1.6

    levels = [
        ('district', lambda c: c['l'].district == district and near_rooms(c, 1) and near_area(c)),
        ('region_similar', lambda c: near_rooms(c, 1) and near_area(c)),
        ('region_type', lambda c: True),
    ]
    chosen, level = [], None
    for name, test in levels:
        pool = [c for c in comps if test(c) and value(c)]
        vals = _drop_outliers([value(c) for c in pool])
        if len(vals) >= 3:
            chosen, level = [c for c in pool if value(c) in vals], name
            break
    if not chosen:
        return {'enough': False, 'count': len([c for c in comps if value(c)])}

    # Closer matches count more: same repair/condition get double weight in the median.
    weighted = []
    for c in chosen:
        times = 1 + int(bool(repair) and c['l'].repair == repair) + int(bool(condition) and c['l'].condition == condition)
        weighted += [value(c)] * times
    weighted.sort()
    mid, low, high = _quantile(weighted, 0.5), _quantile(weighted, 0.25), _quantile(weighted, 0.75)
    mult = area if per_m2 else 1
    out_cur = 'uzs' if currency == 'uzs' else 'ye'
    conv = (lambda v: v * rate) if out_cur == 'uzs' else (lambda v: v)
    n = len(chosen)
    confidence = 'high' if n >= 8 and level == 'district' else 'medium' if n >= 4 and level != 'region_type' else 'low'
    return {
        'enough': True,
        'count': n,
        'level': level,
        'confidence': confidence,
        'currency': out_cur,
        'low': _round_nice(conv(low * mult), out_cur),
        'mid': _round_nice(conv(mid * mult), out_cur),
        'high': _round_nice(conv(high * mult), out_cur),
        'perM2': _round_nice(conv(mid), out_cur) if per_m2 else None,
        'comparables': [{'id': c['l'].id, 'title': c['l'].title, 'price': c['l'].price, 'currency': c['l'].currency,
                         'area': c['l'].area, 'rooms': c['l'].rooms, 'district': c['l'].district, 'sold': c['l'].sold}
                        for c in sorted(chosen, key=lambda c: abs(value(c) - mid))[:5]],
    }


def _price_explanation(est, facts, lang):
    level_words = {'district': 'same district, similar size', 'region_similar': 'whole region, similar size',
                   'region_type': 'whole region, same property type'}
    payload = {**facts, 'comparable_listings': est['count'], 'match': level_words[est['level']],
               'range_low': est['low'], 'typical': est['mid'], 'range_high': est['high'],
               'currency': "so'm" if est['currency'] == 'uzs' else 'y.e. (USD)', 'confidence': est['confidence']}
    if est.get('perM2'):
        payload['typical_price_per_m2'] = est['perM2']
    text = chat([
        {'role': 'system', 'content': f"You help a real-estate seller in Jizzax, Uzbekistan. Answer in {LANG_NAMES[lang]}, "
                                      "2-3 short sentences, plain text. Use ONLY the numbers in the JSON. Say the range comes from "
                                      "similar listings on the site, and that the seller decides the final price."},
        {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
    ], max_tokens=220)
    return text if text and grounded(text, json.dumps(payload)) else None


def _photo_data_urls(image_ids, listing_id):
    """The first few of the seller's photos, shrunk so the request stays small."""
    import io
    from .models import ListingImage
    v = _views()
    try:
        ids = [int(i) for i in (image_ids or [])][:PHOTO_ESTIMATE_MAX]
    except (TypeError, ValueError):
        ids = []
    rows = list(ListingImage.objects.filter(pk__in=ids, listing__isnull=True).values_list('image', flat=True))
    if len(rows) < PHOTO_ESTIMATE_MAX and listing_id:
        try:
            rows += list(ListingImage.objects.filter(listing_id=int(listing_id)).order_by('id')
                         .values_list('image', flat=True)[:PHOTO_ESTIMATE_MAX - len(rows)])
        except (TypeError, ValueError):
            pass
    out = []
    for uri in rows:
        raw = v._data_uri_bytes(uri)[1]
        if not raw:
            continue
        try:
            out.append(v._compress_to_data_url(io.BytesIO(raw), max_dim=768, quality=70))
        except Exception as exc:
            print(f'[ai.price_estimate] photo skipped: {exc}')
    return out


def _vision_providers():
    """The connected services with the model that can look at pictures."""
    out = []
    for p in providers():
        model = os.environ.get(f"{p['slot']}_VISION_MODEL", '').strip() or VISION_MODELS.get(p['name'], p['model'])
        if model:
            # picture models answer directly: no hidden thinking to leave extra room for
            out.append(dict(p, model=model, tokens_x=1, extra={}))
    return out


PRICE_BOUNDS_USD = {'sotuv': (300, 5_000_000), 'ijara': (10, 20_000), 'kunlik': (2, 2_000)}


def estimate_from_photos(photos, facts, deal, currency, lang, market=None, why=None):
    """A rough range from what the photos show. Returns a dict, or None when no service that
    can see pictures gave a usable answer (`why` then collects one short reason per service)."""
    why = why if why is not None else []
    what = {'sotuv': 'the total sale price', 'ijara': 'the rent per month', 'kunlik': 'the rent per day'}[deal]
    task = {**facts, 'estimate': what}
    if market:
        task['similar_listings_on_the_site_usd'] = market
    ask_text = (
        "You are a real-estate appraiser in Jizzax region, Uzbekistan. Look at the photos of the property and at its "
        f"details below, and estimate {what} in US dollars for the local market. Judge from what the photos show: "
        "finish and repair quality, age and state of the building, furniture and appliances, kitchen and bathroom, "
        "light, yard or view. Reply with JSON only: "
        '{"low_usd": number, "typical_usd": number, "high_usd": number, "seen": string}. '
        f'"seen" is 1-2 short sentences in {LANG_NAMES[lang]} naming what in the photos raised or lowered the price; '
        "no numbers in it.\n\nDetails: " + json.dumps(task, ensure_ascii=False))
    # One user message, text first: some picture models refuse a separate system message next to images.
    content = [{'type': 'text', 'text': ask_text}]
    content += [{'type': 'image_url', 'image_url': {'url': url}} for url in photos]
    messages = [{'role': 'user', 'content': content}]
    floor, ceiling = PRICE_BOUNDS_USD[deal]
    for provider in _vision_providers():
        if cache.get(_rest_key(provider)):
            why.append(f"{provider['name']}: resting")
            continue
        try:
            d = json.loads(ask(provider, messages, json_mode=True, max_tokens=PHOTO_ESTIMATE_TOKENS, temperature=0.2))
            low, mid, high = float(d['low_usd']), float(d['typical_usd']), float(d['high_usd'])
        except (AIError, ValueError, KeyError, TypeError) as exc:
            print(f"[ai.price_estimate] photos, {provider['name']} ({provider['model']}): {exc}")
            # the service's own text can name the account, so only the kind of failure goes to the browser
            why.append(f"{provider['name']}: " + (f"http {exc.status}" if getattr(exc, 'status', None) else type(exc).__name__))
            if getattr(exc, 'status', None) == 429:
                cache.set(_rest_key(provider), 1, 60)
            continue
        if not (floor <= low <= mid <= high <= ceiling):
            print(f"[ai.price_estimate] photos, {provider['name']}: range out of bounds {low}-{mid}-{high}")
            why.append(f"{provider['name']}: range")
            continue
        rate = _views()._usd_uzs_rate()
        out_cur = 'uzs' if currency == 'uzs' else 'ye'
        conv = (lambda x: x * rate) if out_cur == 'uzs' else (lambda x: x)
        return {'low': _round_nice(conv(low), out_cur), 'mid': _round_nice(conv(mid), out_cur),
                'high': _round_nice(conv(high), out_cur), 'currency': out_cur, 'photos': len(photos),
                'note': str(d.get('seen') or '').strip()[:400]}
    return None


@api_view(['POST'])
@permission_classes([AllowAny])
def price_estimate(request):
    d = request.data
    deal = d.get('deal') if d.get('deal') in DEALS else 'sotuv'
    type_key = d.get('type_key') if d.get('type_key') in TYPE_KEYS else 'kvartira'
    try:
        rooms = int(d.get('rooms')) if d.get('rooms') not in (None, '') else None
    except (TypeError, ValueError):
        rooms = None
    try:
        area = max(0, int(float(d.get('area') or 0)))
    except (TypeError, ValueError):
        area = 0
    district = d.get('district') if d.get('district') in DISTRICTS else ''
    currency = 'uzs' if d.get('currency') == 'uzs' else 'ye'
    profile = _views()._session_profile(request)
    if not _take_quota(request, 'price', profile):
        return _limit_response()
    est = estimate_price(deal, type_key, rooms, area, district, str(d.get('repair') or ''), str(d.get('condition') or ''),
                         currency, exclude_id=d.get('listing_id'))
    est['explanation'] = None
    est['photo'] = None
    facts = {'deal': deal, 'type': TYPE_KEYS[type_key], 'rooms': rooms, 'area_m2': area or None,
             'district': district or None, 'floor': str(d.get('floor') or '')[:12] or None,
             'repair': str(d.get('repair') or '')[:60] or None, 'condition': str(d.get('condition') or '')[:60] or None}
    if configured():
        photos = _photo_data_urls(d.get('image_ids'), d.get('listing_id'))
        est['photoWhy'] = [] if photos else ['no photos']
        if photos:
            rate = _views()._usd_uzs_rate()
            market = None
            if est['enough']:
                back = (lambda x: round(x / rate)) if est['currency'] == 'uzs' else (lambda x: x)
                market = {'low': back(est['low']), 'typical': back(est['mid']), 'high': back(est['high']), 'count': est['count']}
            est['photo'] = estimate_from_photos(photos, facts, deal, currency, _lang(d.get('lang')), market, est['photoWhy'])
    if est['photo']:
        return Response({'ok': True, **est})
    if est['enough'] and configured():
        try:
            est['explanation'] = _price_explanation(est, {'deal': deal, 'type': TYPE_KEYS[type_key], 'rooms': rooms,
                                                          'area_m2': area or None, 'district': district or None},
                                                    _lang(d.get('lang')))
        except AIError as exc:
            print(f'[ai.price_estimate] {exc}')
    return Response({'ok': True, **est})


# ------------------------------------------------------------------ 2. description writer
@api_view(['POST'])
@permission_classes([AllowAny])
def describe(request):
    profile, error = _views()._require_profile(request)
    if error:
        return error
    if not configured():
        return Response({'ok': False, 'error': NOT_CONFIGURED}, status=503)
    if not _take_quota(request, 'describe', profile):
        return _limit_response()
    d = request.data
    clean = _views()._clean_text
    facts = {k: clean(d.get(k))[:200] for k in ('title', 'type', 'deal', 'rooms', 'area', 'floor', 'district', 'repair',
                                               'condition', 'price', 'currency') if str(d.get(k) or '').strip()}
    if d.get('mortgage') in (True, 'true', '1', 1):
        facts['mortgage'] = 'available'
    notes = clean(d.get('notes'))[:600]
    if notes:
        facts['owner_notes'] = notes
    if len(facts) < 2:
        return Response({'ok': False, 'error': "Avval asosiy ma'lumotlarni to'ldiring."}, status=400)
    lang = _lang(d.get('lang'))
    try:
        text = chat([
            {'role': 'system', 'content': f"Write a listing description for a real-estate site in Jizzax, Uzbekistan, in {LANG_NAMES[lang]}. "
                                          "4-6 short sentences, friendly and clear, plain text without emojis, markdown or hashtags. "
                                          "Use ONLY the facts given; never invent features, distances, documents or numbers. "
                                          "Do not include phone numbers or prices. Do not use words like 'best' or 'unique'."},
            {'role': 'user', 'content': json.dumps(facts, ensure_ascii=False)},
        ], max_tokens=400, temperature=0.5)
    except AIError as exc:
        print(f'[ai.describe] {exc}')
        return Response({'ok': False, 'error': "Matn yozib bo'lmadi. Keyinroq urinib ko'ring."}, status=502)
    text = clean(text).strip()
    if not text or not grounded(text, json.dumps(facts)):
        return Response({'ok': False, 'error': "AI noto'g'ri ma'lumot qo'shdi, qayta urinib ko'ring."}, status=502)
    return Response({'ok': True, 'text': text})


# ------------------------------------------------------------------ 3. assistant (search in plain words)
ASSISTANT_SYSTEM = (
    "You turn a home-seeker's message (Uzbek, Russian or English) into search filters for a real-estate site in "
    "Jizzax region, Uzbekistan. Reply with JSON only: "
    '{"intent": "search" | "question" | "other", "deal": "sotuv"|"ijara"|"kunlik"|null, '
    '"type_key": "kvartira"|"hovli"|"tijorat"|"yer"|null, "rooms_min": int|null, "rooms_max": int|null, '
    '"price_max": number|null, "price_min": number|null, "currency": "usd"|"uzs"|null, "district": string|null, '
    '"area_min": int|null, "mortgage": true|null, "repair": "Evroremont"|"O\'rtacha"|"Ta\'mirsiz"|null, '
    '"answer": string|null}. '
    "deal: sotuv = buy/sale, ijara = monthly rent, kunlik = daily rent. district must be one of: " + ", ".join(DISTRICTS)
    + ". Prices like '50 ming dollar' = 50000 usd, '3 mln so'm' = 3000000 uzs. For intent 'question' (a general question "
    "about buying/renting or using the site) put a short helpful answer (max 3 sentences, in the user's language) in "
    '"answer"; never invent listings, prices or laws.'
)


def search_listings(f, limit=6):
    qs = Listing.objects.filter(is_wanted=False, sold=False)
    if f.get('deal') in DEALS:
        qs = qs.filter(deal=f['deal'])
    if f.get('type_key') in TYPE_KEYS:
        qs = qs.filter(type_key=f['type_key'])
    if f.get('district') in DISTRICTS:
        qs = qs.filter(district=f['district'])
    for key, lookup in (('rooms_min', 'rooms__gte'), ('rooms_max', 'rooms__lte'), ('area_min', 'area__gte')):
        if isinstance(f.get(key), (int, float)) and f[key] > 0:
            qs = qs.filter(**{lookup: int(f[key])})
    if f.get('mortgage') is True:
        qs = qs.filter(mortgage=True)
    if f.get('repair'):
        qs = qs.filter(repair=f['repair'])
    rate = _views()._usd_uzs_rate()
    cur = 'uzs' if f.get('currency') == 'uzs' else 'usd'
    pmin = f.get('price_min') if isinstance(f.get('price_min'), (int, float)) else None
    pmax = f.get('price_max') if isinstance(f.get('price_max'), (int, float)) else None
    out = []
    for l in qs.order_by('-vip', '-top', '-created_at')[:200]:
        p = parse_price(l.price)
        if pmin or pmax:
            if p is None:
                continue
            usd = _to_usd(p, l.currency, rate)
            lo = _to_usd(pmin, cur, rate) if pmin else None
            hi = _to_usd(pmax, cur, rate) if pmax else None
            if (lo and usd < lo * 0.95) or (hi and usd > hi * 1.05):
                continue
        out.append(l)
        if len(out) >= limit:
            break
    return out


REPLIES = {
    'uz': {'found': "Sizning so'rovingizga mos {n} ta e'lon topdim:", 'none': "Afsuski, aynan shunday e'lon hozircha yo'q. Narx yoki tumanni kengaytirib ko'ring.",
           'other': "Men uy, kvartira, hovli va yer qidirishda yordam beraman. Masalan: \"Jizzax shahrida 3 xonali kvartira, 50 ming dollargacha\"."},
    'ru': {'found': "Нашёл {n} подходящих объявлений:", 'none': "Пока нет объявлений точно под ваш запрос. Попробуйте расширить цену или район.",
           'other': "Я помогаю искать квартиры, дома и землю. Например: «3-комнатная квартира в Джизаке до 50 000 $»."},
    'en': {'found': "I found {n} matching listings:", 'none': "No listing matches exactly yet. Try a wider price range or district.",
           'other': "I help you find apartments, houses and land. For example: \"3-room apartment in Jizzax city under $50,000\"."},
}


@api_view(['POST'])
@permission_classes([AllowAny])
def assistant(request):
    if not configured():
        return Response({'ok': False, 'error': NOT_CONFIGURED}, status=503)
    message = _views()._clean_text(request.data.get('message'))[:500].strip()
    if not message:
        return Response({'ok': False, 'error': "Xabar bo'sh."}, status=400)
    if not _take_quota(request, 'chat', _views()._session_profile(request)):
        return _limit_response()
    lang = _lang(request.data.get('lang'))
    history = request.data.get('history') if isinstance(request.data.get('history'), list) else []
    msgs = [{'role': 'system', 'content': ASSISTANT_SYSTEM}]
    for h in history[-6:]:
        if isinstance(h, dict) and h.get('role') in ('user', 'assistant') and isinstance(h.get('text'), str):
            msgs.append({'role': h['role'], 'content': h['text'][:500]})
    msgs.append({'role': 'user', 'content': message})
    try:
        raw = chat(msgs, json_mode=True, max_tokens=300, temperature=0)
        f = json.loads(raw)
        if not isinstance(f, dict):
            raise ValueError
    except (AIError, ValueError) as exc:
        print(f'[ai.assistant] {exc}')
        return Response({'ok': False, 'error': "Hozir javob bera olmadim. Keyinroq urinib ko'ring."}, status=502)
    r = REPLIES[lang]
    if f.get('intent') == 'question' and f.get('answer'):
        return Response({'ok': True, 'reply': _views()._clean_text(f['answer'])[:600], 'listings': [], 'filters': {}})
    if f.get('intent') != 'search':
        return Response({'ok': True, 'reply': r['other'], 'listings': [], 'filters': {}})
    found = search_listings(f)
    filters = {k: f.get(k) for k in ('deal', 'type_key', 'district', 'rooms_min', 'rooms_max', 'price_min', 'price_max',
                                     'currency', 'area_min', 'mortgage', 'repair') if f.get(k) not in (None, '', [])}
    return Response({
        'ok': True,
        'reply': r['found'].format(n=len(found)) if found else r['none'],
        'filters': filters,
        'listings': [{'id': l.id, 'title': l.title, 'price': l.price, 'currency': l.currency, 'district': l.district,
                      'rooms': l.rooms, 'area': l.area, 'deal': l.deal,
                      'image': f'/og/listing/{l.id}.jpg' if l.images.exists() else None} for l in found],
    })


# ------------------------------------------------------------------ 4. moderation
LINK_RE = re.compile(r'(https?://|www\.|t\.me/|\b[\w-]+\.(?:uz|com|ru|net|org)\b|@[A-Za-z]\w{3,})', re.I)
PHONE_RE = re.compile(r'(?:\+?998[\s-]?)?\(?\d{2}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}')
SCAM_RE = re.compile(r'(oldindan\s+to.?lov|avans\s+(o.?tkaz|yubor)|kartaga\s+(pul\s+)?(tashla|o.?tkaz)|предоплат|переведите\s+на\s+карт)', re.I)


def _review_source(listing):
    return hashlib.sha1(f'{listing.title}\n{listing.desc}\n{listing.price}\n{listing.currency}'.encode('utf-8')).hexdigest()


def rule_checks(listing):
    reasons = []
    text = f'{listing.title}\n{listing.desc}'
    if LINK_RE.search(text):
        reasons.append("Matnda havola yoki @username bor")
    if PHONE_RE.search(listing.desc or ''):
        reasons.append("Tavsifda telefon raqami yozilgan")
    if SCAM_RE.search(text):
        reasons.append("Oldindan to'lov so'ralmoqda (firibgarlik belgisi)")
    letters = re.findall(r'[A-Za-zА-Яа-я]', listing.title or '')
    if len(letters) >= 12 and sum(c.isupper() for c in letters) / len(letters) > 0.8:
        reasons.append("Sarlavha butunlay katta harflarda")
    if re.search(r'(.)\1{5,}', text):
        reasons.append("Bir xil belgi ko'p takrorlangan (spam)")
    if listing.desc and len(listing.desc) > 30 and Listing.objects.filter(desc=listing.desc).exclude(pk=listing.pk).exclude(seller=listing.seller).exists():
        reasons.append("Tavsif boshqa sotuvchining e'loni bilan bir xil")
    if not listing.is_wanted and parse_price(listing.price):
        est = estimate_price(listing.deal, listing.type_key, listing.rooms, listing.area, listing.district,
                             currency=listing.currency if listing.currency == 'uzs' else 'ye', exclude_id=listing.pk)
        price = parse_price(listing.price)
        if est['enough'] and est['count'] >= 5 and est['mid']:
            ratio = price / est['mid']
            if ratio < 0.3:
                reasons.append("Narx o'xshash e'lonlardan juda past (firibgarlik bo'lishi mumkin)")
            elif ratio > 3:
                reasons.append("Narx o'xshash e'lonlardan juda yuqori (xato bo'lishi mumkin)")
    return reasons


MOD_CATEGORIES = {'harassment': 'Haqorat', 'hate': 'Nafrat', 'sexual': 'Odobsiz', 'violence': "Zo'ravonlik",
                  'self-harm': "O'ziga zarar", 'illicit': 'Noqonuniy'}


MOD_SYSTEM = (
    "You review real-estate listings for a marketplace in Uzbekistan; the text is Uzbek or Russian. "
    "Answer with JSON only: {\"flagged\": true or false, \"categories\": [...]}. "
    "Allowed categories: harassment, hate, sexual, violence, self-harm, illicit. "
    "Flag only clear cases: insults or threats, hate speech, sexual content, violence, self-harm, "
    "illegal goods or services. An ordinary text about selling or renting a property is not flagged."
)


def _moderate(text):
    """{'flagged': bool, 'categories': {name: True}} from the first connected service."""
    first = _first_provider()
    if _is_openai(first):
        data = post_json('/moderations', {'model': 'omni-moderation-latest', 'input': text}, timeout=30)
        return (data.get('results') or [{}])[0]
    raw = chat([{'role': 'system', 'content': MOD_SYSTEM}, {'role': 'user', 'content': text}],
               json_mode=True, max_tokens=120, temperature=0)
    try:
        answer = json.loads(raw)
    except ValueError as exc:
        raise AIError('moderation answer is not JSON') from exc
    if not isinstance(answer, dict):
        raise AIError('moderation answer is not an object')
    cats = [c for c in (answer.get('categories') or []) if isinstance(c, str) and c.split('/')[0] in MOD_CATEGORIES]
    return {'flagged': bool(answer.get('flagged')), 'categories': {c: True for c in cats}}


def ai_checks(listing):
    reasons = []
    text = f'{listing.title}\n{listing.desc}'[:4000]
    result = _moderate(text)
    if result.get('flagged'):
        cats = [k for k, v in (result.get('categories') or {}).items() if v]
        names = sorted({MOD_CATEGORIES.get(c.split('/')[0], c) for c in cats})
        reasons.append("Nojo'ya matn: " + ', '.join(names) if names else "Nojo'ya matn")
    return reasons


def review_listing(listing_id):
    listing = Listing.objects.filter(pk=listing_id).first()
    if not listing:
        return
    src = _review_source(listing)
    current = listing.ai_review or {}
    if current.get('_src') == src:
        return
    # A full save of an older in-memory copy can wipe the stored review; reuse it instead of checking again.
    cached = cache.get(f'ai_review:{listing_id}:{src}')
    if cached:
        Listing.objects.filter(pk=listing_id).update(ai_review=cached)
        return
    reasons = rule_checks(listing)
    if configured():
        try:
            reasons += ai_checks(listing)
        except AIError as exc:
            print(f'[ai.review] listing {listing_id}: {exc}')
    review = {'_src': src, 'status': 'flagged' if reasons else 'ok', 'reasons': reasons, 'checked_at': timezone.now().isoformat()}
    Listing.objects.filter(pk=listing_id).update(ai_review=review)
    cache.set(f'ai_review:{listing_id}:{src}', review, 60 * 60 * 24)


def review_in_background(listing_id):
    def run():
        try:
            review_listing(listing_id)
        except Exception as exc:
            print(f'[ai.review] listing {listing_id} failed: {exc}')
        finally:
            close_old_connections()
    if os.environ.get('AI_REVIEW_SYNC') == '1':
        review_listing(listing_id)
    else:
        threading.Thread(target=run, daemon=True).start()


@receiver(post_save, sender=Listing)
def _review_saved_listing(sender, instance, update_fields=None, **kwargs):
    # Test runs only review when a test asks for it (no background threads, no network).
    if 'test' in sys.argv and os.environ.get('AI_REVIEW_SYNC') != '1':
        return
    if update_fields is not None and not ({'title', 'desc', 'price', 'currency'} & set(update_fields)):
        return
    if (instance.ai_review or {}).get('_src') != _review_source(instance):
        review_in_background(instance.pk)


@api_view(['GET'])
@permission_classes([IsAdminUser])
def admin_ai_reviews(request):
    items = Listing.objects.filter(ai_review__status='flagged').order_by('-created_at')[:200]
    return Response([{'id': l.id, 'title': l.title, 'seller': l.seller, 'price': l.price, 'currency': l.currency,
                      'district': l.district, 'desc': l.desc[:300], 'reasons': (l.ai_review or {}).get('reasons', []),
                      'checkedAt': (l.ai_review or {}).get('checked_at'), 'createdAt': l.created_at} for l in items])


@api_view(['POST'])
@permission_classes([IsAdminUser])
def admin_ai_review_decide(request, listing_id):
    listing = Listing.objects.filter(pk=listing_id).first()
    if not listing:
        return Response({'ok': False, 'error': "E'lon topilmadi."}, status=404)
    decision = request.data.get('decision')
    if decision == 'ok':
        review = dict(listing.ai_review or {})
        review.update({'status': 'cleared', 'cleared_at': timezone.now().isoformat()})
        Listing.objects.filter(pk=listing_id).update(ai_review=review)
        if review.get('_src'):
            cache.set(f"ai_review:{listing_id}:{review['_src']}", review, 60 * 60 * 24)
        return Response({'ok': True})
    if decision == 'delete':
        listing.delete()
        return Response({'ok': True})
    return Response({'ok': False, 'error': "Noto'g'ri qaror."}, status=400)
