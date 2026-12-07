"""
Listing importer: reads housing ads from public Telegram channels and puts
them on the site.

How one post travels:
  1. The channel's public page (t.me/s/<handle>) is read and split into posts
     (text, photos, date). No Telegram account or bot is needed for that.
  2. Posts that do not even mention housing are dropped without asking the AI.
  3. The AI (listings/ai.py) turns the text into listing fields and writes a
     clean Uzbek title and description from the facts in the post.
  4. The address is looked up on the map (OpenStreetMap search).
  5. Photos are downloaded and stored like any other listing photo.
  6. If nothing is missing the listing is published by itself. If something is
     missing or doubtful (no price, no phone, place not found on the map, no
     photo...) the post waits for the admin in the panel's "Import" tab, with
     the reasons listed. The same ad posted twice is recognised and skipped.

Auto-published listings are removed again after IMPORT_KEEP_DAYS, because
nobody tells the site when such a property is sold.

Settings (environment, all optional): IMPORT_MAX_AGE_DAYS (3), IMPORT_KEEP_DAYS
(14), IMPORT_AI_PER_RUN (30), IMPORT_EVERY_HOURS (3; 0 switches the automatic
run off). Run by hand with:  python manage.py import_listings
"""
import hashlib
import html
import io
import json
import os
import random
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import close_old_connections
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response

from . import ai
from .models import ImportedPost, ImportSource, Listing, ListingImage, SiteSetting, normalize_phone

USER_AGENT = 'Mozilla/5.0 (compatible; JizzaxJoyImport/1.0; +https://jizzax-joy.uz)'
HANDLE_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_]{3,31}$')
# Photos are only ever fetched from Telegram's own file servers.
PHOTO_HOSTS = ('telesco.pe', 'cdn-telegram.org', 'telegram-cdn.org')
MAX_PHOTOS = 6
MAX_PHOTO_BYTES = 12 * 1024 * 1024
# Jizzax region on the map: lon_min, lat_min, lon_max, lat_max.
REGION_BOX = (66.5, 39.3, 69.1, 41.4)
JIZZAX_CENTER = (40.1158, 67.8422)


def _int_env(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def max_age_days():
    return _int_env('IMPORT_MAX_AGE_DAYS', 7)


def max_pages():
    return _int_env('IMPORT_MAX_PAGES', 8)


def keep_days():
    return _int_env('IMPORT_KEEP_DAYS', 14)


def ai_per_run():
    return _int_env('IMPORT_AI_PER_RUN', 40)


def loose_map():
    """On: a post that names its place is published even when the map does not know that place (the pin then
    stands at the centre of the town or district and the listing says so). Off: such posts wait for the admin."""
    return SiteSetting.get('import_loose_map', '1') == '1'


def ai_gap():
    """Seconds between two questions to the AI."""
    return _int_env('IMPORT_AI_GAP', 16)


def every_hours():
    return _int_env('IMPORT_EVERY_HOURS', 1)


def publish_per_run():
    """How many ads one run may publish by itself (with a run an hour: that many an hour)."""
    return _int_env('IMPORT_PUBLISH_PER_RUN', 2)


class ImportError_(Exception):
    pass


# ------------------------------------------------------------------ 1. reading a channel
def http_get(url, timeout=25, limit=MAX_PHOTO_BYTES):
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Accept-Language': 'uz,ru;q=0.8,en;q=0.5'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(limit + 1)
    if len(data) > limit:
        raise ImportError_('response too large')
    return data


def clean_handle(raw):
    """'@Name', 't.me/name', 'https://t.me/s/name/12' -> 'name'; '' if it is not a public channel name."""
    s = str(raw or '').strip()
    s = re.sub(r'^(https?://)?(www\.)?(t|telegram)\.me/(s/)?', '', s, flags=re.I).lstrip('@')
    s = re.split(r'[/?#\s]', s)[0]
    return s if HANDLE_RE.match(s) else ''


def _to_text(fragment):
    s = re.sub(r'<br\s*/?>', '\n', fragment or '')
    s = re.sub(r'<[^>]+>', '', s)
    return html.unescape(s).replace('\xa0', ' ').strip()


def parse_channel(page):
    """{'title': ..., 'posts': [{'id', 'url', 'text', 'photos', 'has_video', 'posted_at'}]} from a t.me/s/ page."""
    title = re.search(r'<meta property="og:title" content="([^"]*)"', page)
    posts = []
    for block in re.split(r'(?=<div class="tgme_widget_message_wrap)', page)[1:]:
        ref = re.search(r'data-post="([^"/]+)/(\d+)"', block)
        if not ref:
            continue
        body = re.search(r'<div class="tgme_widget_message_text js-message_text[^"]*"[^>]*>(.*?)</div>', block, re.S)
        when = re.search(r'tgme_widget_message_date"[^>]*>\s*<time[^>]*datetime="([^"]+)"', block)
        # a video has no photo of its own, but the page shows a still frame of it - good enough as a picture
        photos = re.findall(r"tgme_widget_message_(?:photo_wrap|video_thumb)[^>]*?background-image:url\('([^']+)'\)", block)
        posts.append({
            'id': int(ref.group(2)),
            'url': f'https://t.me/{ref.group(1)}/{ref.group(2)}',
            'text': _to_text(body.group(1)) if body else '',
            'photos': [html.unescape(p) for p in photos],
            'has_video': 'tgme_widget_message_video' in block,
            'posted_at': parse_datetime(when.group(1)) if when else None,
        })
    # NFKC turns the "fancy font" letters some channels use in their names into ordinary ones
    name = unicodedata.normalize('NFKC', html.unescape(title.group(1))).strip() if title else ''
    older = re.search(r'tme_messages_more[^>]*data-before="(\d+)"', page)
    return {'title': name, 'posts': posts, 'before': int(older.group(1)) if older else None}


def read_channel(handle, since=None, pages=1):
    """The newest posts of a public channel. One page holds about twenty messages (an album of ten photos is
    ten of them), so with `since` the older pages are read too, up to `pages`, until posts older than that."""
    title, posts, before = '', {}, None
    for n in range(max(1, pages)):
        try:
            page = http_get(f'https://t.me/s/{handle}' + (f'?before={before}' if before else ''),
                            limit=4 * 1024 * 1024).decode('utf-8', 'replace')
        except (OSError, ImportError_):
            if n == 0:
                raise
            break                # the newer pages are already read - work with those
        parsed = parse_channel(page)
        if n == 0:
            if not parsed['posts'] and 'tgme_channel_info' not in page:
                raise ImportError_("Bunday ochiq kanal topilmadi (yoki kanal postlarini brauzerda ko'rsatmaydi).")
            title = parsed['title']
        for post in parsed['posts']:
            posts.setdefault(post['id'], post)
        dates = [p['posted_at'] for p in parsed['posts'] if p['posted_at']]
        before = parsed['before']
        if not since or not before or not dates or min(dates) < since:
            break
        time.sleep(1)
    return {'title': title, 'posts': list(posts.values())}


# Words that by themselves say "this is about housing". Bare "xona" or "sotiladi" are not among them: they
# also sit in choyxona, mehmonxona, concert tickets and so on, and every false hit costs one AI question.
HOUSING_RE = re.compile(
    r"(kvartir|hovli|uy-joy|\buy\b|\buyi\b|ijara|sotix|kottej|dacha|noturar|turar joy|xonali|\d\s*-?\s*xona|"
    r"кварти|[ҳх]овли|\bуй\b|\bуйи\b|ижара|сотих|коттеж|дача|хонали|\d\s*-?\s*хона|участ|\bдом\b|сда[её]тся|аренд|комнат)", re.I)
# A shop, an office or a plot counts only when the same post also says it is being sold or rented out.
PREMISES_RE = re.compile(r"(do.?kon|magazin|ofis|\bbino|\byer\b|д[ўу]кон|магазин|офис|\bбино|\bер\b|помещени|здани)", re.I)
OFFER_RE = re.compile(r"(sotil|sotuv|сотил|сотув|прода)", re.I)


def worth_asking(text):
    """A cheap first look: is this post about housing at all?"""
    text = text or ''
    if len(text) < 20:
        return False
    return bool(HOUSING_RE.search(text) or (PREMISES_RE.search(text) and OFFER_RE.search(text)))


# ------------------------------------------------------------------ 2. text -> listing fields
EXTRACT_SYSTEM = (
    "You turn one Telegram post into a real-estate listing for jizzax-joy.uz, a marketplace for the Jizzax region "
    "of Uzbekistan. The post is in Uzbek (Latin or Cyrillic) or Russian. Answer with JSON only, with exactly these keys:\n"
    '"is_listing": true only if the post offers ONE specific property (flat, house with yard, commercial building or '
    "land) for sale or for rent. false for: someone LOOKING to buy or rent, several different properties in one post, "
    "services, jobs, cars, goods, news, an agency advertising itself.\n"
    '"in_region": false if the post clearly places the property outside the Jizzax region - in another region or '
    "city (Tashkent and its districts such as Olmazor tumani, Yashnobod tumani, Chilonzor, Yunusobod; Samarkand, "
    "Sirdaryo, Guliston and so on). true otherwise. Mind the difference: Olmazor City is a neighbourhood of the "
    "city of Jizzax, while Olmazor tumani is a district of Tashkent.\n"
    '"deal": "sotuv" (sale), "ijara" (monthly rent) or "kunlik" (daily rent).\n'
    '"type_key": "kvartira" (flat), "hovli" (house, yard, dacha), "tijorat" (shop, office, any commercial building) or "yer" (bare land). '
    'In these posts "dom" / "дом" usually means an apartment block: a post that gives a floor ("2 эт", "1-қават", '
    '"5 қаватли домда") is about a flat, so "kvartira". "hovli" is for a house on its own land (ҳовли, участка, сотих).\n'
    '"price": the asked price as a plain number, or null if it is not given or only "negotiable" '
    "(29 000$ -> 29000; 2 mln 500 ming so'm -> 2500000; 1.800 million so'm -> 1800000; 350 mln -> 350000000; "
    'a "&" typed right after the number, as in "300&", is a slip for "$").\n'
    '"currency": "ye" for US dollars / y.e. / $, "uzs" for so\'m; null if unclear.\n'
    '"rooms": number of rooms as an integer, or null.\n'
    '"area": living area in square metres as an integer, or null. Land measured in sotix does NOT go here.\n'
    '"land_sotix": land size in sotix as a number, or null.\n'
    '"floor": for flats like "4" or "4/9"; otherwise "".\n'
    '"district": exactly one of: ' + '; '.join(ai.DISTRICTS) + ". Neighbourhoods and streets of the city of Jizzax "
    '(for example Olmazor City, Zargarlik, Ц2А, Ivanovskiy) are "Jizzax shahri". null if the post does not say where.\n'
    '"address": the most specific place named in the post (mahalla, street, village, building, landmark), '
    'in the wording of the post, or "".\n'
    '"map_query": the same place in standard Uzbek Latin spelling, the way a map names it, without the city or '
    'district name: "Тошлок махалласи" -> "Toshloq mahallasi", "qipcoq maxala" -> "Qipchoq mahallasi", '
    '"Навруз мфй" -> "Navro\'z mahallasi", "Olmazor City". Use the mahalla, street or village, not a shop or '
    'landmark next to it. "" if the post names no place.\n'
    '"repair": "Evroremont", "O\'rtacha", "Ta\'mirsiz" or "".\n'
    '"new_building": true if the post says it is a new building.\n'
    '"mortgage": true if the post mentions a mortgage, credit or paying in instalments.\n'
    '"owner": true only if the post itself says the owner sells or rents directly ("egasi o\'zim", "egasidan", '
    '"хозяин", "без посредников"). Most posts come from agents: when in doubt, false.\n'
    '"title": Uzbek in Latin script, at most 70 characters, ending with "sotiladi", "ijaraga beriladi" or "kunlik '
    'ijaraga beriladi": "Olmazor Cityda 4 xonali kvartira sotiladi", "Navro\'z mahallasida 2 xonali kvartira '
    'ijaraga beriladi".\n'
    '"desc": 2 to 4 sentences of clear, natural literary Uzbek in Latin script that describe the property using '
    "ONLY facts from the post. Write \"qavat\" (\"2-qavatda joylashgan\"), not \"etaj\"; \"ta'mirlangan\", not "
    '"remont"; "isitish tizimi", not "otopleniya". Leave out: the price, phone numbers, how to get in touch, '
    "who is selling, links, @usernames, hashtags, emojis. If a detail of the post is unclear to you, leave it out "
    "rather than guess. Never add a fact that is not in the post.\n"
    "Example. Post: \"Квартира ижарага берилади. 2 этаж, 2 хона. Газ, сув, свет. 500$. Манзил: Жиззах шахар, Навруз "
    "махалласи. Мулжал: Табраска. 995501511\" -> title \"Navro'z mahallasida 2 xonali kvartira ijaraga beriladi\", "
    "desc \"Jizzax shahri, Navro'z mahallasida 2 xonali kvartira ijaraga beriladi. Kvartira 2-qavatda joylashgan. "
    "Gaz, suv va elektr bor. Mo'ljal: Tabraska.\""
)

# The AI's word alone is not enough for these two: each needs the post itself to say so.
OWNER_RE = re.compile(r"(egasi\s+o.?zim|egasidan|egasi\s+sotadi|uy\s+egasi\s+sot|maklersiz|vositachisiz|"
                      r"[её]гаси\s+[ўу]зим|[эе]гасидан|хозяин|собственник|маклерсиз|воситачисиз|без\s+посредник)", re.I)
ELSEWHERE_RE = re.compile(
    r"(toshkent|chilonzor|yunusobod|sergeli|yashnobod|mirzo\s+ulug|olmazor\s+tumani|samarqand|urganch|andijon|"
    r"namangan|farg.?ona|buxoro|qarshi|guliston|navoiy\s+sh|nukus|termiz|xorazm|sirdaryo|"
    r"тошкент|ташкент|чилонзор|чиланзар|юнусобод|юнусабад|сергели|яшнобод|яшнабад|мирзо\s+улу[ғг]|олмазор\s+тумани|"
    r"самар[қк]анд|урганч|ургенч|андижон|андижан|наманган|фар[ғг]она|фергана|бухоро|бухара|[қк]арши|гулистон|"
    r"нукус|термиз|термез|хоразм|сирдар[ёь])", re.I)
# Sentences of a description that carry nothing about the property itself.
FILLER_RE = re.compile(r"(\$|\bnarx|\bso.?m\b|\by\.?\s?e\b|telefon|raqam|murojaat|bog.?lan|aloqa|qo.?ng.?iroq|makler)", re.I)

PHONE_RE = re.compile(r'(?<!\d)(?:\+?998[\s\-()]*)?\(?\d{2}\)?[\s\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)')
PRICE_LIMITS = {   # (deal, currency) -> (lowest, highest) price that looks real
    ('sotuv', 'ye'): (2000, 5000000), ('sotuv', 'uzs'): (25000000, 60000000000),
    ('ijara', 'ye'): (30, 5000), ('ijara', 'uzs'): (300000, 60000000),
    ('kunlik', 'ye'): (5, 1000), ('kunlik', 'uzs'): (50000, 15000000),
}
REPAIRS = ('Evroremont', "O'rtacha", "Ta'mirsiz")


def extract(text):
    """Ask the AI for the listing fields of one post. Raises ai.AIError."""
    messages = [{'role': 'system', 'content': EXTRACT_SYSTEM}, {'role': 'user', 'content': text[:3500]}]
    for attempt in range(3):
        try:
            raw = ai.chat(messages, json_mode=True, max_tokens=900, temperature=0.2)
            break
        except ai.AIError as exc:
            # The free allowance is counted per minute, and ai.chat rests a service for a minute after it runs
            # out - so a wait of that length is usually all it takes. A used-up daily allowance is not waited for.
            said = str(exc).lower()
            daily = 'per day' in said or '(tpd)' in said or '(rpd)' in said
            minute_limit = (getattr(exc, 'status', None) == 429 or 'resting' in said) and not daily
            if not minute_limit or attempt == 2:
                raise
            time.sleep(65)
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ai.AIError('import answer is not JSON') from exc
    if not isinstance(data, dict):
        raise ai.AIError('import answer is not an object')
    return data


def phones_in(text):
    found = []
    for m in PHONE_RE.finditer(text or ''):
        digits = normalize_phone(m.group(0))
        if len(digits) == 9 and digits[0] in '23456789' and digits not in found:
            found.append(digits)
    return found


def price_stands_in(price, text):
    """The price has to be readable in the post itself, whatever the AI answered: its leading digits must
    stand among the post's own digits ("29 000$", "1.800 million", "2 mln 500 ming" all pass for their prices)."""
    digits = re.sub(r'\D', '', PHONE_RE.sub(' ', text or ''))
    return str(price).rstrip('0') in digits


def _as_int(value, low, high):
    try:
        n = int(round(float(str(value).replace(',', '.').replace(' ', ''))))
    except (TypeError, ValueError):
        return None
    return n if low <= n <= high else None


def _tidy(value, limit):
    """One clean line of text: no tags, links, usernames, hashtags or phone numbers."""
    s = str(value or '').replace('<', '').replace('>', '')
    s = PHONE_RE.sub('', s)
    s = re.sub(r'(https?://\S+|www\.\S+|t\.me/\S+|[@#]\w+)', '', s)
    return re.sub(r'[ \t]+', ' ', s).strip()[:limit].strip()


TITLE_END_RE = re.compile(r"(sotiladi|ijaraga beriladi)$")
SLOPPY_RE = re.compile(r"(etaj|этаж|\bkoca\b|\bmfy\w*|\bdom\b|\bmikrayon|\bmekrayon)", re.I)
# Words of a post's street slang that must not reach a description as they are.
ROUGH_RE = re.compile(r"(etaj|этаж|\bkoca\b|atapl[ea]n|otoplen|\byug\b|\bmoshin\b|\bmekrayon|\bmikrayon|\bpustoy|\bxaladen|\bkansaner)", re.I)
# What says "this price is in dollars" in a post.
DOLLAR_RE = re.compile(r"(\$|\by\.?\s?e\b|у\.?\s?е\b|dollar|доллар|usd|\d\s?&)", re.I)


def compose_title(f):
    """A plain title built only from the fields: "Stadion ko'chasi: 2 xonali kvartira ijaraga beriladi"."""
    kind = {'kvartira': 'kvartira', 'hovli': 'hovli', 'tijorat': 'tijorat binosi', 'yer': 'yer uchastkasi'}[f['type_key']]
    action = {'sotuv': 'sotiladi', 'ijara': 'ijaraga beriladi', 'kunlik': 'kunlik ijaraga beriladi'}[f['deal']]
    place = f.get('map_query') or f.get('address') or f.get('district') or 'Jizzax'
    what = f"{f['rooms']} xonali {kind}" if f.get('rooms') else kind
    return _tidy(f'{place}: {what} {action}', 100)


def compose_desc(f):
    """A plain description built only from the fields - used when the AI's own text cannot be trusted."""
    kind = {'kvartira': 'kvartira', 'hovli': 'hovli', 'tijorat': 'tijorat binosi', 'yer': 'yer uchastkasi'}[f['type_key']]
    action = {'sotuv': 'sotiladi', 'ijara': 'ijaraga beriladi', 'kunlik': 'kunlik ijaraga beriladi'}[f['deal']]
    where = ', '.join(x for x in (f.get('district'), f.get('address')) if x)
    first = (f"{f['rooms']} xonali {kind}" if f.get('rooms') else kind.capitalize()) + f' {action}.'
    parts = [(where + ': ' if where else '') + first]
    if f.get('area'):
        parts.append(f"Maydoni {f['area']} m².")
    if f.get('land_sotix'):
        parts.append(f"Yer maydoni {f['land_sotix']:g} sotix.")
    if f.get('floor') and f['floor'] != '—':
        parts.append(f"Qavat: {f['floor']}.")
    if f.get('repair'):
        parts.append(f"Ta'mir: {f['repair']}.")
    if f.get('mortgage'):
        parts.append("Ipoteka yoki bo'lib to'lash mumkin.")
    return ' '.join(parts)


# A local channel's ads often name only a mahalla or a landmark, never the town: everyone reading it knows
# where it is. For such posts the place in the channel's own name is taken.
CHANNEL_DISTRICTS = (
    (r"do.?stlik|dustlik|д[ўу]стлик", "Do'stlik tumani"), (r"g.?allaorol|[ғг]аллаорол", "G'allaorol tumani"),
    (r"zomin|зомин", 'Zomin tumani'), (r"paxtakor|пахтакор", 'Paxtakor tumani'), (r"zarbdor|зарбдор", 'Zarbdor tumani'),
    (r"forish|фориш", 'Forish tumani'), (r"arnasoy|арнасой", 'Arnasoy tumani'), (r"baxmal|бахмал", 'Baxmal tumani'),
    (r"mirzacho.?l|мирзач[ўу]л", "Mirzacho'l tumani"), (r"zafarobod|зафаробод", 'Zafarobod tumani'),
    (r"yangiobod|янгиобод", 'Yangiobod tumani'), (r"jizzax|jizzakh|жиззах|джизак", 'Jizzax shahri'),
)


def channel_district(source):
    name = f'{source.handle} {source.title}'.lower()
    for pattern, district in CHANNEL_DISTRICTS:
        if re.search(pattern, name):
            return district
    return ''


def normalize(raw, text, default_district=''):
    """AI answer + the post's own text -> (fields, reasons). `reasons` lists, in Uzbek, everything that
    keeps the post from being published without a person looking at it."""
    reasons = []
    deal = raw.get('deal') if raw.get('deal') in ai.DEALS else None
    type_key = raw.get('type_key') if raw.get('type_key') in ai.TYPE_KEYS else None
    if not deal or not type_key:
        reasons.append("Bitim yoki uy turi aniqlanmadi")
    f = {'deal': deal or 'sotuv', 'type_key': type_key or 'hovli'}

    currency = raw.get('currency') if raw.get('currency') in ('ye', 'uzs') else None
    price = _as_int(raw.get('price'), 1, 10 ** 12) if raw.get('price') is not None else None
    if price and not currency:
        currency = 'uzs' if price >= 100000 else 'ye'
    if not price:
        reasons.append("Narx ko'rsatilmagan")
    else:
        low, high = PRICE_LIMITS[(f['deal'], currency)]
        if not low <= price <= high:
            reasons.append("Narx shubhali (juda kichik yoki juda katta)")
        elif not price_stands_in(price, text):
            reasons.append("Narx postdagi raqamlarga mos kelmadi")
        elif currency == 'ye' and f['deal'] != 'sotuv' and price >= 1000 and not DOLLAR_RE.search(text):
            # "ijaraga beriladi 2 400" is 2,4 million so'm far more often than 2400 dollars a month
            reasons.append("Narx valyutasi aniq emas (dollar yoki so'm?)")
    f['price'] = price
    f['currency'] = currency or 'ye'

    f['rooms'] = _as_int(raw.get('rooms'), 1, 30)
    f['area'] = _as_int(raw.get('area'), 5, 100000) or 0
    try:
        sotix = float(raw.get('land_sotix')) if raw.get('land_sotix') not in (None, '') else None
    except (TypeError, ValueError):
        sotix = None
    f['land_sotix'] = sotix if sotix and 0 < sotix <= 10000 else None
    floor = _tidy(raw.get('floor'), 12)
    f['floor'] = floor if re.fullmatch(r'\d{1,2}(/\d{1,2})?', floor) else '—'
    f['repair'] = raw.get('repair') if raw.get('repair') in REPAIRS else ''
    f['condition'] = ('Yangi bino' if raw.get('new_building') else "Ikkinchi qo'l") if f['deal'] == 'sotuv' else ''
    f['mortgage'] = bool(raw.get('mortgage'))
    f['owner'] = bool(raw.get('owner')) and bool(OWNER_RE.search(text))

    f['district'] = raw.get('district') if raw.get('district') in ai.DISTRICTS else ''
    if not f['district'] and not ELSEWHERE_RE.search(text):
        f['district'] = default_district
    if not f['district']:
        reasons.append("Tuman yoki shahar aniqlanmadi")
    f['address'] = _tidy(raw.get('address'), 150)
    f['map_query'] = _tidy(raw.get('map_query'), 100)

    phones = phones_in(text)
    f['phone'] = phones[0] if phones else ''
    if not phones:
        reasons.append("Telefon raqami topilmadi")

    f['title'] = _tidy(raw.get('title'), 100)
    # The AI sometimes copies the post's own rough wording ("Stadion Koca 2 xonali 3 etajli ijara beriladi").
    # A title that does not end as asked, or carries such words, is built from the checked fields instead.
    if len(f['title']) < 8 or not TITLE_END_RE.search(f['title']) or SLOPPY_RE.search(f['title']):
        f['title'] = compose_title(f)
    desc = _tidy(str(raw.get('desc') or '').replace('\n', ' '), 1200)
    # Whatever the AI was told, it sometimes repeats the price, says how to call, or calls the seller the
    # owner. Such sentences are dropped: the price and the phone have their own places on the listing.
    # So are sentences that carry the post's street slang over untranslated ("Ataplana yug", "4-etajda").
    kept = [s for s in re.split(r'(?<=[.!?])\s+', desc)
            if s and not FILLER_RE.search(s) and not ROUGH_RE.search(s)
            and (f['owner'] or not re.search(r'\begasi', s, re.I))]
    desc = ' '.join(kept)
    # The AI's text may only use numbers that stand in the post itself.
    if len(desc) < 30 or not ai.grounded(f['title'] + ' ' + desc, text):
        desc = compose_desc(f)
        if not ai.grounded(f['title'], text):
            f['title'] = _tidy(desc.split('.')[0], 100)
    f['desc'] = desc
    return f, reasons


def fingerprint(f):
    key = f"{f.get('phone')}|{f.get('deal')}|{f.get('type_key')}|{f.get('price') or ''}|{f.get('rooms') or ''}"
    return hashlib.sha1(key.encode('utf-8')).hexdigest()


def is_duplicate(f, fp, exclude_id=None):
    """The same ad already came in (from this or another channel), or its owner already posted it on the site."""
    if not f.get('phone'):
        return False
    since = timezone.now() - timedelta(days=30)
    earlier = ImportedPost.objects.filter(fingerprint=fp, status__in=('published', 'review'), created_at__gte=since)
    if exclude_id:
        earlier = earlier.exclude(pk=exclude_id)
    if earlier.exists():
        return True
    for listing in Listing.objects.filter(deal=f['deal'], type_key=f['type_key'], is_wanted=False).only('phone', 'price'):
        if normalize_phone(listing.phone) == f['phone'] and (not f.get('price') or ai.parse_price(listing.price) == f['price']):
            return True
    return False


# ------------------------------------------------------------------ 3. place on the map
def _map_search(query):
    """(lat, lng, place_rank) for the best match inside the Jizzax region, or None. Cached; at most one request a second."""
    key = 'import_geo:' + hashlib.sha1(query.lower().encode('utf-8')).hexdigest()
    hit = cache.get(key)
    if hit is not None:
        return tuple(hit) if hit else None
    params = urllib.parse.urlencode({
        'q': query, 'format': 'jsonv2', 'limit': 1, 'countrycodes': 'uz', 'bounded': 1, 'accept-language': 'uz',
        'viewbox': f'{REGION_BOX[0]},{REGION_BOX[3]},{REGION_BOX[2]},{REGION_BOX[1]}'})
    wait = 1.1 - (time.time() - (cache.get('import_geo_last') or 0))
    if wait > 0:
        time.sleep(wait)
    cache.set('import_geo_last', time.time(), 60)
    try:
        rows = json.loads(http_get('https://nominatim.openstreetmap.org/search?' + params, timeout=20).decode('utf-8'))
    except (OSError, ValueError, ImportError_) as exc:
        print(f'[import] map search failed for {query!r}: {exc}')
        return None
    result = None
    if rows:
        try:
            result = (float(rows[0]['lat']), float(rows[0]['lon']), int(rows[0].get('place_rank') or 0))
        except (KeyError, TypeError, ValueError):
            result = None
    cache.set(key, list(result) if result else 0, 60 * 60 * 24 * 30)
    return result


def _district_query(district):
    if district == 'Jizzax shahri':
        return 'Jizzax'
    return district.replace('Sh. Rashidov', 'Sharof Rashidov') + ', Jizzax viloyati'


def _km(a, b):
    """Rough distance between two (lat, lng) points - good enough at this scale."""
    return (((a[0] - b[0]) * 111) ** 2 + ((a[1] - b[1]) * 85) ** 2) ** 0.5


def locate(f):
    """(lat, lng, precise). precise=True only when the place named in the post itself was found on the map -
    a hit on the whole town or district does not count."""
    district = f.get('district') or 'Jizzax shahri'
    area = _district_query(district)
    centre = _map_search(area)
    centre = (centre[0], centre[1]) if centre else JIZZAX_CENTER
    # The same village or mahalla name exists in several districts and in the neighbouring regions, so a
    # hit only counts when it lies where the post says the property is.
    reach = 12 if district == 'Jizzax shahri' else 45
    tried = []
    for place in (f.get('map_query'), f.get('address')):
        place = (place or '').strip(' ,.#')
        if len(place) < 3 or place.lower() in tried:
            continue
        tried.append(place.lower())
        hit = _map_search(f'{place}, {area}')
        # rank 16 and below is a town, a district or bigger; a mahalla, street or building ranks higher
        if hit and hit[2] >= 17 and _km(hit, centre) <= reach:
            return hit[0], hit[1], True
    lat, lng = centre
    # a few hundred metres apart, so listings that only share a district do not sit on one point
    return lat + random.uniform(-0.004, 0.004), lng + random.uniform(-0.005, 0.005), False


# ------------------------------------------------------------------ 4. photos
def _allowed_photo(url):
    parts = urllib.parse.urlparse(url)
    host = (parts.hostname or '').lower()
    return parts.scheme == 'https' and any(host == h or host.endswith('.' + h) for h in PHOTO_HOSTS)


MIN_PHOTO_SIDE = 200


def used_photo_hashes():
    """Hashes of the pictures of the ads imported in the last month. A picture that comes again under another
    ad is a channel's banner or a re-posted ad, not a fresh photo of this property."""
    since = timezone.now() - timedelta(days=30)
    used = set()
    for data in ImportedPost.objects.filter(status__in=('published', 'review'), created_at__gte=since).values_list('data', flat=True):
        used.update((data or {}).get('photo_hashes') or [])
    return used


def save_photos(urls, used=()):
    """Download, look at, shrink and store the photos (not yet tied to a listing).
    Returns (ids, hashes, reused): pictures that are too small to show anything are left out, and so are
    pictures already seen under another ad - `reused` counts those."""
    from PIL import Image
    from .views import _compress_to_data_url
    ids, hashes, reused = [], [], 0
    for url in urls[:MAX_PHOTOS]:
        if not _allowed_photo(url):
            continue
        try:
            raw = http_get(url)
            digest = hashlib.sha1(raw).hexdigest()
            if digest in used or digest in hashes:
                reused += 1
                continue
            with Image.open(io.BytesIO(raw)) as picture:
                if min(picture.size) < MIN_PHOTO_SIDE:
                    continue
            data_url = _compress_to_data_url(io.BytesIO(raw))
        except Exception as exc:
            print(f'[import] photo skipped: {exc}')
            continue
        ids.append(ListingImage.objects.create(listing=None, image=data_url).id)
        hashes.append(digest)
    return ids, hashes, reused


# Which model of each service can look at a picture (IMPORT_VISION_MODEL overrides it; "off" switches it off).
VISION_MODELS = {'groq': 'qwen/qwen3.8-27b', 'openai': 'gpt-4o-mini', 'gemini': 'gemini-2.5-flash-lite'}
VISION_ASK = (
    'This picture comes from a housing ad. Answer with JSON only: {"property": true or false}. '
    "true if it shows the property: a building, a house from outside, a yard, a room or any interior, land, a floor plan. "
    "false if it is mainly text or a poster, an advertising banner, a logo, a screenshot, a portrait of a person, "
    "a car, or anything else that is not the property.")


def photo_shows_property(data_url):
    """True or False from a model that can see pictures; None when no such model can be asked."""
    found = ai.providers()
    if not found or cache.get('import_vision_rest'):
        return None
    provider = found[0]
    model = os.environ.get('IMPORT_VISION_MODEL', '').strip() or VISION_MODELS.get(provider['name'])
    if not model or model == 'off':
        return None
    payload = {'model': model, 'temperature': 0, 'max_tokens': 400, 'response_format': {'type': 'json_object'},
               'messages': [{'role': 'user', 'content': [
                   {'type': 'text', 'text': VISION_ASK}, {'type': 'image_url', 'image_url': {'url': data_url}}]}]}
    try:
        data = ai.post_json('/chat/completions', payload, timeout=60, provider=provider)
        answer = json.loads(ai._strip_fence(data['choices'][0]['message']['content'] or ''))
        if not isinstance(answer, dict) or not isinstance(answer.get('property'), bool):
            raise ValueError('unexpected answer')
        return answer['property']
    except (ai.AIError, KeyError, IndexError, TypeError, ValueError) as exc:
        print(f'[import] photo check skipped: {str(exc)[:200]}')
        # a model that is missing or not allowed for this key will not appear a minute later: rest longer
        gone = getattr(exc, 'status', None) in (400, 401, 403, 404)
        cache.set('import_vision_rest', 1, 60 * 60 if gone else 90)
        return None


# ------------------------------------------------------------------ 5. publishing
SOURCE_ROLE = "Telegram e'loni"


def publish(item):
    """Create the listing for an imported post from item.data. Returns the Listing."""
    f = item.data
    desc = f['desc'].rstrip()
    source_name = item.source.title or item.source.handle
    if not f.get('precise'):
        # the pin stands at the centre of the town or district, so the listing says where the place really is
        place = f.get('map_query') or f.get('address')
        desc += '\n\n' + (f"Manzil: {place}. " if place else '') + "Xaritada taxminiy joy ko'rsatilgan."
    desc += f"\n\nManba: Telegram, «{_tidy(source_name, 60)}» kanali."
    listing = Listing.objects.create(
        title=f['title'], desc=desc, price=str(f['price']), currency=f['currency'],
        district=f['district'] or 'Jizzax shahri', lat=f['lat'], lng=f['lng'],
        rooms=f.get('rooms'), area=f.get('area') or 0, floor=f.get('floor') or '—',
        type=ai.TYPE_KEYS[f['type_key']], type_key=f['type_key'], repair=f.get('repair') or '',
        condition=f.get('condition') or '', phone='+998' + f['phone'], seller=settings.SUPPORT_USERNAME,
        owner_role='Uy egasi' if f.get('owner') else SOURCE_ROLE, owner=bool(f.get('owner')),
        mortgage=bool(f.get('mortgage')), deal=f['deal'],
        vip=f.get('tier') == 'vip', top=f.get('tier') == 'top')
    ListingImage.objects.filter(id__in=f.get('image_ids') or [], listing__isnull=True).update(listing=listing)
    item.listing = listing
    item.status = 'published'
    item.published_at = timezone.now()
    item.save(update_fields=['listing', 'status', 'published_at', 'data', 'reasons'])
    return listing


def drop_photos(item):
    ListingImage.objects.filter(id__in=(item.data or {}).get('image_ids') or [], listing__isnull=True).delete()


def expire_old():
    """Auto-published listings do not stay forever: nobody tells the site when such a property is sold."""
    cutoff = timezone.now() - timedelta(days=keep_days())
    gone = 0
    for item in ImportedPost.objects.filter(status='published', published_at__lt=cutoff).select_related('listing'):
        if item.listing:
            item.listing.delete()
        item.status = 'expired'
        item.listing = None
        item.save(update_fields=['status', 'listing'])
        gone += 1
    return gone


# ------------------------------------------------------------------ 6. one run
# The site runs as several worker processes, so "a run is going on" is kept in the database, where all of
# them see it. The lock frees itself after 20 minutes in case a run dies half-way.
_STAMP = '%Y-%m-%dT%H:%M:%S'


def _take_lock():
    now = timezone.now()
    SiteSetting.objects.get_or_create(key='import_lock', defaults={'value': ''})
    return SiteSetting.objects.filter(key='import_lock', value__lt=now.strftime(_STAMP)).update(
        value=(now + timedelta(minutes=20)).strftime(_STAMP)) == 1


def _extend_lock():
    """A run over many channels may take longer than the lock lasts; each channel starts the clock again."""
    SiteSetting.objects.filter(key='import_lock').exclude(value='').update(
        value=(timezone.now() + timedelta(minutes=20)).strftime(_STAMP))


def _release_lock():
    SiteSetting.objects.filter(key='import_lock').update(value='')


def is_running():
    return SiteSetting.get('import_lock', '') > timezone.now().strftime(_STAMP)


def site_checks(f):
    """The checks the site runs on every listing (scam wording, links, a price far from similar listings, a
    text copied from another seller) - run here before the ad is published instead of after."""
    draft = Listing(title=f['title'], desc=f['desc'], price=str(f['price']), currency=f['currency'],
                    district=f['district'] or 'Jizzax shahri', deal=f['deal'], type_key=f['type_key'],
                    rooms=f.get('rooms'), area=f.get('area') or 0, seller=settings.SUPPORT_USERNAME)
    try:
        return ai.rule_checks(draft)
    except Exception as exc:
        print(f'[import] site checks skipped: {exc}')
        return []


def process_post(source, post, dry_run=False):
    """Decide what one new post becomes. Returns (status, fields, reasons). Raises ai.AIError when the AI
    cannot be asked (the post is then left for the next run)."""
    text = post['text']
    if not worth_asking(text):
        return 'skipped', {}, ["Uy-joy e'loni emas"]
    raw = extract(text)
    if not raw.get('is_listing'):
        return 'skipped', {}, ["Uy-joy e'loni emas"]
    # The AI alone is not trusted with "this is somewhere else": it said so about short local posts that
    # name no town at all. The post itself has to name another city or region.
    if raw.get('in_region') is False and ELSEWHERE_RE.search(text):
        return 'skipped', {}, ["Jizzax viloyatidan tashqarida"]
    f, reasons = normalize(raw, text, channel_district(source))
    fp = fingerprint(f)
    if is_duplicate(f, fp):
        return 'duplicate', f, ["Bu e'lon allaqachon bor"]
    lat, lng, precise = locate(f)
    f.update(lat=round(lat, 6), lng=round(lng, 6), precise=precise)
    if not precise and not (loose_map() and f['district'] and (f['map_query'] or f['address'])):
        reasons.append("Aniq manzil xaritadan topilmadi (tuman markaziga qo'yildi)")
    f['image_ids'], f['photo_hashes'], reused = ([], [], 0) if dry_run else save_photos(post['photos'], used_photo_hashes())
    if not post['photos']:
        reasons.append("Rasm yo'q" + (" (faqat video)" if post.get('has_video') else ''))
    elif not dry_run and not f['image_ids']:
        reasons.append("Rasmlari boshqa e'londa ishlatilgan" if reused else "Yaroqli rasm yo'q (yuklanmadi yoki juda kichik)")
    if not reasons:
        reasons += site_checks(f)
    # The last look, only at ads that passed everything else: does the first picture show the property at all?
    if not reasons and not dry_run:
        cover = ListingImage.objects.filter(id=f['image_ids'][0]).first()
        seen = photo_shows_property(cover.image) if cover else None
        f['photo_check'] = {True: 'ok', False: 'not_property', None: 'unchecked'}[seen]
        if seen is False:
            reasons.append("Birinchi rasm uy-joy rasmi emas (AI rasmni ko'rib chiqdi)")
    return ('review' if reasons else 'published'), f, reasons


def next_auto_tier():
    """The tier of the next ad the importer publishes by itself: such ads are complete, so they go out as
    TOP, and every third of them as VIP (the site owner's rule)."""
    count = _as_int(SiteSetting.get('import_tier_count', '0'), 0, 10 ** 9) or 0
    SiteSetting.put('import_tier_count', str(count + 1))
    return 'vip' if (count + 1) % 3 == 0 else 'top'


def run(handles=None, dry_run=False, log=None, max_ai=None, max_publish=None):
    """Read every active source once. Returns a summary dict."""
    log = log or (lambda *a: None)
    summary = {'ok': True, 'seen': 0, 'new': 0, 'published': 0, 'review': 0, 'skipped': 0, 'duplicate': 0,
               'expired': 0, 'errors': []}
    if not ai.configured():
        return dict(summary, ok=False, errors=[ai.NOT_CONFIGURED])
    if not dry_run and not _take_lock():
        return dict(summary, ok=False, errors=["Import hozir ishlayapti."])
    try:
        if not dry_run:
            summary['expired'] = expire_old()
        budget = max_ai if max_ai is not None else ai_per_run()
        quota = max_publish if max_publish is not None else publish_per_run()
        last_ai = 0
        cutoff = timezone.now() - timedelta(days=max_age_days())
        sources = ImportSource.objects.filter(active=True)
        if handles:
            sources = sources.filter(handle__in=handles)

        def handle_post(source, post):
            """Decide and save one post. False when the AI cannot be asked (the post stays for the next run)."""
            try:
                status, f, reasons = process_post(source, post, dry_run=dry_run)
            except ai.AIError as exc:
                summary['errors'].append(f'AI: {exc}')
                log(f'  AI is not answering ({exc}) - stopping; unread posts stay for the next run')
                return False
            except Exception as exc:     # one odd post must not stop the rest; it is tried again next run
                summary['errors'].append(f'{source.handle}/{post["id"]}: {exc}'[:200])
                return True
            summary['new'] += 1
            summary[status] += 1
            log(f'  {source.handle}/{post["id"]}: {status}' + (f' - {f.get("title", "")}' if f else '')
                + (f' [{"; ".join(reasons)}]' if reasons and status != 'published' else ''))
            if dry_run:
                return True
            item = ImportedPost.objects.create(
                source=source, external_id=str(post['id']), url=post['url'], text=post['text'][:4000],
                posted_at=post['posted_at'], status='review' if status == 'published' else status,
                reasons=reasons, data=f, fingerprint=fingerprint(f) if f.get('phone') else '')
            if status == 'published':
                item.data['tier'] = next_auto_tier()
                publish(item)
            return True

        # First every channel is read. Posts that are plainly not about housing cost no AI question and are
        # put aside at once; the housing ads of all channels go into one line.
        waiting = []
        for source in sources:
            error = ''
            if not dry_run:
                _extend_lock()
            try:
                channel = read_channel(source.handle, since=cutoff, pages=max_pages())
            except (OSError, ImportError_) as exc:
                error = str(exc)[:300]
                summary['errors'].append(f'{source.handle}: {error}')
                channel = {'title': '', 'posts': []}
            if channel['title']:
                source.title = channel['title'][:200]     # listings published below name the channel
            posts = sorted(channel['posts'], key=lambda p: p['id'])
            summary['seen'] += len(posts)
            known = set(ImportedPost.objects.filter(source=source, external_id__in=[str(p['id']) for p in posts])
                        .values_list('external_id', flat=True))
            for post in posts:
                if str(post['id']) in known or not post['posted_at'] or post['posted_at'] < cutoff:
                    continue
                if worth_asking(post['text']):
                    waiting.append((source, post))
                else:
                    handle_post(source, post)
            if not dry_run:
                ImportSource.objects.filter(pk=source.pk).update(
                    last_run_at=timezone.now(), last_error=error,
                    last_post_id=max([source.last_post_id] + [p['id'] for p in posts]),
                    **({'title': channel['title'][:200]} if channel['title'] else {}))

        # Then the ads are taken newest first, whichever channel they are from, until this run has published
        # its share. The rest stay unread for the next run, so the site fills steadily instead of in one burst.
        waiting.sort(key=lambda pair: pair[1]['posted_at'], reverse=True)
        for source, post in waiting:
            if summary['published'] >= quota or budget <= 0:
                log(f'  {len(waiting) - waiting.index((source, post))} housing posts left for the next run')
                break
            budget -= 1
            # The free AI counts tokens per minute and one post takes about a quarter of that allowance,
            # so the questions are spread out rather than sent one after another.
            wait = ai_gap() - (time.time() - last_ai)
            if wait > 0 and last_ai:
                time.sleep(wait)
            last_ai = time.time()
            if not dry_run:
                _extend_lock()
            if not handle_post(source, post):
                break
        if not dry_run:
            SiteSetting.put('import_last_run', json.dumps(dict(summary, at=timezone.now().isoformat())))
    finally:
        if not dry_run:
            _release_lock()
    return summary


def run_in_background():
    def work():
        try:
            run()
        except Exception as exc:
            print(f'[import] run failed: {exc}')
        finally:
            close_old_connections()
    threading.Thread(target=work, daemon=True).start()


def maybe_run_in_background():
    """Called from a busy page: starts a run when the last one is older than IMPORT_EVERY_HOURS. This host has
    no scheduler of its own, so regular visits are what keep the importer going."""
    hours = every_hours()
    if hours <= 0 or 'test' in sys.argv or cache.get('import_checked'):
        return
    cache.set('import_checked', 1, 60 * 10)
    try:
        if SiteSetting.get('import_auto', '1') != '1' or not ai.configured() or not ImportSource.objects.filter(active=True).exists():
            return
        last = json.loads(SiteSetting.get('import_last_run', '') or '{}').get('at')
        last = parse_datetime(last) if last else None
        if last and timezone.now() - last < timedelta(hours=hours):
            return
    except Exception as exc:
        print(f'[import] auto-run check failed: {exc}')
        return
    run_in_background()


# ------------------------------------------------------------------ 7. admin panel
EDITABLE = ('title', 'desc', 'price', 'currency', 'district', 'phone', 'rooms', 'area')


def _item_json(item, with_photo=True):
    f = item.data or {}
    photo = ''
    if with_photo and f.get('image_ids'):
        first = ListingImage.objects.filter(id__in=f['image_ids']).order_by('id').first()
        photo = first.image if first else ''
    return {'id': item.id, 'status': item.status, 'url': item.url, 'source': item.source.title or item.source.handle,
            'text': item.text[:1500], 'reasons': item.reasons, 'postedAt': item.posted_at, 'createdAt': item.created_at,
            'listingId': item.listing_id, 'photo': photo, 'photoCount': len(f.get('image_ids') or []),
            'fields': {k: f.get(k) for k in EDITABLE + ('deal', 'type_key', 'address', 'precise')}}


@api_view(['GET'])
@permission_classes([IsAdminUser])
def admin_imports(request):
    queue = ImportedPost.objects.filter(status='review').select_related('source').order_by('-created_at')[:60]
    recent = (ImportedPost.objects.exclude(status__in=('review', 'skipped')).select_related('source')
              .order_by('-created_at')[:30])
    try:
        last_run = json.loads(SiteSetting.get('import_last_run', '') or 'null')
    except ValueError:
        last_run = None
    return Response({
        'aiConfigured': ai.configured(), 'auto': SiteSetting.get('import_auto', '1') == '1' and every_hours() > 0,
        'everyHours': every_hours(), 'keepDays': keep_days(), 'maxAgeDays': max_age_days(), 'looseMap': loose_map(),
        'publishPerRun': publish_per_run(),
        'running': is_running(),
        'lastRun': last_run, 'districts': ai.DISTRICTS,
        'sources': [{'id': s.id, 'handle': s.handle, 'title': s.title, 'active': s.active, 'lastRunAt': s.last_run_at,
                     'lastError': s.last_error, 'published': s.posts.filter(status='published').count(),
                     'review': s.posts.filter(status='review').count()} for s in ImportSource.objects.order_by('id')],
        'queue': [_item_json(i) for i in queue],
        'recent': [_item_json(i, with_photo=False) for i in recent],
    })


@api_view(['POST'])
@permission_classes([IsAdminUser])
def admin_import_source(request):
    """Add a channel, or switch one on/off, or remove it: {'handle'} | {'id', 'active'} | {'id', 'delete': true}."""
    if request.data.get('id'):
        source = ImportSource.objects.filter(pk=request.data.get('id')).first()
        if not source:
            return Response({'ok': False, 'error': "Manba topilmadi."}, status=404)
        if request.data.get('delete'):
            for item in source.posts.filter(status='review'):
                drop_photos(item)
            source.delete()
        else:
            source.active = bool(request.data.get('active'))
            source.save(update_fields=['active'])
        return Response({'ok': True})
    handle = clean_handle(request.data.get('handle'))
    if not handle:
        return Response({'ok': False, 'error': "Kanal nomini yozing: masalan @jizzax_uy yoki t.me/jizzax_uy"}, status=400)
    if ImportSource.objects.filter(handle__iexact=handle).exists():
        return Response({'ok': False, 'error': "Bu kanal allaqachon qo'shilgan."}, status=400)
    try:
        channel = read_channel(handle)
    except (OSError, ImportError_) as exc:
        return Response({'ok': False, 'error': f"Kanalni o'qib bo'lmadi: {exc}"}, status=400)
    if not channel['posts']:
        return Response({'ok': False, 'error': "Bu kanalning postlari ochiq ko'rinmaydi (yopiq kanal yoki guruh)."}, status=400)
    source = ImportSource.objects.create(handle=handle, title=channel['title'][:200])
    return Response({'ok': True, 'id': source.id, 'title': source.title})


@api_view(['POST'])
@permission_classes([IsAdminUser])
def admin_import_run(request):
    if 'auto' in request.data:
        SiteSetting.put('import_auto', '1' if request.data.get('auto') else '0')
        return Response({'ok': True})
    if 'looseMap' in request.data:
        SiteSetting.put('import_loose_map', '1' if request.data.get('looseMap') else '0')
        return Response({'ok': True})
    if not ai.configured():
        return Response({'ok': False, 'error': "AI ulanmagan - import AI siz ishlamaydi."}, status=400)
    if is_running():
        return Response({'ok': False, 'error': "Import hozir ishlayapti, biroz kuting."}, status=400)
    if not ImportSource.objects.filter(active=True).exists():
        return Response({'ok': False, 'error': "Avval kamida bitta kanal qo'shing."}, status=400)
    run_in_background()
    return Response({'ok': True})


@api_view(['POST'])
@permission_classes([IsAdminUser])
def admin_import_decide(request, item_id):
    """The admin's word on a waiting post: 'publish' (with the fields as corrected in the panel) or 'reject'."""
    item = ImportedPost.objects.filter(pk=item_id, status='review').select_related('source').first()
    if not item:
        return Response({'ok': False, 'error': "Bu post navbatda yo'q."}, status=404)
    decision = request.data.get('decision')
    if decision == 'reject':
        drop_photos(item)
        item.status = 'rejected'
        item.save(update_fields=['status'])
        return Response({'ok': True})
    if decision != 'publish':
        return Response({'ok': False, 'error': "Noto'g'ri qaror."}, status=400)
    f = dict(item.data or {})
    sent = request.data.get('fields') or {}
    if 'title' in sent:
        f['title'] = _tidy(sent.get('title'), 100)
    if 'desc' in sent:
        f['desc'] = _tidy(str(sent.get('desc') or '').replace('\n', ' '), 1500)
    if 'price' in sent:
        f['price'] = _as_int(ai.parse_price(sent.get('price')) or 0, 1, 10 ** 12)
    if sent.get('currency') in ('ye', 'uzs'):
        f['currency'] = sent['currency']
    if 'district' in sent and sent.get('district') in ai.DISTRICTS and sent['district'] != f.get('district'):
        f['district'] = sent['district']
        f.pop('lat', None)      # the place has to be looked up again for the new district
    if 'phone' in sent:
        found = phones_in(str(sent.get('phone') or ''))
        f['phone'] = found[0] if found else ''
    if 'rooms' in sent:
        f['rooms'] = _as_int(sent.get('rooms'), 1, 30)
    if 'area' in sent:
        f['area'] = _as_int(sent.get('area'), 5, 100000) or 0
    # an ad that needed a person's look goes out as an ordinary one unless the admin picks TOP or VIP
    f['tier'] = sent.get('tier') if sent.get('tier') in ('top', 'vip') else 'regular'
    missing = [name for name, ok in (("sarlavha", len(f.get('title') or '') >= 5), ("narx", f.get('price')),
                                     ("telefon", f.get('phone')), ("tuman", f.get('district'))) if not ok]
    if missing:
        return Response({'ok': False, 'error': "To'ldiring: " + ', '.join(missing) + '.'}, status=400)
    if not f.get('desc'):
        f['desc'] = compose_desc(f)
    if f.get('lat') is None or f.get('lng') is None:
        lat, lng, precise = locate(f)
        f.update(lat=round(lat, 6), lng=round(lng, 6), precise=precise)
    item.data = f
    item.fingerprint = fingerprint(f)
    item.reasons = []
    listing = publish(item)
    ImportedPost.objects.filter(pk=item.pk).update(fingerprint=item.fingerprint)
    return Response({'ok': True, 'listingId': listing.id})
