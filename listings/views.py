import datetime
import io
import json
import os
import random
import re
import urllib.error
import urllib.parse
import urllib.request

import stripe
from django.conf import settings
from django.http import JsonResponse, HttpResponse
from django.shortcuts import render
from django.contrib.auth import authenticate, login, logout
from django.views.decorators.csrf import ensure_csrf_cookie, csrf_exempt
from django.views.decorators.cache import never_cache
from django.utils import timezone
from django.utils.decorators import method_decorator
from rest_framework import viewsets
from rest_framework.decorators import action, api_view, permission_classes, throttle_classes
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import AllowAny, IsAdminUser, SAFE_METHODS
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from django.db.models import Q, F, Sum, Count, Prefetch
from django.db.models.signals import post_delete
from django.dispatch import receiver
from .models import (
    Listing, ListingImage, VoiceNote, Like, Profile, PendingListingPayment, PendingBalanceTopup,
    Visitor, VisitDay, SiteSetting,
    Message, TelegramVerification, TIER_LIFECYCLE, normalize_phone, SoldListingRecord,
    VerificationRequest, PaymentEvent, TierDiscount, CadastreCheck,
)
from .serializers import ListingSerializer, ProfileSerializer, MessageSerializer
from . import social
from . import uzpay

try:
    # iPhones save photos as HEIC/HEIF by default, which stock Pillow
    # can't open - without this, every HEIC upload silently failed
    # (caught in _compress_to_data_url's caller, logged, skipped) and
    # the listing would end up with fewer/no photos with no clear error
    # shown to the user. This registers a Pillow plugin so Image.open()
    # in _compress_to_data_url() below just handles .heic/.heif files
    # transparently, same as jpg/png.
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pass


# =========================================================
# WHO IS MAKING THIS REQUEST
# =========================================================
# A site user (Profile) is identified by the server-side session set at
# login/sign-up - never by a username/profile_id the browser sends in the
# request body, which anyone could fake.

SESSION_PROFILE_KEY = 'profile_id'


def _login_profile(request, profile):
    # New session key on login (blocks session fixation); anything already
    # in the session, e.g. an admin login, is kept.
    request.session.cycle_key()
    request.session[SESSION_PROFILE_KEY] = profile.id


def _session_profile(request):
    profile_id = request.session.get(SESSION_PROFILE_KEY)
    if not profile_id:
        return None
    return Profile.objects.filter(id=profile_id).first()


def _is_admin(request):
    user = getattr(request, 'user', None)
    return bool(user and user.is_authenticated and user.is_staff)


def _require_profile(request):
    """(profile, None) for a logged-in user, else (None, 401 Response).

    DRF only checks CSRF for logged-in *Django* users (the admin), not for
    our Profile session, so writes are checked here explicitly."""
    if request.method not in SAFE_METHODS:
        SessionAuthentication().enforce_csrf(request)
    profile = _session_profile(request)
    if profile is None:
        return None, Response({'ok': False, 'error': "Avval tizimga kiring."}, status=401)
    return profile, None


def _clean_text(value):
    """Strip '<' and '>' from user-typed text. Listing titles, names, etc.
    are put into the page as HTML in many places, so without this anyone
    could post a listing whose title runs JavaScript in every visitor's
    browser."""
    return str(value or '').replace('<', '').replace('>', '')


def _spend_balance(profile, amount_cents):
    """Take amount_cents off the profile's balance in one conditional
    UPDATE, so two requests at once can't both spend the same money.
    False (nothing changed) if the balance is too low."""
    return Profile.objects.filter(pk=profile.pk, balance_cents__gte=amount_cents).update(
        balance_cents=F('balance_cents') - amount_cents) == 1


def sweep_expired_listings():
    """
    Steps every listing through its tier lifecycle (see TIER_LIFECYCLE):
    once the current stage's day count has elapsed, either drop it to
    the next stage (vip->top->regular) or, at the final stage, delete it
    outright. No background worker exists on this host, so this is
    called opportunistically from cheap, frequently-hit endpoints
    (the homepage and the listings list) instead - correctness doesn't
    depend on exact timing, only on it running at least every few
    minutes, which the keep-alive ping already guarantees.
    """
    from django.utils import timezone
    now = timezone.now()
    # Moving TOP/VIP down a stage and deleting expired listings is switched
    # off for now (asked by the site owner) - posting still shows how many
    # days each tier lasts, it just doesn't happen yet. Turn back on with
    # SiteSetting listing_expiry_enabled = '1'.
    expiry_on = SiteSetting.get('listing_expiry_enabled', '0') == '1'
    for listing in Listing.objects.all():
        if not expiry_on and not listing.sold:
            continue
        if listing.sold:
            # mark_sold() deletes a listing on the spot now, so this
            # should never actually be hit - kept as a safety net in case
            # a listing ever ends up sold=True without being deleted.
            listing.delete()
            continue

        stages = TIER_LIFECYCLE.get(listing.posted_tier, TIER_LIFECYCLE['regular'])
        stage = listing.current_stage()
        stage_index = next((i for i, (s, _d) in enumerate(stages) if s == stage), None)
        if stage_index is None:
            continue
        _stage_name, duration_days = stages[stage_index]
        if now < listing.stage_started_at + datetime.timedelta(days=duration_days):
            continue  # this stage hasn't run its course yet
        if stage_index + 1 < len(stages):
            next_stage, _ = stages[stage_index + 1]
            listing.vip = (next_stage == 'vip')
            listing.top = (next_stage == 'top')
            listing.stage_started_at = now
            listing.save(update_fields=['vip', 'top', 'stage_started_at'])
        else:
            listing.delete()


@never_cache
@ensure_csrf_cookie
def index(request):
    # ensure_csrf_cookie guarantees the csrftoken cookie is set on first
    # page load, so the admin login/logout/delete requests below can send
    # a valid X-CSRFToken header. Also doubles as the periodic trigger for
    # sweep_expired_listings() - the keep-alive ping hits this every few
    # minutes, which is all the timing precision that needs.
    # @never_cache: the HTML shell itself was never told not to be
    # cached, so a browser could (heuristically, or via back/forward
    # navigation) serve a stale copy of THIS page - which then keeps
    # referencing whatever OLD hashed static/js/*.css file names it had
    # baked in at the time, so every fix after that point stays
    # invisible until a hard refresh or private window. The hashed
    # static files themselves are still cached aggressively and safely
    # (a content change gives them a new hash/URL) - only this shell
    # needs to always be re-fetched fresh.
    try:
        sweep_expired_listings()
    except Exception as exc:
        print(f'[sweep_expired_listings] failed: {exc}')
    try:
        from . import translate
        translate.retry_missing()
    except Exception as exc:
        print(f'[translate.retry_missing] failed: {exc}')
    try:
        social.retry_missing_instagram()
    except Exception as exc:
        print(f'[social.retry_missing_instagram] failed: {exc}')
    return render(request, 'index.html', {'google_client_id': settings.GOOGLE_CLIENT_ID,
                                          'site_base_url': settings.SITE_BASE_URL.rstrip('/'),
                                          'seo_links': _seo_links(Listing.objects.filter(sold=False, is_wanted=False))})


# ---------------------------------------------------------------- pages for search engines
# The site is one JavaScript page, and a search engine ranks pages. These give it a page of its own, with its
# own address, title and text, for what people actually type: "Jizzaxda kvartira ijaraga" and so on. For a
# visitor each is the home page with that filter already switched on.
#   slug: (deal, type_key or None, heading, what the listings are - for the description)
SEO_PAGES = {
    'kvartira-ijara': ('ijara', 'kvartira', "Jizzaxda kvartira ijaraga", "ijaraga beriladigan kvartiralar"),
    'kvartira-sotiladi': ('sotuv', 'kvartira', "Jizzaxda kvartira sotiladi", "sotiladigan kvartiralar"),
    'hovli-sotiladi': ('sotuv', 'hovli', "Jizzaxda hovli sotiladi", "sotiladigan hovli va dachalar"),
    'hovli-ijara': ('ijara', 'hovli', "Jizzaxda hovli ijaraga", "ijaraga beriladigan hovlilar"),
    'yer-sotiladi': ('sotuv', 'yer', "Jizzaxda yer sotiladi", "sotiladigan yer uchastkalari"),
    'tijorat-ijara': ('ijara', 'tijorat', "Jizzaxda do'kon va ofis ijaraga", "ijaraga beriladigan do'kon, ofis va boshqa tijorat binolari"),
    'tijorat-sotiladi': ('sotuv', 'tijorat', "Jizzaxda tijorat binosi sotiladi", "sotiladigan do'kon, ofis va boshqa tijorat binolari"),
    'kunlik-ijara': ('kunlik', None, "Jizzaxda kunlik ijara", "kunlik ijaraga beriladigan uy va kvartiralar"),
}
_CURRENCY_WORDS = {'ye': "y.e", 'usd': 'USD', 'uzs': "so'm"}


def _seo_links(queryset, limit=60):
    """[{id, title, price}] - the plain links a crawler without JavaScript follows to the listings."""
    rows = queryset.order_by('-created_at').values_list('id', 'title', 'price', 'currency', 'district')[:limit]
    return [{'id': i, 'title': title, 'price': f"{price} {_CURRENCY_WORDS.get(currency, '')}".strip(), 'district': district}
            for i, title, price, currency, district in rows]


def _json_ld(data):
    """A dict as the text of a <script type="application/ld+json"> block, safe to put into the page."""
    from django.utils.safestring import mark_safe
    return mark_safe(json.dumps(data, ensure_ascii=False).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026'))


def _listing_json_ld(listing, url, photo_ids, base):
    kind = {'kvartira': 'Apartment', 'hovli': 'House', 'yer': 'Landform'}.get(listing.type_key, 'Place')
    place = {'@type': kind, 'name': listing.title,
             'address': {'@type': 'PostalAddress', 'addressLocality': listing.district,
                         'addressRegion': 'Jizzax viloyati', 'addressCountry': 'UZ'},
             'geo': {'@type': 'GeoCoordinates', 'latitude': listing.lat, 'longitude': listing.lng}}
    if listing.rooms and kind in ('Apartment', 'House'):
        place['numberOfRooms'] = listing.rooms
    if listing.area and kind in ('Apartment', 'House'):
        place['floorSize'] = {'@type': 'QuantitativeValue', 'value': listing.area, 'unitCode': 'MTK'}
    data = {'@context': 'https://schema.org', '@type': 'RealEstateListing', 'name': listing.title, 'url': url,
            'description': (listing.desc or '').split('\n\nManba:')[0][:500],
            'datePosted': listing.created_at.date().isoformat(), 'about': place}
    if photo_ids:
        data['image'] = [f'{base}/photo/{i}.jpg' for i in photo_ids[:6]]
    from . import ai
    price = ai.parse_price(listing.price)
    if price and not listing.is_wanted:
        data['offers'] = {'@type': 'Offer', 'price': price, 'priceCurrency': 'UZS' if listing.currency == 'uzs' else 'USD',
                          'availability': 'https://schema.org/InStock', 'url': url,
                          'businessFunction': 'http://purl.org/goodrelations/v1#' + ('Sell' if listing.deal == 'sotuv' else 'LeaseOut')}
    return _json_ld(data)


@never_cache
@ensure_csrf_cookie
def category_page(request, slug):
    """/jizzax/<slug>: the home page with one filter on, and a title, description, heading and list of links of
    its own (see SEO_PAGES). An unknown slug is the ordinary home page."""
    if slug not in SEO_PAGES:
        return index(request)
    deal, type_key, heading, what = SEO_PAGES[slug]
    base = settings.SITE_BASE_URL.rstrip('/')
    found = Listing.objects.filter(sold=False, is_wanted=False, deal=deal)
    if type_key:
        found = found.filter(type_key=type_key)
    links = _seo_links(found)
    count = found.count()
    url = f'{base}/jizzax/{slug}'
    ctx = {'google_client_id': settings.GOOGLE_CLIENT_ID, 'site_base_url': base,
           'og_title': f"{heading} — e'lonlar | Jizzax-Joy", 'og_url': url,
           'og_description': (f"Jizzax shahri va tumanlarida {what}: narxi, rasmlari, xaritadagi joyi va egasining telefoni. "
                              + (f"Hozir {count} ta e'lon bor." if count else "Yangi e'lonlar har kuni qo'shiladi.")),
           'seo_h1': heading, 'seo_deal': deal, 'seo_type': type_key or '', 'seo_links': links,
           'seo_json_ld': _json_ld({
               '@context': 'https://schema.org', '@type': 'ItemList', 'name': heading, 'url': url, 'numberOfItems': count,
               'itemListElement': [{'@type': 'ListItem', 'position': n, 'url': f"{base}/elon/{row['id']}", 'name': row['title']}
                                   for n, row in enumerate(links, 1)]})}
    return render(request, 'index.html', ctx)


@never_cache
@ensure_csrf_cookie
def listing_page(request, listing_id):
    """Same SPA shell as index(), but with per-listing Open Graph tags so a
    shared /elon/<id> link previews with the listing's photo, title and
    price in Telegram/Instagram/WhatsApp. Unknown ids fall back to the
    normal shell (the SPA shows its own not-found state)."""
    ctx = {'google_client_id': settings.GOOGLE_CLIENT_ID,
           'site_base_url': settings.SITE_BASE_URL.rstrip('/')}
    try:
        listing = Listing.objects.get(pk=listing_id)
        currency = {'ye': "y.e", 'usd': 'USD', 'uzs': "so'm"}.get(listing.currency, '')
        parts = [f"{listing.price} {currency}".strip(), listing.district]
        if listing.rooms:
            parts.append(f"{listing.rooms} xona")
        if listing.area:
            parts.append(f"{listing.area} m²")
        ctx['og_title'] = f"{listing.title} - Jizzax-Joy"
        # what a search result shows under the title: the key numbers, then the start of the description
        text = ' '.join((listing.desc or '').split('\n\nManba:')[0].split())
        ctx['og_description'] = (' | '.join(p for p in parts if p) + ('. ' + text if text else ''))[:300]
        # Also the page's canonical URL - always on the public domain, even
        # when the page was opened via the bare server IP.
        ctx['og_url'] = f"{settings.SITE_BASE_URL.rstrip('/')}/elon/{listing.id}"
        photo_ids = list(listing.images.order_by('id').values_list('id', flat=True))
        if photo_ids:
            ctx['og_image'] = request.build_absolute_uri(f'/og/listing/{listing.id}.jpg')
        # the listing itself as plain HTML and as structured data, for crawlers that do not run the page's script
        ctx['seo_listing'] = {'title': listing.title, 'desc': listing.desc, 'price': parts[0], 'district': listing.district,
                              'photos': [f'/photo/{i}.jpg' for i in photo_ids[:3]]}
        ctx['seo_json_ld'] = _listing_json_ld(listing, ctx['og_url'], photo_ids, settings.SITE_BASE_URL.rstrip('/'))
    except Listing.DoesNotExist:
        pass
    return render(request, 'index.html', ctx)


def listing_instagram_image(request, listing_id, index):
    """The listing's index-th photo reshaped to a 4:5 frame - the URL
    Instagram downloads each photo from when auto-posting (social.py)."""
    data = social.instagram_image_bytes(listing_id, index)
    if data is None:
        return HttpResponse(status=404)
    response = HttpResponse(data, content_type='image/jpeg')
    response['Cache-Control'] = 'public, max-age=3600'
    return response


def listing_og_image(request, listing_id):
    """First photo of a listing as a real image file (photos live in the DB
    as base64 data: URIs), for link-preview crawlers."""
    import base64
    first = ListingImage.objects.filter(listing_id=listing_id).order_by('id').first()
    if not first or not first.image.startswith('data:') or ',' not in first.image:
        return HttpResponse(status=404)
    header, b64 = first.image.split(',', 1)
    content_type = header[5:].split(';')[0] or 'image/jpeg'
    try:
        data = base64.b64decode(b64)
    except Exception:
        return HttpResponse(status=404)
    response = HttpResponse(data, content_type=content_type)
    response['Cache-Control'] = 'public, max-age=3600'
    return response


THUMB_SIDE = 640


def _data_uri_bytes(data_uri):
    """(content_type, bytes) of a base64 data: URI, or (None, None)."""
    import base64
    if not data_uri.startswith('data:') or ',' not in data_uri:
        return None, None
    header, b64 = data_uri.split(',', 1)
    try:
        return header[5:].split(';')[0] or 'image/jpeg', base64.b64decode(b64)
    except Exception:
        return None, None


def listing_photo(request, image_id, small=None):
    """One listing photo as a real image file: /photo/<id>.jpg, or /photo/<id>-s.jpg for the small copy shown on
    listing cards. A photo never changes once stored, so browsers are told to keep it for good - a returning
    visitor downloads nothing twice. Photos not (yet) tied to a listing are not served."""
    fields = ('id', 'thumb') if small else ('id', 'image')
    photo = ListingImage.objects.filter(pk=image_id, listing__isnull=False).only(*fields).first()
    if not photo:
        return HttpResponse(status=404)
    if small and not photo.thumb:
        # first request for the small copy: make it from the full picture and keep it
        try:
            photo.thumb = _compress_to_data_url(
                io.BytesIO(_data_uri_bytes(ListingImage.objects.values_list('image', flat=True).get(pk=image_id))[1]),
                max_dim=THUMB_SIDE, quality=68)
            ListingImage.objects.filter(pk=image_id).update(thumb=photo.thumb)
        except Exception as exc:
            print(f'[listing_photo] small copy of {image_id} failed: {exc}')
            return listing_photo(request, image_id)
    content_type, data = _data_uri_bytes(photo.thumb if small else photo.image)
    if data is None:
        return HttpResponse(status=404)
    response = HttpResponse(data, content_type=content_type)
    response['Cache-Control'] = 'public, max-age=31536000, immutable'
    return response


def robots_txt(request):
    # '/panel/' is the hidden admin-login entry point (same SPA page as
    # '/', just auto-opens the login modal) - not something that should
    # ever show up in search results, so it's kept out of the crawl.
    lines = [
        'User-agent: *',
        'Allow: /',
        'Disallow: /panel/',
        f"Sitemap: {settings.SITE_BASE_URL.rstrip('/')}/sitemap.xml",
    ]
    return HttpResponse('\n'.join(lines), content_type='text/plain')


# Site icons at fixed root URLs (not hashed /static/ ones): Google and
# browsers ask for /favicon.ico on their own, and Google wants a stable,
# crawlable icon URL to show next to the site in search results.
_SITE_ICONS = {
    'favicon.ico': 'image/x-icon',
    'favicon.svg': 'image/svg+xml',
    'favicon-48.png': 'image/png',
    'favicon-96.png': 'image/png',
    'favicon-192.png': 'image/png',
    'favicon-512.png': 'image/png',
    'apple-touch-icon.png': 'image/png',
    'maskable-192.png': 'image/png',
    'maskable-512.png': 'image/png',
}


def site_icon(request, name):
    content_type = _SITE_ICONS.get(name)
    if not content_type:
        return HttpResponse(status=404)
    with open(settings.BASE_DIR / 'static' / 'icons' / name, 'rb') as fh:
        response = HttpResponse(fh.read(), content_type=content_type)
    response['Cache-Control'] = 'public, max-age=604800'
    return response


def web_manifest(request):
    """Makes the site an installable app (Android/iPhone "add to home
    screen") and is what the Play Store Android app (a Trusted Web
    Activity wrapping this site) is built from."""
    manifest = {
        'id': '/',
        'name': "Jizzax-Joy — uy-joy e'lonlari",
        'short_name': 'Jizzax-Joy',
        'description': "Jizzax viloyati bo'ylab kvartira, hovli, tijorat binosi va yer e'lonlari.",
        'lang': 'uz',
        'start_url': '/',
        'scope': '/',
        'display': 'standalone',
        'orientation': 'portrait',
        'background_color': '#F3F4F6',
        'theme_color': '#0B3D91',
        'categories': ['lifestyle', 'shopping'],
        'icons': [
            {'src': '/favicon-192.png', 'sizes': '192x192', 'type': 'image/png', 'purpose': 'any'},
            {'src': '/favicon-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any'},
            {'src': '/maskable-192.png', 'sizes': '192x192', 'type': 'image/png', 'purpose': 'maskable'},
            {'src': '/maskable-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'maskable'},
        ],
    }
    response = JsonResponse(manifest, json_dumps_params={'ensure_ascii': False})
    response['Content-Type'] = 'application/manifest+json'
    response['Cache-Control'] = 'public, max-age=3600'
    return response


# Network-first, so the site always shows fresh listings; the only thing
# it adds is a friendly page instead of the browser's own error screen
# when there's no internet (opening the installed app offline), and
# caching of the content-hashed /static/ files for faster loads.
_SERVICE_WORKER_JS = """
const STATIC_CACHE = 'jj-static-v1';
const OFFLINE_HTML = '<!doctype html><html lang="uz"><head><meta charset="utf-8">' +
  '<meta name="viewport" content="width=device-width,initial-scale=1"><title>Jizzax-Joy</title>' +
  '<style>body{margin:0;min-height:100vh;display:grid;place-items:center;font-family:sans-serif;' +
  'background:#F3F4F6;color:#1C2430;text-align:center;padding:24px}b{display:block;font-size:20px;margin-bottom:8px}' +
  'button{margin-top:18px;border:0;border-radius:999px;padding:12px 22px;background:#0B3D91;color:#fff;font-size:15px}</style>' +
  '</head><body><div><b>Internet aloqasi yo‘q</b>Ulanishni tekshirib, qayta urinib ko‘ring.' +
  '<br><button onclick="location.reload()">Qayta urinish</button></div></body></html>';

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(
    keys.filter(k => k !== STATIC_CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (req.mode === 'navigate') {
    event.respondWith(fetch(req).catch(() =>
      new Response(OFFLINE_HTML, {headers: {'Content-Type': 'text/html; charset=utf-8'}})));
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    event.respondWith(caches.open(STATIC_CACHE).then(cache => cache.match(req).then(hit =>
      hit || fetch(req).then(res => { if (res.ok) cache.put(req, res.clone()); return res; }))));
  }
});
"""


def service_worker(request):
    # Served from the site root (not /static/) so it controls every page.
    response = HttpResponse(_SERVICE_WORKER_JS, content_type='application/javascript')
    response['Cache-Control'] = 'no-cache'
    return response


def asset_links(request):
    """Digital Asset Links: proves to Android that the Play Store app and
    this site belong together, so the app opens the site full-screen with
    no browser address bar. ANDROID_APP_PACKAGE is the app's package name,
    ANDROID_CERT_SHA256 the SHA-256 fingerprint(s) of its signing key(s),
    comma-separated (the upload key and Play's app-signing key)."""
    package = os.environ.get('ANDROID_APP_PACKAGE', '').strip()
    fingerprints = [f.strip().upper() for f in os.environ.get('ANDROID_CERT_SHA256', '').split(',') if f.strip()]
    statements = []
    if package and fingerprints:
        statements.append({
            'relation': ['delegate_permission/common.handle_all_urls'],
            'target': {'namespace': 'android_app', 'package_name': package,
                       'sha256_cert_fingerprints': fingerprints},
        })
    return JsonResponse(statements, safe=False)


def google_site_verification(request):
    return HttpResponse('google-site-verification: google2df38b97da6abe80.html', content_type='text/html')


def sitemap_xml(request):
    """The homepage plus every live listing's /elon/<id> page (see
    listing_page() - each has its own title, description and canonical)."""
    base = settings.SITE_BASE_URL.rstrip('/')
    urls = [
        '  <url>\n'
        f'    <loc>{base}/</loc>\n'
        '    <changefreq>daily</changefreq>\n'
        '    <priority>1.0</priority>\n'
        '  </url>\n'
    ]
    live = Listing.objects.filter(sold=False, is_wanted=False)
    for slug, (deal, type_key, _heading, _what) in SEO_PAGES.items():
        found = live.filter(deal=deal, **({'type_key': type_key} if type_key else {}))
        newest = found.order_by('-created_at').values_list('created_at', flat=True).first()
        if newest:          # an empty page is not worth a search engine's visit
            urls.append(
                '  <url>\n'
                f'    <loc>{base}/jizzax/{slug}</loc>\n'
                f'    <lastmod>{newest.date().isoformat()}</lastmod>\n'
                '    <changefreq>daily</changefreq>\n'
                '    <priority>0.9</priority>\n'
                '  </url>\n')
    listings = Listing.objects.filter(sold=False).order_by('-created_at').values_list('id', 'created_at')
    for listing_id, created_at in listings:
        urls.append(
            '  <url>\n'
            f'    <loc>{base}/elon/{listing_id}</loc>\n'
            f'    <lastmod>{created_at.date().isoformat()}</lastmod>\n'
            '    <priority>0.8</priority>\n'
            '  </url>\n')
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + ''.join(urls) +
        '</urlset>\n'
    )
    return HttpResponse(xml, content_type='application/xml')


def _telegram_multipart(method, fields, files):
    """POST multipart/form-data to the Telegram Bot API. `files` is a list of
    (field_name, filename, bytes). Returns the parsed JSON response."""
    boundary = '----joyjizzax' + os.urandom(8).hex()
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode('utf-8'))
    for name, filename, data in files:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
            'Content-Type: image/jpeg\r\n\r\n'.encode('utf-8') + data + b'\r\n')
    parts.append(f'--{boundary}--\r\n'.encode('utf-8'))
    req = urllib.request.Request(
        f'https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/{method}', data=b''.join(parts),
        headers={'Content-Type': f'multipart/form-data; boundary={boundary}'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode('utf-8'))


def _channel_caption(listing):
    import html
    deal = {'sotuv': 'Sotuv', 'ijara': 'Ijara', 'kunlik': 'Kunlik ijara'}.get(listing.deal, '')
    currency = {'ye': "y.e", 'usd': 'USD', 'uzs': "so'm"}.get(listing.currency, '')
    lines = [f"<b>{html.escape(listing.title)}</b>"]
    if deal:
        lines.append(html.escape(deal))
    lines.append(f"Narxi: {html.escape(str(listing.price))} {currency}".strip())
    lines.append(f"Hudud: {html.escape(listing.district)}")
    details = []
    if listing.rooms:
        details.append(f"{listing.rooms} xona")
    if listing.area:
        details.append(f"{listing.area} m²")
    if details:
        lines.append(', '.join(details))
    base = settings.SITE_BASE_URL.rstrip('/')
    lines.append(f"\n{base}/elon/{listing.id}")
    caption = '\n'.join(lines)[:1000]
    return caption


def _post_listing_to_channel(listing):
    """Best-effort: announce a brand-new listing (with its photos) in the
    Telegram channel (TELEGRAM_CHANNEL_ID, e.g. '@joyjizzax'). Listings
    without photos are not posted. The message ids are saved on the listing
    so the post can be removed when it is sold. Message/photos are built
    here, the slow HTTP calls run in a background thread so posting a
    listing is never delayed or broken by Telegram. No-op unless bot token
    AND channel id are configured."""
    import base64
    import html
    import threading

    channel = os.environ.get('TELEGRAM_CHANNEL_ID', '').strip()
    if not channel or not settings.TELEGRAM_BOT_TOKEN:
        return
    try:
        caption = _channel_caption(listing)

        photos = []
        for img in listing.images.order_by('id')[:10]:
            if img.image.startswith('data:') and ',' in img.image:
                try:
                    photos.append(base64.b64decode(img.image.split(',', 1)[1]))
                except Exception:
                    pass
    except Exception as exc:
        print(f"[channel post] build failed: {exc}")
        return
    if not photos:
        return
    listing_id = listing.id

    def _send():
        from django.db import close_old_connections
        try:
            if len(photos) == 1:
                result = _telegram_multipart(
                    'sendPhoto',
                    {'chat_id': channel, 'caption': caption, 'parse_mode': 'HTML'},
                    [('photo', 'listing.jpg', photos[0])])
                message_ids = [result['result']['message_id']] if result.get('ok') else []
            else:
                media = []
                for i in range(len(photos)):
                    item = {'type': 'photo', 'media': f'attach://p{i}'}
                    if i == 0:
                        item['caption'] = caption
                        item['parse_mode'] = 'HTML'
                    media.append(item)
                result = _telegram_multipart(
                    'sendMediaGroup',
                    {'chat_id': channel, 'media': json.dumps(media)},
                    [(f'p{i}', f'p{i}.jpg', data) for i, data in enumerate(photos)])
                message_ids = [m['message_id'] for m in result['result']] if result.get('ok') else []
            if message_ids:
                Listing.objects.filter(pk=listing_id).update(
                    tg_message_ids=','.join(str(m) for m in message_ids))
        except Exception as exc:
            print(f"[channel post] failed: {exc}")
        finally:
            close_old_connections()

    threading.Thread(target=_send, daemon=True).start()


CHANNEL_POST_DELETED_NOTE = "❌ Bu e'lon o'chirilgan"
CHANNEL_POST_REPLACED_NOTE = "🔄 Bu e'lon yangilandi - yangi versiyasi kanalda pastroqda"


def _delete_listing_channel_posts(listing, note=CHANNEL_POST_DELETED_NOTE):
    """Remove a listing's Telegram channel post(s), if it has any.
    Telegram only lets a bot delete messages less than 48 hours old - for
    an older post the album stays, so its caption is replaced with `note`
    instead, and the channel never keeps advertising a listing the site
    no longer has. Best-effort, runs in a background thread."""
    import threading

    channel = os.environ.get('TELEGRAM_CHANNEL_ID', '').strip()
    ids = [i for i in (listing.tg_message_ids or '').split(',') if i.strip()]
    if not channel or not ids or not settings.TELEGRAM_BOT_TOKEN:
        return

    def _run():
        deleted = [bool((_telegram_api('deleteMessage', chat_id=channel, message_id=int(m)) or {}).get('ok'))
                   for m in ids]
        if not deleted[0]:
            _telegram_api('editMessageCaption', chat_id=channel, message_id=int(ids[0]), caption=note)

    threading.Thread(target=_run, daemon=True).start()


@receiver(post_delete, sender=Listing)
def _remove_deleted_listing_from_channel(sender, instance, **kwargs):
    """However a listing goes away - marked sold, expired in
    sweep_expired_listings(), deleted by its owner or an admin - its
    channel post goes with it, so the channel never advertises a listing
    the site no longer has."""
    _delete_listing_channel_posts(instance)


def _refresh_listing_channel_post(listing, new_photos):
    """Keep the channel post in step with an edited listing: new photos ->
    replace the post with a fresh album; text-only edit -> update the album's
    caption in place; never-posted listing that just got photos -> post it."""
    import threading

    channel = os.environ.get('TELEGRAM_CHANNEL_ID', '').strip()
    if not channel or not settings.TELEGRAM_BOT_TOKEN:
        return
    ids = [i for i in (listing.tg_message_ids or '').split(',') if i.strip()]
    if ids and new_photos:
        _delete_listing_channel_posts(listing, note=CHANNEL_POST_REPLACED_NOTE)
        Listing.objects.filter(pk=listing.pk).update(tg_message_ids='')
        listing.refresh_from_db()
        _post_listing_to_channel(listing)
    elif ids:
        caption = _channel_caption(listing)
        first_id = int(ids[0])
        threading.Thread(
            target=lambda: _telegram_api('editMessageCaption', chat_id=channel, message_id=first_id,
                                         caption=caption, parse_mode='HTML'),
            daemon=True).start()
    elif new_photos:
        _post_listing_to_channel(listing)


def _link_images_to_listing(image_ids, listing):
    """Attach previously-uploaded (still unlinked) ListingImage rows to a
    listing that was just created. Ignores ids that don't exist or are
    already linked to something else - never lets a bad id list break
    listing creation."""
    if not image_ids:
        return
    try:
        ids = [int(i) for i in image_ids][:10]
    except (TypeError, ValueError):
        return
    ListingImage.objects.filter(id__in=ids, listing__isnull=True).update(listing=listing)


def _attach_cadastre(listing, raw_number):
    """Optional cadastral number sent with a new listing: validated, then
    checked (auto-approve or queue for the admin). Never raises."""
    from . import cadastre
    number = cadastre.normalize_number(raw_number)
    if not number or not cadastre.valid_number(number):
        return
    try:
        profile = Profile.objects.filter(username=listing.seller).order_by('-created_at').first()
        name = (profile.full_name if profile else '') or listing.seller
        cadastre.run_check(listing, number, name)
    except Exception as exc:
        print(f'[cadastre] check for listing {listing.pk} failed: {exc}')


def _link_voice_note_to_listing(voice_note_id, listing):
    """Same idea as _link_images_to_listing, but for the (at most one)
    VoiceNote recorded while posting - it's created unlinked before the
    real Listing necessarily exists, then attached here."""
    if not voice_note_id:
        return
    try:
        vn_id = int(voice_note_id)
    except (TypeError, ValueError):
        return
    # A listing can only have one (OneToOneField) - if they re-recorded
    # while editing, drop the old row instead of hitting a uniqueness
    # error trying to attach a second one.
    VoiceNote.objects.filter(listing=listing).exclude(id=vn_id).delete()
    VoiceNote.objects.filter(id=vn_id, listing__isnull=True).update(listing=listing)


class ListingViewSet(viewsets.ModelViewSet):
    queryset = Listing.objects.all().order_by('-created_at')
    serializer_class = ListingSerializer

    def get_queryset(self):
        if self.action == 'list':
            try:
                sweep_expired_listings()
            except Exception as exc:
                print(f'[sweep_expired_listings] failed: {exc}')
            try:
                from . import importer
                importer.maybe_run_in_background()
            except Exception as exc:
                print(f'[importer] failed: {exc}')
        # Only the ids of the photos are needed (the answer carries their addresses, not the pictures), so the
        # heavy base64 columns are never read from the database here.
        return super().get_queryset().select_related('voice_note').prefetch_related(
            Prefetch('images', queryset=ListingImage.objects.only('id', 'listing_id')))

    def get_permissions(self):
        if self.action == 'mark_sold':
            return [IsAdminUser()]
        # Anyone can browse and view listings. create/update/destroy/like
        # and the upgrades below check the logged-in session themselves.
        return [AllowAny()]

    def _owner_check(self, request, listing):
        """None if the logged-in user owns this listing (or is admin),
        else the error Response to return."""
        if _is_admin(request):
            return None
        profile, error = _require_profile(request)
        if error:
            return error
        if profile.username != listing.seller:
            return Response({'ok': False, 'detail': "Bu e'lon sizga tegishli emas.",
                             'error': "Bu e'lon sizga tegishli emas."}, status=403)
        return None

    def _guard_tier_flags(self, request):
        """vip/top are what people pay for: a plain create/edit may only set
        them while TOP/VIP are free, or when an admin does it - otherwise
        they're dropped (an edit keeps whatever the listing already had)."""
        if tiers_free() or (request.user and request.user.is_staff) or getattr(self, '_credit_tier', None):
            return
        if getattr(request.data, '_mutable', None) is False:
            request.data._mutable = True
        for key in ('vip', 'top'):
            request.data.pop(key, None)

    def create(self, request, *args, **kwargs):
        profile, error = _require_profile(request)
        if error:
            return error
        self._seller = profile.username
        # A stored placement from a bought plan pays for TOP/VIP here: it is
        # taken before the listing is made and given back if making it fails.
        self._credit_tier = None
        truthy = (True, 'true', '1', 1)
        wanted = 'vip' if request.data.get('vip') in truthy else ('top' if request.data.get('top') in truthy else None)
        if wanted and not tiers_free() and not (request.user and request.user.is_staff) and _take_credit(profile, wanted):
            self._credit_tier = wanted
        if wanted and not self._credit_tier and not tiers_free() and not (request.user and request.user.is_staff):
            # Asked for a paid tier with nothing to pay for it: say so, so the
            # page goes to payment. Posting it as a plain listing instead would
            # look like "it went up without payment".
            return Response({'ok': False, 'payment_required': True, 'tier': wanted,
                             'error': "Bu tarif uchun to'lov kerak."}, status=402)
        self._guard_tier_flags(request)
        # Free ('regular') listings are created directly here (paid tiers
        # go through Stripe/balance and get linked in
        # _finalize_pending_payment instead) - photos were already
        # uploaded separately before this call, so just attach them now.
        try:
            response = super().create(request, *args, **kwargs)
        except Exception:
            if self._credit_tier:
                _return_credit(profile, self._credit_tier)
            raise
        if response.status_code != 201 and self._credit_tier:
            _return_credit(profile, self._credit_tier)
        if response.status_code == 201:
            listing = Listing.objects.get(pk=response.data['id'])
            _link_images_to_listing(request.data.get('image_ids'), listing)
            _link_voice_note_to_listing(request.data.get('voice_note_id'), listing)
            _attach_cadastre(listing, request.data.get('cadastre_number'))
            _post_listing_to_channel(listing)
            social.publish_new_listing(listing, request)
            response.data = ListingSerializer(listing).data
        return response

    def perform_create(self, serializer):
        # Always posted under the logged-in user's own name.
        serializer.save(seller=self._seller)

    def update(self, request, *args, **kwargs):
        error = self._owner_check(request, self.get_object())
        if error:
            return error
        # Covers both PUT and PATCH (partial_update() delegates here) -
        # editing a listing to add NEW photos uploads them the same
        # pre-upload way as creation, so the same image_ids linking step
        # is needed here too, or newly-added photos on an edit would
        # upload successfully but never actually attach to the listing.
        self._guard_tier_flags(request)
        response = super().update(request, *args, **kwargs)
        if response.status_code == 200:
            listing = Listing.objects.get(pk=response.data['id'])
            _link_images_to_listing(request.data.get('image_ids'), listing)
            _link_voice_note_to_listing(request.data.get('voice_note_id'), listing)
            _refresh_listing_channel_post(listing, bool(request.data.get('image_ids')))
            if request.data.get('image_ids'):
                # Listing posted without photos, photos added later -> it
                # was skipped on Instagram, post it now (no-op if it's
                # already there).
                social.publish_new_listing(listing, request)
            response.data = ListingSerializer(listing).data
        return response

    def destroy(self, request, *args, **kwargs):
        error = self._owner_check(request, self.get_object())
        if error:
            return error
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=['post'], permission_classes=[AllowAny])
    def view_hit(self, request, pk=None):
        # Every open counts, even repeats from the same visitor - there's
        # no real visitor identity to dedupe against here, and that's
        # explicitly what was asked for.
        Listing.objects.filter(pk=pk).update(views_count=F('views_count') + 1)
        listing = self.get_object()
        return Response({'ok': True, 'views_count': listing.views_count})

    @action(detail=True, methods=['post'], permission_classes=[AllowAny])
    def like(self, request, pk=None):
        profile, error = _require_profile(request)
        if error:
            return error
        username = profile.username
        listing = self.get_object()
        _like, created = Like.objects.get_or_create(listing=listing, username=username)
        if created:
            Listing.objects.filter(pk=listing.pk).update(likes_count=F('likes_count') + 1)
            listing.refresh_from_db(fields=['likes_count'])
        return Response({'ok': True, 'likes_count': listing.likes_count, 'alreadyLiked': not created})

    TIER_ORDER = {'regular': 0, 'top': 1, 'vip': 2}

    def _validate_upgrade(self, listing, tier):
        """403/400 Response if this upgrade isn't allowed, else None."""
        amount = settings.LISTING_PRICE_CENTS.get(tier)
        if amount is None or self.TIER_ORDER.get(tier, -1) <= self.TIER_ORDER.get(listing.current_stage(), 99):
            return Response({'ok': False, 'error': "Bu turga o'tkazib bo'lmaydi."}, status=400)
        return None

    @action(detail=True, methods=['post'], permission_classes=[AllowAny], url_path='upgrade-tier/checkout')
    def upgrade_tier_checkout(self, request, pk=None):
        """Stripe Checkout redirect to bump an EXISTING listing to a
        higher paid tier (oddiy->top/vip, top->vip) - same per-tier price
        as posting fresh, no discount for already being live. Finishing
        reuses confirm_payment/the webhook exactly like a brand new paid
        post - _finalize_pending_payment tells this case apart by the
        _upgrade_listing_id marker in the pending row's payload."""
        provider = uzpay.requested_provider(request)
        bad = _uz_not_configured(provider)
        if bad:
            return bad
        if not provider and not settings.STRIPE_SECRET_KEY:
            return Response({'ok': False, 'error': "To'lov tizimi hali sozlanmagan."}, status=503)
        listing = self.get_object()
        profile, error = _require_profile(request)
        if error:
            return error
        if profile.username != listing.seller:
            return Response({'ok': False, 'error': "Bu e'lon sizga tegishli emas."}, status=403)
        tier = str(request.data.get('tier', '')).strip()
        bad = self._validate_upgrade(listing, tier)
        if bad:
            return bad
        amount = settings.LISTING_PRICE_CENTS[tier]

        if provider:
            url = uzpay.start(request, provider, 'listing', _tier_price_uzs(tier, None), 'post_payment',
                              lambda sid: PendingListingPayment.objects.create(
                                  stripe_session_id=sid, tier=tier, amount_cents=amount, currency='usd',
                                  payload={'_upgrade_listing_id': listing.id}))
            return Response({'ok': True, 'url': url})

        stripe.api_key = settings.STRIPE_SECRET_KEY
        origin = request.build_absolute_uri('/').rstrip('/')
        tier_label = TIER_LABELS.get(tier, "E'lon")
        try:
            session = stripe.checkout.Session.create(
                mode='payment',
                payment_method_types=['card'],
                line_items=[{
                    'price_data': {
                        'currency': 'usd',
                        'unit_amount': amount,
                        'product_data': {'name': 'Xonadon - ' + tier_label + " ga o'tkazish"},
                    },
                    'quantity': 1,
                }],
                success_url=f'{origin}/?post_payment=success&session_id={{CHECKOUT_SESSION_ID}}',
                cancel_url=f'{origin}/?post_payment=cancelled',
            )
        except Exception as exc:
            return Response({'ok': False, 'error': str(exc)}, status=502)

        PendingListingPayment.objects.create(
            stripe_session_id=session.id,
            tier=tier,
            amount_cents=amount,
            currency='usd',
            payload={'_upgrade_listing_id': listing.id},
        )
        return Response({'ok': True, 'url': session.url})

    @action(detail=True, methods=['post'], permission_classes=[AllowAny], url_path='upgrade-tier/free')
    def upgrade_tier_free(self, request, pk=None):
        """Upgrade to TOP/VIP with no payment - only while TOP/VIP are free."""
        if not tiers_free():
            return Response({'ok': False, 'error': "Bu xizmat hozir pullik."}, status=402)
        listing = self.get_object()
        profile, error = _require_profile(request)
        if error:
            return error
        if profile.username != listing.seller:
            return Response({'ok': False, 'error': "Bu e'lon sizga tegishli emas."}, status=403)
        tier = str(request.data.get('tier', '')).strip()
        bad = self._validate_upgrade(listing, tier)
        if bad:
            return bad
        listing = _apply_tier_upgrade(listing, tier)
        return Response({'ok': True, 'listing': ListingSerializer(listing).data})

    @action(detail=True, methods=['post'], permission_classes=[AllowAny], url_path='upgrade-tier/credit')
    def upgrade_tier_credit(self, request, pk=None):
        """Upgrade to TOP/VIP with a placement left from a bought plan."""
        listing = self.get_object()
        profile, error = _require_profile(request)
        if error:
            return error
        if profile.username != listing.seller:
            return Response({'ok': False, 'error': "Bu e'lon sizga tegishli emas."}, status=403)
        tier = str(request.data.get('tier', '')).strip()
        bad = self._validate_upgrade(listing, tier)
        if bad:
            return bad
        if not _take_credit(profile, tier):
            return Response({'ok': False, 'error': "Paketingizda bu turdagi joy qolmagan."}, status=402)
        listing = _apply_tier_upgrade(listing, tier)
        profile.refresh_from_db()
        return Response({'ok': True, 'listing': ListingSerializer(listing).data, 'profile': ProfileSerializer(profile).data})

    @action(detail=True, methods=['post'], permission_classes=[AllowAny], url_path='upgrade-tier/balance')
    def upgrade_tier_balance(self, request, pk=None):
        """Same upgrade as upgrade_tier_checkout, paid straight out of the
        profile's balance - applies immediately, no Stripe redirect."""
        listing = self.get_object()
        profile, error = _require_profile(request)
        if error:
            return error
        if profile.username != listing.seller:
            return Response({'ok': False, 'error': "Bu e'lon sizga tegishli emas."}, status=403)
        tier = str(request.data.get('tier', '')).strip()
        bad = self._validate_upgrade(listing, tier)
        if bad:
            return bad
        amount = settings.LISTING_PRICE_CENTS[tier]

        # The balance spent is always the logged-in user's own (`profile`
        # above) - never a profile_id from the request body.
        if not _spend_balance(profile, amount):
            return Response({'ok': False, 'error': "Balansingizda yetarli mablag' yo'q."}, status=402)
        profile.refresh_from_db(fields=['balance_cents'])
        listing = _apply_tier_upgrade(listing, tier)
        _record_payment_event(listing.seller, 'tier_upgrade', tier, amount)
        _grant_pack(listing.seller, tier)
        profile.refresh_from_db()
        return Response({'ok': True, 'listing': ListingSerializer(listing).data, 'profile': ProfileSerializer(profile).data})

    @action(detail=True, methods=['post'], permission_classes=[IsAdminUser], url_path='mark-sold')
    def mark_sold(self, request, pk=None):
        sold = bool(request.data.get('sold', True))
        listing = self.get_object()

        if not sold:
            listing.sold = False
            listing.save(update_fields=['sold'])
            return Response({'ok': True, 'sold': False})

        # Sold listings (any tier - regular/top/vip) are removed
        # immediately, no grace period. Snapshot it first so admin stats
        # can still show sold-listing history/totals afterward.
        SoldListingRecord.objects.create(
            title=listing.title, price=listing.price, seller=listing.seller,
            district=listing.district, tier=listing.posted_tier,
            original_listing_id=listing.id,
        )
        listing.delete()  # its channel post goes too - see _remove_deleted_listing_from_channel
        return Response({'ok': True, 'sold': True, 'deleted': True})

    @action(detail=True, methods=['post'], permission_classes=[IsAdminUser], url_path='set-tier')
    def set_tier(self, request, pk=None):
        # Admin-only manual override for a listing's tier - lets an admin
        # grant/showcase TOP or VIP without the seller having to go
        # through the paid upgrade flow (e.g. to seed a few examples so
        # the "VIP e'lonlar" section isn't empty). Not exposed anywhere
        # in the public flow - only from the admin panel.
        tier = request.data.get('tier')
        if tier not in ('regular', 'top', 'vip'):
            return Response({'ok': False, 'error': "tier 'regular', 'top' yoki 'vip' bo'lishi kerak."}, status=400)
        listing = self.get_object()
        listing.vip = (tier == 'vip')
        listing.top = (tier == 'top')
        listing.save(update_fields=['vip', 'top'])
        return Response({'ok': True, 'listing': ListingSerializer(listing).data})


MAX_UPLOAD_IMAGES = 6
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20MB per file, before compression - modern phone cameras (especially Android, or iPhone ProRAW/Live Photos) can exceed the old 8MB limit on a single full-resolution photo


def _compress_to_data_url(uploaded_file, max_dim=None, quality=None):
    from io import BytesIO
    from PIL import Image

    # Storage is paid for (Postgres, not free disk), so keep these fairly
    # aggressive by default - 900px/q70 is still perfectly sharp for a
    # listing photo viewed on a phone/browser, at a fraction of the size.
    # Tunable without a redeploy via env vars if the tradeoff ever needs
    # revisiting.
    max_dim = max_dim or int(os.environ.get('IMAGE_MAX_DIM', '900'))
    quality = quality or int(os.environ.get('IMAGE_QUALITY', '70'))

    img = Image.open(uploaded_file)
    img = img.convert('RGB')  # normalizes any format/mode, drops alpha
    img.thumbnail((max_dim, max_dim))
    buf = BytesIO()
    img.save(buf, format='JPEG', quality=quality, optimize=True)
    import base64
    b64 = base64.b64encode(buf.getvalue()).decode('ascii')
    return f'data:image/jpeg;base64,{b64}'


class ListingImageThrottle(AnonRateThrottle):
    scope = 'listing_images'


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([ListingImageThrottle])
def upload_listing_images(request):
    """
    Uploads photos BEFORE the listing they belong to necessarily exists
    yet (paid tiers only create the real Listing once Stripe confirms,
    well after the file picker's in-browser File objects are gone).
    Compresses + stores each as a data: URI directly in Postgres (not
    local disk - Render wipes that on every deploy) and hands back their
    ids, which the client folds into the listing payload as `image_ids`
    for whichever endpoint actually creates the Listing to link up.
    """
    files = request.FILES.getlist('images')[:MAX_UPLOAD_IMAGES]
    if not files:
        return Response({'ok': False, 'error': "Rasm topilmadi."}, status=400)

    created_ids = []
    skip_reason = None  # last reason a file was skipped, for a more honest error message below
    for f in files:
        if f.size > MAX_UPLOAD_BYTES:
            skip_reason = 'size'
            print(f'[upload_listing_images] skipped oversized file: {f.name} ({f.size} bytes)')
            continue
        try:
            data_url = _compress_to_data_url(f)
        except Exception as exc:
            skip_reason = 'format'
            print(f'[upload_listing_images] skipped unreadable file: {f.name} ({f.size} bytes) - {exc}')
            continue
        img = ListingImage.objects.create(listing=None, image=data_url)
        created_ids.append(img.id)

    if not created_ids:
        if skip_reason == 'size':
            error = f"Rasm hajmi juda katta (maksimum {MAX_UPLOAD_BYTES // (1024*1024)}MB)."
        elif skip_reason == 'format':
            error = "Rasm formati qo'llab-quvvatlanmaydi. Boshqa rasm tanlang yoki skrinshot qiling."
        else:
            error = "Hech qanday rasm yuklanmadi."
        return Response({'ok': False, 'error': error}, status=400)
    return Response({'ok': True, 'imageIds': created_ids})


MAX_VOICE_NOTE_BYTES = 5 * 1024 * 1024  # 5MB - opus-encoded browser recordings are small


class VoiceNoteThrottle(AnonRateThrottle):
    scope = 'listing_images'  # shares the photo-upload rate limit, same abuse shape


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([VoiceNoteThrottle])
def upload_voice_note(request):
    """
    Same pre-upload-then-link pattern as upload_listing_images, for the
    (at most one) spoken voice note recorded in-browser while posting a
    listing. Stored as-is (already opus/webm-encoded by the browser's
    MediaRecorder, no server-side re-encoding) as a data: URI in Postgres.
    """
    f = request.FILES.get('audio')
    if not f:
        return Response({'ok': False, 'error': "Audio fayl topilmadi."}, status=400)
    if f.size > MAX_VOICE_NOTE_BYTES:
        return Response({'ok': False, 'error': "Audio fayl hajmi juda katta."}, status=400)

    import base64
    try:
        content_type = f.content_type or 'audio/webm'
        b64 = base64.b64encode(f.read()).decode('ascii')
        data_url = f'data:{content_type};base64,{b64}'
        note = VoiceNote.objects.create(listing=None, audio=data_url)
    except Exception as exc:
        print(f'[upload_voice_note] failed: {exc}')
        return Response({'ok': False, 'error': "Ovozli xabarni saqlashda xato yuz berdi."}, status=500)
    return Response({'ok': True, 'voiceNoteId': note.id})


@api_view(['DELETE'])
@permission_classes([IsAdminUser])
def delete_listing_image(request, image_id):
    # Admin-only: lets a bad/placeholder photo be removed from a listing
    # without deleting the whole listing. Idempotent - deleting an id
    # that's already gone is not an error.
    ListingImage.objects.filter(id=image_id).delete()
    return Response({'ok': True})


class VerificationThrottle(AnonRateThrottle):
    scope = 'verification_submit'


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([VerificationThrottle])
def submit_verification(request):
    """
    User sends an ID photo + a selfie holding it. Creates a pending
    VerificationRequest for an admin to review in the panel; approving it
    is what actually flips Profile.verified. One pending request at a
    time per profile - resubmitting while one is still pending just
    replaces it rather than piling up duplicates.
    """
    me, error = _require_profile(request)
    if error:
        return error
    username = me.username
    # username isn't a unique column (a leftover phone-format bug once let
    # the same person end up with more than one Profile row sharing a
    # username, before normalize_phone() fixed that) - .get() would raise
    # MultipleObjectsReturned for those accounts, so this has to tolerate
    # more than one match instead of assuming exactly one.
    profiles = Profile.objects.filter(username=username)
    if not profiles.exists():
        return Response({'ok': False, 'error': "Profil topilmadi."}, status=404)

    if profiles.filter(verified=True).exists():
        return Response({'ok': False, 'error': "Profilingiz allaqachon tasdiqlangan."}, status=400)
    profile = profiles.order_by('-created_at').first()

    id_photo = request.FILES.get('id_photo')
    selfie_photo = request.FILES.get('selfie_photo')
    if not id_photo or not selfie_photo:
        return Response({'ok': False, 'error': "Hujjat rasmi va selfie ikkalasi ham kerak."}, status=400)
    for f in (id_photo, selfie_photo):
        if f.size > MAX_UPLOAD_BYTES:
            return Response({'ok': False, 'error': "Rasm hajmi juda katta."}, status=400)

    try:
        id_photo_url = _compress_to_data_url(id_photo)
        selfie_photo_url = _compress_to_data_url(selfie_photo)
    except Exception:
        return Response({'ok': False, 'error': "Rasmni o'qib bo'lmadi."}, status=400)

    # Replace any earlier pending/rejected attempt rather than stacking up.
    VerificationRequest.objects.filter(profile__in=profiles, status__in=['pending', 'rejected']).delete()
    VerificationRequest.objects.create(profile=profile, id_photo=id_photo_url, selfie_photo=selfie_photo_url)
    return Response({'ok': True})


@api_view(['GET'])
@permission_classes([AllowAny])
def verification_status(request):
    me = _session_profile(request)
    if me is None:
        return Response({'verified': False, 'pending': False})
    username = me.username
    # See the comment in submit_verification - username can match more
    # than one Profile row, so this checks across all of them rather than
    # assuming a single match.
    profiles = Profile.objects.filter(username=username)
    if not profiles.exists():
        return Response({'verified': False, 'pending': False})
    verified = profiles.filter(verified=True).exists()
    pending = VerificationRequest.objects.filter(profile__in=profiles, status='pending').exists()
    return Response({'verified': verified, 'pending': pending})


@api_view(['GET'])
@permission_classes([IsAdminUser])
def admin_verification_requests(request):
    reqs = VerificationRequest.objects.filter(status='pending').select_related('profile').order_by('created_at')
    data = [{
        'id': r.id,
        'username': r.profile.username,
        'fullName': r.profile.full_name,
        'phone': r.profile.phone,
        'idPhoto': r.id_photo,
        'selfiePhoto': r.selfie_photo,
        'createdAt': r.created_at.isoformat(),
    } for r in reqs]
    return Response(data)


@api_view(['POST'])
@permission_classes([IsAdminUser])
def admin_verification_decide(request, request_id):
    decision = request.data.get('decision')
    if decision not in ('approve', 'reject'):
        return Response({'ok': False, 'error': "decision 'approve' yoki 'reject' bo'lishi kerak."}, status=400)
    try:
        vr = VerificationRequest.objects.select_related('profile').get(id=request_id, status='pending')
    except VerificationRequest.DoesNotExist:
        return Response({'ok': False, 'error': "So'rov topilmadi yoki allaqachon ko'rib chiqilgan."}, status=404)

    from django.utils import timezone
    vr.status = 'approved' if decision == 'approve' else 'rejected'
    vr.reviewed_at = timezone.now()
    vr.save(update_fields=['status', 'reviewed_at'])
    if decision == 'approve':
        vr.profile.verified = True
        vr.profile.save(update_fields=['verified'])
    return Response({'ok': True})


@api_view(['GET'])
@permission_classes([IsAdminUser])
def admin_cadastre_checks(request):
    checks = CadastreCheck.objects.filter(status='pending').select_related('listing').order_by('created_at')
    return Response([{
        'id': c.id,
        'listingId': c.listing_id,
        'title': c.listing.title,
        'seller': c.listing.seller,
        'phone': c.listing.phone,
        'cadastreNumber': c.cadastre_number,
        'reason': c.reason,
        'foundOwner': c.found_owner,
        'foundAddress': c.found_address,
        'createdAt': c.created_at.isoformat(),
    } for c in checks])


@api_view(['POST'])
@permission_classes([IsAdminUser])
def admin_cadastre_decide(request, check_id):
    decision = request.data.get('decision')
    if decision not in ('approve', 'reject'):
        return Response({'ok': False, 'error': "decision 'approve' yoki 'reject' bo'lishi kerak."}, status=400)
    try:
        check = CadastreCheck.objects.select_related('listing').get(id=check_id, status='pending')
    except CadastreCheck.DoesNotExist:
        return Response({'ok': False, 'error': "Topilmadi yoki allaqachon ko'rib chiqilgan."}, status=404)
    check.status = 'approved' if decision == 'approve' else 'rejected'
    check.reviewed_at = timezone.now()
    check.save(update_fields=['status', 'reviewed_at'])
    Listing.objects.filter(pk=check.listing_id).update(ownership_verified=(decision == 'approve'))
    return Response({'ok': True})


@api_view(['POST'])
@permission_classes([IsAdminUser])
def admin_set_verified(request, profile_id):
    """Directly grant or revoke a profile's verified badge - independent
    of the VerificationRequest flow (submit_verification/
    admin_verification_decide above). Lets admin mark someone trusted
    without them ever submitting ID photos, AND lets admin later take
    the badge back (e.g. after a complaint), regardless of which path
    originally granted it."""
    verified = bool(request.data.get('verified'))
    try:
        profile = Profile.objects.get(id=profile_id)
    except Profile.DoesNotExist:
        return Response({'ok': False, 'error': "Profil topilmadi."}, status=404)
    profile.verified = verified
    profile.save(update_fields=['verified'])
    return Response({'ok': True, 'verified': verified})


DISCOUNT_TIER_LABELS = {'top': 'TOP', 'vip': 'VIP'}


@api_view(['POST'])
@permission_classes([IsAdminUser])
def admin_create_discount(request):
    """Admin grants one profile a % off their NEXT top/vip purchase (see
    TierDiscount + _discounted_price_cents). Notifies the profile the same
    way any other message does - there's no separate notification system,
    the bell icon already just shows unread Messages."""
    profile_id = request.data.get('profile_id')
    tier = str(request.data.get('tier', '')).strip()
    try:
        percent = int(request.data.get('percent'))
    except (TypeError, ValueError):
        percent = None
    if tier not in ('top', 'vip'):
        return Response({'ok': False, 'error': "Tur 'top' yoki 'vip' bo'lishi kerak."}, status=400)
    if percent is None or not (1 <= percent <= 100):
        return Response({'ok': False, 'error': "Foiz 1 dan 100 gacha bo'lishi kerak."}, status=400)
    try:
        profile = Profile.objects.get(id=profile_id)
    except Profile.DoesNotExist:
        return Response({'ok': False, 'error': "Profil topilmadi."}, status=404)

    discount = TierDiscount.objects.create(profile=profile, tier=tier, percent=percent)
    tier_label = DISCOUNT_TIER_LABELS[tier]
    Message.objects.create(
        sender='Jizzax-Joy',
        receiver=profile.username,
        text=f"Admin tomonidan sizga {tier_label}'ga e'lon qo'shishingiz uchun {percent}% chegirma berildi!",
    )
    return Response({'ok': True, 'id': discount.id})


@api_view(['GET'])
@permission_classes([AllowAny])
def my_discounts(request):
    """Active (unused) discounts for one username, e.g. {'top': 30} -
    used by the tier-picker (step4) to show/apply the discounted price."""
    me = _session_profile(request)
    if me is None:
        return Response({})
    username = me.username
    result = {}
    for d in TierDiscount.objects.filter(profile__username=username, used=False).order_by('created_at'):
        result[d.tier] = d.percent  # later (newer) rows win if more than one for the same tier
    return Response(result)


class ProfileViewSet(viewsets.ModelViewSet):
    queryset = Profile.objects.all().order_by('-created_at')
    serializer_class = ProfileSerializer

    def update(self, request, *args, **kwargs):
        # username is the de-facto identity every Listing/Message/Like
        # is stored against (there's no real per-request auth here to
        # link them by id instead) - so renaming it must cascade
        # everywhere the OLD username was recorded, or a renamed user's
        # existing listings and message threads silently orphan: buyers
        # keep messaging the old name, which no longer matches anyone,
        # so the messages just vanish for the (now renamed) seller.
        instance = self.get_object()
        if not _is_admin(request):
            me, error = _require_profile(request)
            if error:
                return error
            if me.pk != instance.pk:
                return Response({'ok': False, 'detail': "Faqat o'z profilingizni o'zgartira olasiz."}, status=403)
        old_username = instance.username
        response = super().update(request, *args, **kwargs)
        if response.status_code == 200:
            new_username = response.data.get('username')
            if new_username and old_username and new_username != old_username:
                Listing.objects.filter(seller=old_username).update(seller=new_username)
                Message.objects.filter(sender=old_username).update(sender=new_username)
                Message.objects.filter(receiver=old_username).update(receiver=new_username)
                Like.objects.filter(username=old_username).update(username=new_username)
        return response

    def get_permissions(self):
        # Listing every profile (phones, emails, balances), creating one
        # directly and deleting are admin-only - users sign up through
        # /api/auth/simple-register/ or Google. update() checks ownership
        # itself.
        if self.action in ('list', 'create', 'destroy'):
            return [IsAdminUser()]
        return [AllowAny()]

    def get_queryset(self):
        qs = Profile.objects.all().order_by('-created_at')
        if _is_admin(self.request):
            return qs
        # A normal user can only ever see their own profile - fetching
        # /api/profiles/<id>/ for any other id used to hand out that
        # person's phone number, email and balance. Public info about other
        # users comes from /api/profiles/directory/.
        me = _session_profile(self.request)
        return qs.filter(pk=me.pk) if me else qs.none()


class AdminLoginThrottle(AnonRateThrottle):
    scope = 'admin_login'


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([AdminLoginThrottle])
def admin_login(request):
    username = str(request.data.get('username', '')).strip()
    password = str(request.data.get('password', ''))
    user = authenticate(request, username=username, password=password)
    if user is not None and user.is_active and user.is_staff:
        login(request, user)
        return Response({'ok': True, 'isSuperAdmin': user.is_superuser})
    return Response({'ok': False, 'error': "Login yoki parol noto'g'ri."}, status=401)


@api_view(['POST'])
@permission_classes([AllowAny])
def admin_logout(request):
    # logout() wipes the whole session - keep the site user (if the same
    # browser is also logged in as one) logged in.
    profile_id = request.session.get(SESSION_PROFILE_KEY)
    logout(request)
    if profile_id:
        request.session[SESSION_PROFILE_KEY] = profile_id
    return Response({'ok': True})


@api_view(['GET'])
@permission_classes([AllowAny])
def admin_status(request):
    u = request.user
    is_admin = bool(u and u.is_authenticated and u.is_staff)
    return Response({
        'isAdmin': is_admin,
        # The full admin (988912) manages listings/profiles; the stats
        # account (admin/statistika123) is staff but not superuser, so it
        # only ever sees the read-only statistics dashboard.
        'isSuperAdmin': bool(is_admin and u.is_superuser),
    })


@api_view(['GET'])
@permission_classes([AllowAny])
def my_sold_count(request):
    # Sold listings are deleted the instant they're marked sold, so a
    # seller's own "nechta uyim sotilgan" count can't come from the
    # listings list anymore - it comes from the sold-snapshot history.
    seller = str(request.GET.get('seller', '')).strip()
    if not seller:
        return Response({'soldCount': 0})
    return Response({'soldCount': SoldListingRecord.objects.filter(seller=seller).count()})


@api_view(['GET'])
@permission_classes([IsAdminUser])
def admin_stats(request):
    from django.utils import timezone
    import datetime

    now = timezone.now()
    day_ago = now - datetime.timedelta(days=1)
    week_ago = now - datetime.timedelta(days=7)
    month_ago = now - datetime.timedelta(days=30)

    def revenue_since(since):
        # TOP/VIP portion mirrors tier_breakdown below - value of
        # listings currently at that tier, created in this window -
        # rather than raw Stripe payment history, so it's never out of
        # step with the "N ta TOP/VIP e'lon" counters shown elsewhere on
        # this dashboard (a listing can be at a tier without ever having
        # gone through a real payment, e.g. admin-seeded demo listings).
        total = 0
        for tier_key in ('top', 'vip'):
            count = Listing.objects.filter(**{tier_key: True}, created_at__gte=since).count()
            total += count * settings.LISTING_PRICE_CENTS.get(tier_key, 0)
        total += PendingBalanceTopup.objects.filter(paid=True, created_at__gte=since).aggregate(s=Sum('amount_cents'))['s'] or 0
        return total

    # Every registered profile, not just the ones who've posted a
    # listing - a seller-only list used to silently drop anyone who
    # signed up but never posted. Listing stats are 0 for those.
    listing_stats_by_username = {
        row['seller']: row
        for row in Listing.objects.values('seller').annotate(
            listing_count=Count('id'),
            total_views=Sum('views_count'),
            total_likes=Sum('likes_count'),
            top_count=Count('id', filter=Q(top=True)),
            vip_count=Count('id', filter=Q(vip=True)),
        )
    }
    # Real, audited money actually collected (see PaymentEvent) - accurate
    # going forward, but 0 for any listing that reached TOP/VIP some
    # other way (seeded/demo data, or anything predating this tracking).
    paid_by_username = {
        row['username']: row['s']
        for row in PaymentEvent.objects.values('username').annotate(s=Sum('amount_cents'))
    }
    top_price = settings.LISTING_PRICE_CENTS.get('top', 0)
    vip_price = settings.LISTING_PRICE_CENTS.get('vip', 0)
    by_seller = []
    for username in Profile.objects.order_by('username').values_list('username', flat=True):
        stats = listing_stats_by_username.get(username)
        top_count = stats['top_count'] if stats else 0
        vip_count = stats['vip_count'] if stats else 0
        by_seller.append({
            'seller': username,
            'listing_count': stats['listing_count'] if stats else 0,
            'total_views': stats['total_views'] if stats else 0,
            'total_likes': stats['total_likes'] if stats else 0,
            'total_paid_cents': paid_by_username.get(username, 0),
            # Notional value of their CURRENTLY-active TOP/VIP listings
            # (count * that tier's price) - matches how tier_breakdown
            # below values the site-wide totals, so it's never 0 just
            # because a listing reached TOP/VIP without an audited
            # PaymentEvent (e.g. it predates this tracking).
            'top_count': top_count,
            'vip_count': vip_count,
            'top_value_cents': top_count * top_price,
            'vip_value_cents': vip_count * vip_price,
        })
    by_seller.sort(key=lambda r: r['listing_count'], reverse=True)

    # Site-wide totals (not per-seller) - for the top stat-box row.
    site_totals = Listing.objects.aggregate(views=Sum('views_count'), likes=Sum('likes_count'))

    # Sold listings are deleted from Listing the instant they're marked
    # sold (see mark_sold), so history comes from the snapshot taken
    # right before deletion instead.
    sold_qs = SoldListingRecord.objects.all().order_by('-created_at')
    sold_detail = [
        {
            'id': r.original_listing_id, 'title': r.title, 'price': r.price,
            'seller': r.seller, 'district': r.district, 'createdAt': r.created_at.isoformat(),
        }
        for r in sold_qs
    ]
    # "Uylar statistikasi" admin bo'limi uchun - bugun/shu hafta/shu oy
    # sotilgan uylar soni, xuddi revenue_since bilan bir xil (oxirgi
    # 24soat/7kun/30kun) oynalardan foydalanib.
    sold_today = [d for d in sold_detail if d['createdAt'] >= day_ago.isoformat()]
    sold_week = [d for d in sold_detail if d['createdAt'] >= week_ago.isoformat()]
    sold_month = [d for d in sold_detail if d['createdAt'] >= month_ago.isoformat()]
    # price is a free-text field (mixes '$', so'm, spaces) - best-effort
    # numeric total by stripping everything but digits, same approach the
    # frontend's own priceNum() helper uses for filtering.
    sold_total_number = sum(int(re.sub(r'\D', '', r.price) or 0) for r in sold_qs)

    # Broken down by tier (top/vip) - count of listings CURRENTLY at that
    # tier (matches the "VIP e'lonlar"/"TOP e'lonlar" counters above),
    # with the tier's price as its notional value. Not the same as actual
    # Stripe revenue (a listing can be at a tier without ever having gone
    # through a real payment, e.g. admin-seeded demo listings) - real
    # money collected is what revenueCents* below tracks separately.
    tier_breakdown = {}
    for tier_key in ('top', 'vip'):
        count = Listing.objects.filter(**{tier_key: True}).count()
        tier_breakdown[tier_key] = {
            'count': count,
            'revenueCents': count * settings.LISTING_PRICE_CENTS.get(tier_key, 0),
        }

    return Response({
        'sellers': list(by_seller),
        'totalListings': Listing.objects.count(),
        'totalViews': site_totals['views'] or 0,
        'totalLikes': site_totals['likes'] or 0,
        'soldListings': sold_qs.count(),
        'soldListingsDetail': sold_detail,
        'soldListingsTotalPriceNumber': sold_total_number,
        # "Uylar statistikasi" bo'limi uchun - bugun/hafta/oy kesimida
        # sotilgan uylar soni va ro'yxati.
        'soldTodayCount': len(sold_today),
        'soldWeekCount': len(sold_week),
        'soldMonthCount': len(sold_month),
        'soldTodayDetail': sold_today,
        'soldWeekDetail': sold_week,
        'soldMonthDetail': sold_month,
        # Matches tierBreakdown below (current TOP+VIP listing counts),
        # not raw Stripe payment history - see the comment above
        # tier_breakdown for why those two can differ.
        'paidListingsBought': tier_breakdown['top']['count'] + tier_breakdown['vip']['count'],
        'tierBreakdown': tier_breakdown,
        'revenueCentsToday': revenue_since(day_ago),
        'revenueCentsWeek': revenue_since(week_ago),
        'revenueCentsMonth': revenue_since(month_ago),
        'revenueCentsAllTime': revenue_since(datetime.datetime(2000, 1, 1, tzinfo=datetime.timezone.utc)),
    })


class VisitThrottle(AnonRateThrottle):
    scope = 'visit'


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([VisitThrottle])
def record_visit(request):
    """A page load (or a 2-minute "still here" ping) from one browser."""
    from django.utils import timezone
    vid = str(request.data.get('visitor_id') or '').strip()
    if not re.fullmatch(r'[A-Za-z0-9-]{8,40}', vid):
        return Response({'ok': False}, status=400)
    now = timezone.now()
    ua = request.META.get('HTTP_USER_AGENT', '')
    device = 'Telefon' if re.search(r'Mobi|Android|iPhone|iPad', ua) else 'Kompyuter'
    visitor, created = Visitor.objects.get_or_create(visitor_id=vid, defaults={
        'device': device,
        'referrer': str(request.data.get('referrer') or '')[:200],
    })
    updates = {'last_seen': now, 'device': device}
    if not request.data.get('ping'):
        updates['page_views'] = F('page_views') + 1
    me = _session_profile(request)
    if me and me.username:
        updates['username'] = me.username
    Visitor.objects.filter(pk=visitor.pk).update(**updates)
    VisitDay.objects.get_or_create(visitor=visitor, date=timezone.localdate())
    return Response({'ok': True})


@api_view(['GET'])
@permission_classes([IsAdminUser])
def admin_visitors(request):
    """Visitors who never signed up ("mehmon"): how many, and when each came."""
    guests = Visitor.objects.filter(username='')
    return Response({
        'guests': guests.count(),
        'recent': [{
            'guestId': v.visitor_id[:6].upper(),
            'device': v.device,
            'firstSeen': v.first_seen.isoformat(),
            'lastSeen': v.last_seen.isoformat(),
        } for v in guests.order_by('-last_seen')[:200]],
    })


def _is_support(name):
    return str(name).strip().lower() == settings.SUPPORT_USERNAME.lower()


def _message_identity(request, requested_name):
    """(username, None) to read/send messages as, or (None, error Response).

    A logged-in admin may act as the support account (the admin panel
    answers users' messages as it); everyone else is always the user of
    their own login session, whatever name the request claims."""
    if _is_support(requested_name):
        if not _is_admin(request):
            return None, Response({'ok': False, 'error': "Bu amal faqat admin uchun."}, status=403)
        return settings.SUPPORT_USERNAME, None
    profile, error = _require_profile(request)
    if error:
        return None, error
    return profile.username, None


@api_view(['POST'])
@permission_classes([AllowAny])
def send_message(request):
    sender, error = _message_identity(request, request.data.get('sender', ''))
    if error:
        return error
    receiver = str(request.data.get('receiver', '')).strip()
    text = str(request.data.get('text', '')).strip()
    listing_id = request.data.get('listing') or None
    if not sender or not receiver or not text:
        return Response({'ok': False, 'error': "Xabar matni va foydalanuvchilar kerak."}, status=400)
    if sender == receiver:
        return Response({'ok': False, 'error': "O'zingizga xabar yubora olmaysiz."}, status=400)
    msg = Message.objects.create(sender=sender, receiver=receiver, text=text, listing_id=listing_id)
    return Response(MessageSerializer(msg).data, status=201)


@api_view(['GET'])
@permission_classes([AllowAny])
def message_thread(request):
    me, error = _message_identity(request, request.query_params.get('me', ''))
    if error:
        return error
    other = str(request.query_params.get('with', '')).strip()
    if not other:
        return Response({'ok': False, 'error': "'with' parametri kerak."}, status=400)
    qs = Message.objects.filter(Q(sender=me, receiver=other) | Q(sender=other, receiver=me)).order_by('created_at')
    # Opening the thread marks what they sent me as read.
    Message.objects.filter(sender=other, receiver=me, read=False).update(read=True)
    return Response(MessageSerializer(qs, many=True).data)


@api_view(['GET'])
@permission_classes([AllowAny])
def message_conversations(request):
    me, error = _message_identity(request, request.query_params.get('me', ''))
    if error:
        return error
    mine = Message.objects.filter(Q(sender=me) | Q(receiver=me))
    partners = set()
    for m in mine.only('sender', 'receiver'):
        partners.add(m.receiver if m.sender == me else m.sender)

    result = []
    for partner in partners:
        thread = mine.filter(Q(sender=partner) | Q(receiver=partner))
        last = thread.order_by('-created_at').first()
        unread = thread.filter(sender=partner, receiver=me, read=False).count()
        result.append({
            'username': partner,
            'lastText': last.text if last else '',
            'lastAt': last.created_at.isoformat() if last else None,
            'unread': unread,
        })
    result.sort(key=lambda r: r['lastAt'] or '', reverse=True)
    return Response(result)


@api_view(['GET'])
@permission_classes([AllowAny])
def profiles_directory(request):
    # A public, privacy-safe listing of every registered user - just
    # enough (username/name/role) to power the "Profil qidirish" search,
    # without exposing phone numbers the way the full Profile list does.
    #
    # `verified` here is "any Profile row with this username is verified",
    # not the raw per-row column - username isn't unique (a leftover
    # phone-format bug once let one person end up with more than one
    # Profile row sharing a username), so without this, whichever
    # duplicate the frontend happens to look up first could wrongly show
    # as unverified even after a real approval.
    from django.db.models import Exists, OuterRef
    verified_elsewhere = Profile.objects.filter(username=OuterRef('username'), verified=True)
    rows = Profile.objects.order_by('username').annotate(
        any_verified=Exists(verified_elsewhere)
    ).values('username', 'full_name', 'role', 'any_verified')
    data = [
        {'username': r['username'], 'full_name': r['full_name'], 'role': r['role'], 'verified': r['any_verified']}
        for r in rows
    ]
    return Response(data)


@api_view(['GET'])
@permission_classes([AllowAny])
def my_likes(request):
    """Which listing ids this username has liked - drives both the
    detail page's already-liked state and the 'liked listings' view,
    and (being server-tracked, not local storage) survives a reload or
    logging back in on another device."""
    profile, error = _require_profile(request)
    if error:
        return error
    username = profile.username
    listing_ids = list(Like.objects.filter(username=username).values_list('listing_id', flat=True))
    return Response({'ok': True, 'listingIds': listing_ids})


# =========================================================
# PAYMENTS (Stripe) - posting a listing costs money per tier
# =========================================================

TIER_LABELS = {'regular': "Oddiy e'lon", 'top': "TOP e'lon", 'vip': "VIP e'lon"}


def _discounted_price_cents(base_cents, username, tier):
    """An admin-granted TierDiscount (see TierDiscount model + the
    admin_create_discount view) knocks a percentage off the NEXT TOP/VIP
    purchase for that profile+tier. Returns (final_cents, discount_or_None)
    - the discount is NOT marked used here, only found; the caller marks
    it used once the purchase actually completes (see
    _finalize_pending_payment / create_listing_from_balance)."""
    if not username:
        return base_cents, None
    discount = TierDiscount.objects.filter(
        profile__username=username, tier=tier, used=False
    ).order_by('-created_at').first()
    if not discount:
        return base_cents, None
    final = max(round(base_cents * (100 - discount.percent) / 100), 0)
    return final, discount


def tiers_free():
    """Temporary promo switch: while SiteSetting tiers_free = '1', TOP and
    VIP cost nothing - posting at either tier (or upgrading to one) needs no
    payment. Turned on/off by the site owner (see `manage.py tiers_free`)."""
    return SiteSetting.get('tiers_free', '0') == '1'


# One paid plan is a pack of placements, not a single listing: buying TOP
# gives 3 TOP + 2 VIP placements, buying VIP gives 5 TOP + 3 VIP. The listing
# being paid for uses one of them; the rest are kept on the profile
# (top_credits / vip_credits) and spent later without another payment.
TIER_PACKS = {'top': {'top': 3, 'vip': 2}, 'vip': {'top': 5, 'vip': 3}}
CREDIT_FIELD = {'top': 'top_credits', 'vip': 'vip_credits'}


def _grant_pack(username, tier):
    """Called once a TOP/VIP payment has gone through: adds the plan's pack
    to the buyer, less the one placement the paid listing itself took."""
    pack = TIER_PACKS.get(tier)
    if not pack or not username:
        return
    add = dict(pack)
    add[tier] = max(add[tier] - 1, 0)
    Profile.objects.filter(username=username).update(
        top_credits=F('top_credits') + add['top'], vip_credits=F('vip_credits') + add['vip'])


def _take_credit(profile, tier):
    """Spend one stored placement. True if there was one (atomic, so two
    requests at once can't both spend the last one)."""
    field = CREDIT_FIELD.get(tier)
    if not field or not profile:
        return False
    return Profile.objects.filter(pk=profile.pk, **{field + '__gt': 0}).update(**{field: F(field) - 1}) == 1


def _return_credit(profile, tier):
    field = CREDIT_FIELD.get(tier)
    if field and profile:
        Profile.objects.filter(pk=profile.pk).update(**{field: F(field) + 1})


def _tier_price_uzs(tier, discount):
    base = settings.LISTING_PRICE_UZS[tier]
    if not discount:
        return base
    return max(int(round(base * (100 - discount.percent) / 100)), 0)


def _uz_not_configured(provider):
    if provider and not uzpay.configured(provider):
        return Response({'ok': False, 'error': "Bu to'lov usuli hali ulanmagan."}, status=503)
    return None


def _record_payment_event(username, kind, tier, amount_cents):
    if username:
        PaymentEvent.objects.create(username=username, kind=kind, tier=tier or '', amount_cents=amount_cents)


@api_view(['GET'])
@permission_classes([AllowAny])
def currency_rate(request):
    """USD/UZS so'm rate, for converting between listing prices entered
    in 'у.е' (locally always treated as 1:1 with USD) and so'm. Sourced
    from the Central Bank of Uzbekistan's own public rate API - the
    number everyone here actually prices real estate against - and
    cached for an hour so every page load/currency toggle doesn't hit
    cbu.uz directly."""
    from django.core.cache import cache

    cached = cache.get('usd_uzs_rate')
    rate = _usd_uzs_rate()
    return Response({'ok': True, 'rate': rate, 'cached': bool(cached)})


def _usd_uzs_rate():
    from django.core.cache import cache

    rate = cache.get('usd_uzs_rate')
    if rate:
        return rate

    try:
        url = 'https://cbu.uz/en/arkhiv-kursov-valyut/json/USD/'
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        rate = float(data[0]['Rate'])
    except Exception as exc:
        print(f'[currency_rate] cbu.uz fetch failed: {exc}')
        # A stale cached value beats none - fall back to a fixed estimate
        # only if we've genuinely never fetched one successfully yet.
        rate = cache.get('usd_uzs_rate_stale') or 12700.0

    cache.set('usd_uzs_rate', rate, 3600)  # 1 hour
    cache.set('usd_uzs_rate_stale', rate, None)  # never expires - last-known-good fallback
    return rate


@api_view(['GET'])
@permission_classes([AllowAny])
def payment_config(request):
    # Lets the frontend show real prices/currency and know whether Stripe
    # keys have even been set yet, without ever seeing the secret key.
    me = _session_profile(request)
    username = me.username if me else ''
    discounts = {}
    if username:
        for d in TierDiscount.objects.filter(profile__username=username, used=False):
            # Only the newest active discount per tier matters for display.
            if d.tier not in discounts or d.created_at > discounts[d.tier]['created_at']:
                discounts[d.tier] = {'percent': d.percent, 'created_at': d.created_at}
        discounts = {tier: v['percent'] for tier, v in discounts.items()}
    return Response({
        'configured': bool(settings.STRIPE_SECRET_KEY and settings.STRIPE_PUBLISHABLE_KEY),
        'publishableKey': settings.STRIPE_PUBLISHABLE_KEY,
        'currency': 'usd',
        'prices': settings.LISTING_PRICE_CENTS,
        # Payme/Click (real so'm payments) - each shows up on the site
        # only once its keys are set on the server.
        'uzProviders': {p: uzpay.configured(p) for p in uzpay.PROVIDERS},
        # TOP/VIP are temporarily free - the posting page skips payment
        'tiersFree': tiers_free(),
        # What one paid plan holds, and what this visitor still has left
        'packs': TIER_PACKS,
        'credits': {'top': me.top_credits, 'vip': me.vip_credits} if me else {'top': 0, 'vip': 0},
        'pricesUzs': settings.LISTING_PRICE_UZS,
        # How many listings are CURRENTLY sitting in each tier right now
        # (not lifetime totals) - shown on the tier-picker so a poster can
        # see "N ta uy hozir TOP'da" the way the reference pricing page does.
        'activeCounts': {
            'regular': Listing.objects.filter(vip=False, top=False).count(),
            'top': Listing.objects.filter(top=True).count(),
            'vip': Listing.objects.filter(vip=True).count(),
        },
        # Day-by-day lifecycle each tier steps through before expiring,
        # for the "necha kun turadi" text under each price.
        'lifecycle': TIER_LIFECYCLE,
        # Admin-granted % off this profile's NEXT top/vip purchase, e.g.
        # {'top': 30} - empty if none or no username given.
        'discounts': discounts,
    })


@api_view(['POST'])
@permission_classes([AllowAny])
def create_checkout_session(request):
    provider = uzpay.requested_provider(request)
    bad = _uz_not_configured(provider)
    if bad:
        return bad
    if not provider and not settings.STRIPE_SECRET_KEY:
        return Response({'ok': False, 'error': "To'lov tizimi hali sozlanmagan. Administrator bilan bog'laning."}, status=503)

    me, error = _require_profile(request)
    if error:
        return error
    tier = str(request.data.get('tier', '')).strip()
    amount = settings.LISTING_PRICE_CENTS.get(tier)
    if amount is None:
        return Response({'ok': False, 'error': "Noto'g'ri e'lon turi."}, status=400)

    listing_payload = request.data.get('listing')
    if not isinstance(listing_payload, dict):
        return Response({'ok': False, 'error': "E'lon ma'lumotlari yo'q."}, status=400)

    # The tier the client picked decides vip/top, not whatever flags it
    # sent - so nobody can post a VIP listing at the regular price.
    listing_payload = dict(listing_payload)
    listing_payload['vip'] = (tier == 'vip')
    listing_payload['top'] = (tier == 'top')
    # The seller is whoever is logged in - kept in the pending row, since
    # the listing itself is only created after the payment is confirmed.
    listing_payload['seller'] = me.username

    # Validate the listing data up front so we don't charge someone for a
    # payload that will fail to save once payment succeeds.
    serializer = ListingSerializer(data=listing_payload)
    if not serializer.is_valid():
        return Response({'ok': False, 'error': "E'lon ma'lumotlari noto'g'ri.", 'details': serializer.errors}, status=400)

    # An admin-granted discount (see TierDiscount) is only found here, not
    # spent yet - _finalize_pending_payment marks it used once this
    # checkout actually completes, via the _discount_id it's stashed in below.
    amount, discount = _discounted_price_cents(amount, me.username, tier)
    if discount:
        listing_payload['_discount_id'] = discount.id

    if provider:
        url = uzpay.start(request, provider, 'listing', _tier_price_uzs(tier, discount), 'post_payment',
                          lambda sid: PendingListingPayment.objects.create(
                              stripe_session_id=sid, tier=tier, amount_cents=amount, currency='usd',
                              payload=listing_payload))
        return Response({'ok': True, 'url': url})

    stripe.api_key = settings.STRIPE_SECRET_KEY
    origin = request.build_absolute_uri('/').rstrip('/')
    tier_label = TIER_LABELS.get(tier, "E'lon")

    try:
        session = stripe.checkout.Session.create(
            mode='payment',
            payment_method_types=['card'],
            line_items=[{
                'price_data': {
                    'currency': 'usd',
                    'unit_amount': amount,
                    'product_data': {'name': 'Xonadon - ' + tier_label + ' joylash'},
                },
                'quantity': 1,
            }],
            success_url=f'{origin}/?post_payment=success&session_id={{CHECKOUT_SESSION_ID}}',
            cancel_url=f'{origin}/?post_payment=cancelled',
        )
    except Exception as exc:
        return Response({'ok': False, 'error': str(exc)}, status=502)

    PendingListingPayment.objects.create(
        stripe_session_id=session.id,
        tier=tier,
        amount_cents=amount,
        currency='usd',
        payload=listing_payload,
    )
    return Response({'ok': True, 'url': session.url})


def _apply_tier_upgrade(listing, tier):
    """Bump an already-live listing to a higher paid tier (regular->top/
    vip, top->vip - never a downgrade, callers only ever offer strictly
    better tiers). Restarts its lifecycle clock at the new tier's stage,
    exactly like a fresh post at that tier would (see TIER_LIFECYCLE)."""
    from django.utils import timezone
    listing.vip = (tier == 'vip')
    listing.top = (tier == 'top')
    listing.posted_tier = tier
    listing.stage_started_at = timezone.now()
    listing.save(update_fields=['vip', 'top', 'posted_tier', 'stage_started_at'])
    return listing


def _finalize_pending_payment(pending, request=None):
    """Idempotent: create the Listing for a paid pending row exactly once
    (or, for a tier-upgrade pending row, apply the upgrade exactly once).

    Called from both the success-redirect confirm endpoint and the
    webhook - whichever gets there first wins, the other is a no-op.
    """
    from django.utils import timezone
    if pending.created_listing_id:
        return pending.created_listing
    # Tier-upgrade payments (see ListingViewSet.upgrade_tier_checkout)
    # smuggle the target listing's id in here instead of a full listing
    # payload - there's no new Listing to create, just flags to flip on
    # the existing one.
    upgrade_listing_id = pending.payload.get('_upgrade_listing_id')
    if upgrade_listing_id:
        listing = Listing.objects.get(pk=upgrade_listing_id)
        listing = _apply_tier_upgrade(listing, pending.tier)
        pending.paid = True
        pending.created_listing = listing
        pending.save(update_fields=['paid', 'created_listing'])
        _record_payment_event(listing.seller, 'tier_upgrade', pending.tier, pending.amount_cents)
        _grant_pack(listing.seller, pending.tier)
        return listing
    serializer = ListingSerializer(data=pending.payload)
    serializer.is_valid(raise_exception=True)
    # seller was set from the logged-in session when the checkout was
    # created (seller is read-only in the serializer, so pass it here).
    listing = serializer.save(seller=pending.payload.get('seller', ''))
    _link_images_to_listing(pending.payload.get('image_ids'), listing)
    _link_voice_note_to_listing(pending.payload.get('voice_note_id'), listing)
    _attach_cadastre(listing, pending.payload.get('cadastre_number'))
    _post_listing_to_channel(listing)
    social.publish_new_listing(listing, request)
    pending.paid = True
    pending.created_listing = listing
    pending.save(update_fields=['paid', 'created_listing'])
    discount_id = pending.payload.get('_discount_id')
    if discount_id:
        TierDiscount.objects.filter(id=discount_id, used=False).update(used=True, used_at=timezone.now())
    _record_payment_event(listing.seller, 'tier_purchase', pending.tier, pending.amount_cents)
    _grant_pack(listing.seller, pending.tier)
    return listing


@api_view(['GET'])
@permission_classes([AllowAny])
def confirm_payment(request):
    session_id = request.query_params.get('session_id', '')
    if not session_id:
        return Response({'ok': False, 'error': 'session_id kerak.'}, status=400)

    try:
        pending = PendingListingPayment.objects.get(stripe_session_id=session_id)
    except PendingListingPayment.DoesNotExist:
        return Response({'ok': False, 'error': "To'lov topilmadi."}, status=404)

    if pending.created_listing_id:
        return Response({'ok': True, 'listing': ListingSerializer(pending.created_listing).data})
    if session_id.startswith(tuple(p + '-' for p in uzpay.PROVIDERS)):
        # Payme/Click finish it from their own server callback - not yet.
        return Response({'ok': False, 'status': 'pending'})

    if not settings.STRIPE_SECRET_KEY:
        return Response({'ok': False, 'error': "To'lov tizimi sozlanmagan."}, status=503)

    stripe.api_key = settings.STRIPE_SECRET_KEY
    try:
        session = stripe.checkout.Session.retrieve(session_id)
    except Exception as exc:
        return Response({'ok': False, 'error': str(exc)}, status=502)

    if session.payment_status != 'paid':
        return Response({'ok': False, 'status': session.payment_status})

    listing = _finalize_pending_payment(pending, request)
    return Response({'ok': True, 'listing': ListingSerializer(listing).data})


# =========================================================
# BALANCE (top up via Stripe, spend on posting a listing)
# =========================================================

MIN_TOPUP_CENTS = 100  # $1.00


@api_view(['POST'])
@permission_classes([AllowAny])
def create_balance_topup_session(request):
    provider = uzpay.requested_provider(request)
    bad = _uz_not_configured(provider)
    if bad:
        return bad
    if not provider and not settings.STRIPE_SECRET_KEY:
        return Response({'ok': False, 'error': "To'lov tizimi hali sozlanmagan."}, status=503)

    profile, error = _require_profile(request)
    if error:
        return error
    try:
        amount = int(request.data.get('amount_cents'))
    except (TypeError, ValueError):
        amount = None
    if not amount or amount < MIN_TOPUP_CENTS:
        return Response({'ok': False, 'error': "Noto'g'ri summa (kamida $1.00)."}, status=400)

    if provider:
        url = uzpay.start(request, provider, 'topup', uzpay.usd_cents_to_uzs(amount, _usd_uzs_rate()),
                          'balance_payment',
                          lambda sid: PendingBalanceTopup.objects.create(
                              stripe_session_id=sid, profile=profile, amount_cents=amount, currency='usd'))
        return Response({'ok': True, 'url': url})

    stripe.api_key = settings.STRIPE_SECRET_KEY
    origin = request.build_absolute_uri('/').rstrip('/')

    try:
        session = stripe.checkout.Session.create(
            mode='payment',
            payment_method_types=['card'],
            line_items=[{
                'price_data': {
                    'currency': 'usd',
                    'unit_amount': amount,
                    'product_data': {'name': "Jizzax-Joy - balansni to'ldirish"},
                },
                'quantity': 1,
            }],
            success_url=f'{origin}/?balance_payment=success&session_id={{CHECKOUT_SESSION_ID}}',
            cancel_url=f'{origin}/?balance_payment=cancelled',
        )
    except Exception as exc:
        return Response({'ok': False, 'error': str(exc)}, status=502)

    PendingBalanceTopup.objects.create(
        stripe_session_id=session.id, profile=profile, amount_cents=amount, currency='usd',
    )
    return Response({'ok': True, 'url': session.url})


def _finalize_balance_topup(pending):
    """Idempotent: credit the profile's balance for a paid pending row
    exactly once. Called from both the confirm endpoint and the webhook."""
    if pending.paid:
        return pending.profile
    pending.paid = True
    pending.save(update_fields=['paid'])
    profile = pending.profile
    profile.balance_cents = (profile.balance_cents or 0) + pending.amount_cents
    profile.save(update_fields=['balance_cents'])
    _record_payment_event(profile.username, 'balance_topup', '', pending.amount_cents)
    return profile


@api_view(['GET'])
@permission_classes([AllowAny])
def confirm_balance_topup(request):
    session_id = request.query_params.get('session_id', '')
    if not session_id:
        return Response({'ok': False, 'error': 'session_id kerak.'}, status=400)

    try:
        pending = PendingBalanceTopup.objects.get(stripe_session_id=session_id)
    except PendingBalanceTopup.DoesNotExist:
        return Response({'ok': False, 'error': "To'lov topilmadi."}, status=404)

    if pending.paid:
        return Response({'ok': True, 'profile': ProfileSerializer(pending.profile).data})
    if session_id.startswith(tuple(p + '-' for p in uzpay.PROVIDERS)):
        return Response({'ok': False, 'status': 'pending'})

    if not settings.STRIPE_SECRET_KEY:
        return Response({'ok': False, 'error': "To'lov tizimi sozlanmagan."}, status=503)

    stripe.api_key = settings.STRIPE_SECRET_KEY
    try:
        session = stripe.checkout.Session.retrieve(session_id)
    except Exception as exc:
        return Response({'ok': False, 'error': str(exc)}, status=502)

    if session.payment_status != 'paid':
        return Response({'ok': False, 'status': session.payment_status})

    profile = _finalize_balance_topup(pending)
    return Response({'ok': True, 'profile': ProfileSerializer(profile).data})


@api_view(['POST'])
@permission_classes([AllowAny])
def create_listing_from_balance(request):
    """Pay for a top/vip listing straight out of the profile's balance -
    no Stripe redirect, the listing is created immediately."""
    tier = str(request.data.get('tier', '')).strip()
    amount = settings.LISTING_PRICE_CENTS.get(tier)
    if amount is None:
        return Response({'ok': False, 'error': "Noto'g'ri e'lon turi."}, status=400)

    # Always the logged-in user's own balance - never a profile_id from
    # the request body.
    profile, error = _require_profile(request)
    if error:
        return error
    listing_payload = request.data.get('listing')
    if not isinstance(listing_payload, dict):
        return Response({'ok': False, 'error': "Ma'lumotlar yo'q."}, status=400)

    # An admin-granted discount (see TierDiscount) applies here too, same
    # as the card-checkout path - the balance check/deduction below uses
    # this (possibly lower) amount, not the sticker price.
    amount, discount = _discounted_price_cents(amount, profile.username, tier)

    if (profile.balance_cents or 0) < amount:
        return Response({'ok': False, 'error': "Balansingizda yetarli mablag' yo'q."}, status=402)

    listing_payload = dict(listing_payload)
    listing_payload['vip'] = (tier == 'vip')
    listing_payload['top'] = (tier == 'top')
    serializer = ListingSerializer(data=listing_payload)
    if not serializer.is_valid():
        return Response({'ok': False, 'error': "E'lon ma'lumotlari noto'g'ri.", 'details': serializer.errors}, status=400)

    # Deduct first, then create - the serializer.is_valid() check above
    # already caught bad data, so the save below is not expected to fail.
    if not _spend_balance(profile, amount):
        return Response({'ok': False, 'error': "Balansingizda yetarli mablag' yo'q."}, status=402)
    profile.refresh_from_db(fields=['balance_cents'])
    listing = serializer.save(seller=profile.username)
    _link_images_to_listing(listing_payload.get('image_ids'), listing)
    _link_voice_note_to_listing(listing_payload.get('voice_note_id'), listing)
    _attach_cadastre(listing, listing_payload.get('cadastre_number'))
    _post_listing_to_channel(listing)
    social.publish_new_listing(listing, request)
    if discount:
        from django.utils import timezone
        TierDiscount.objects.filter(id=discount.id, used=False).update(used=True, used_at=timezone.now())
    _record_payment_event(listing.seller, 'tier_purchase', tier, amount)
    _grant_pack(listing.seller, tier)
    profile.refresh_from_db()
    return Response({'ok': True, 'listing': ListingSerializer(listing).data, 'profile': ProfileSerializer(profile).data})


@csrf_exempt
def stripe_webhook(request):
    # Plain Django view (not DRF) so we get the raw request body untouched
    # for Stripe's signature check - it's the authoritative confirmation
    # path in case the user closes the tab before the success redirect.
    if request.method != 'POST':
        return JsonResponse({'error': 'method not allowed'}, status=405)
    if not settings.STRIPE_WEBHOOK_SECRET:
        return JsonResponse({'ok': True})  # not configured yet - accept quietly

    try:
        event = stripe.Webhook.construct_event(
            request.body, request.META.get('HTTP_STRIPE_SIGNATURE', ''), settings.STRIPE_WEBHOOK_SECRET
        )
    except (ValueError, stripe.error.SignatureVerificationError):
        return JsonResponse({'error': 'invalid signature'}, status=400)

    if event['type'] == 'checkout.session.completed':
        session_obj = event['data']['object']
        sid = session_obj['id']
        try:
            pending = PendingListingPayment.objects.get(stripe_session_id=sid)
            _finalize_pending_payment(pending, request)
        except PendingListingPayment.DoesNotExist:
            try:
                topup = PendingBalanceTopup.objects.get(stripe_session_id=sid)
                _finalize_balance_topup(topup)
            except PendingBalanceTopup.DoesNotExist:
                pass

    return JsonResponse({'ok': True})


# =========================================================
# TELEGRAM (replaces SMS for the signup verification code)
# =========================================================

def _telegram_api(method, **params):
    """Best-effort call to the Telegram Bot API. Returns the parsed JSON
    response, or None if the bot isn't configured or the call failed -
    callers should treat None as 'could not send, try again later' and
    never let it raise into the request/response cycle."""
    if not settings.TELEGRAM_BOT_TOKEN:
        return None
    url = f'https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/{method}'
    data = json.dumps(params).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except Exception as exc:
        print(f"[_telegram_api] {method} failed: {exc}")
        return None


def _telegram_gateway_api(method, **params):
    """Calls Telegram's official Gateway API (gatewayapi.telegram.org) -
    a separate, paid product from the free Bot API above. Given just a
    phone number it delivers a verification code straight to that
    number's Telegram account - Telegram does the phone-to-account
    lookup on their end, so there's no bot to start and no contact to
    share. Returns the parsed JSON body (even on a 4xx - Telegram's
    error responses are still useful JSON), or None on a real network
    failure or if no token is configured."""
    if not settings.TELEGRAM_GATEWAY_TOKEN:
        return None
    url = f'https://gatewayapi.telegram.org/{method}'
    data = json.dumps(params).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers={
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {settings.TELEGRAM_GATEWAY_TOKEN}',
    })
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode('utf-8'))
        except Exception:
            print(f'[_telegram_gateway_api] {method} HTTP {exc.code}')
            return None
    except Exception as exc:
        print(f"[_telegram_gateway_api] {method} failed: {exc}")
        return None


class TelegramStartThrottle(AnonRateThrottle):
    scope = 'telegram_start'


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([TelegramStartThrottle])
def telegram_start(request):
    if not settings.TELEGRAM_GATEWAY_TOKEN:
        return Response({'ok': False, 'error': "Tasdiqlash xizmati hali sozlanmagan."}, status=503)
    phone = normalize_phone(request.data.get('phone', ''))
    if not phone:
        return Response({'ok': False, 'error': "Telefon raqami kerak."}, status=400)

    e164 = phone if phone.startswith('+') else f'+998{phone}'
    result = _telegram_gateway_api(
        'sendVerificationMessage',
        phone_number=e164, code_length=6, ttl=300,
    )
    if not result or not result.get('ok'):
        error = (result or {}).get('error', "noma'lum xato")
        print(f'[telegram_start] sendVerificationMessage failed: {error}')
        return Response({'ok': False, 'error': "Kod yuborishda xato yuz berdi. Qaytadan urinib ko'ring."}, status=502)

    request_id = result['result']['request_id']
    verification = TelegramVerification.objects.create(phone=phone, gateway_request_id=request_id)
    return Response({'ok': True, 'token': verification.token})


@api_view(['GET'])
@permission_classes([AllowAny])
def telegram_status(request):
    # Kept for backward compatibility with the old polling-based frontend
    # flow - the Gateway API delivers the code synchronously (by the time
    # telegram_start returns, it's already sent), so codeSent is just
    # "did telegram_start succeed for this token".
    token = request.query_params.get('token', '')
    try:
        v = TelegramVerification.objects.get(token=token)
    except TelegramVerification.DoesNotExist:
        return Response({'ok': False, 'error': "Topilmadi."}, status=404)
    return Response({'ok': True, 'codeSent': bool(v.gateway_request_id), 'verified': v.verified})


@api_view(['POST'])
@permission_classes([AllowAny])
def telegram_verify(request):
    token = str(request.data.get('token', ''))
    code = str(request.data.get('code', '')).strip()
    try:
        v = TelegramVerification.objects.get(token=token)
    except TelegramVerification.DoesNotExist:
        return Response({'ok': False, 'error': "Topilmadi."}, status=404)
    if v.verified:
        return Response({'ok': True, 'phone': v.phone})
    if not v.gateway_request_id:
        return Response({'ok': False, 'error': "Kod hali yuborilmagan."}, status=400)

    result = _telegram_gateway_api('checkVerificationStatus', request_id=v.gateway_request_id, code=code)
    if not result or not result.get('ok'):
        return Response({'ok': False, 'error': "Tekshirishda xato yuz berdi. Qaytadan urinib ko'ring."}, status=502)

    status_val = (result['result'].get('verification_status') or {}).get('status')
    if status_val != 'code_valid':
        friendly = {
            'code_invalid': "Kod noto'g'ri.",
            'code_max_attempts_exceeded': "Urinishlar soni tugadi. Qaytadan so'rang.",
            'expired': "Kod muddati tugagan. Qaytadan so'rang.",
        }.get(status_val, "Kod noto'g'ri.")
        return Response({'ok': False, 'error': friendly}, status=400)

    v.verified = True
    v.save(update_fields=['verified'])
    return Response({'ok': True, 'phone': v.phone})


@api_view(['POST'])
@permission_classes([AllowAny])
def google_auth(request):
    """
    'Sign in with Google': the frontend never sees or handles the user's
    real Google password - Google's own Identity Services widget
    authenticates them and hands the frontend a signed ID token (JWT).
    This just verifies that token really came from Google, for THIS
    app, and wasn't expired/tampered with (via Google's own tokeninfo
    endpoint - simplest verification path, no crypto library needed),
    then finds or creates the matching Profile by email.
    """
    if not settings.GOOGLE_CLIENT_ID:
        return Response({'ok': False, 'error': "Google bilan kirish hali sozlanmagan."}, status=503)
    credential = str(request.data.get('credential', ''))
    if not credential:
        return Response({'ok': False, 'error': "Google ma'lumoti topilmadi."}, status=400)

    url = 'https://oauth2.googleapis.com/tokeninfo?id_token=' + urllib.parse.quote(credential)
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            payload = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError:
        return Response({'ok': False, 'error': "Google tokeni yaroqsiz yoki muddati o'tgan."}, status=400)
    except Exception as exc:
        print(f'[google_auth] tokeninfo failed: {exc}')
        return Response({'ok': False, 'error': "Google bilan bog'lanishda xato yuz berdi."}, status=502)

    # aud must be OUR client id (else this token was issued for some
    # other app and we shouldn't trust it as proof of identity here).
    if payload.get('aud') != settings.GOOGLE_CLIENT_ID:
        return Response({'ok': False, 'error': "Google tokeni yaroqsiz."}, status=400)
    if payload.get('iss') not in ('accounts.google.com', 'https://accounts.google.com'):
        return Response({'ok': False, 'error': "Google tokeni yaroqsiz."}, status=400)

    email = str(payload.get('email', '')).strip().lower()
    if not email:
        return Response({'ok': False, 'error': "Google hisobida email topilmadi."}, status=400)
    full_name = _clean_text(payload.get('name', '')).strip()

    profile = Profile.objects.filter(email__iexact=email).first()
    if profile:
        _login_profile(request, profile)
        return Response({'ok': True, 'profile': ProfileSerializer(profile).data})

    # New signup - derive a username from the email's local part, made
    # unique if it's already taken by someone else.
    base_username = re.sub(r'[^a-z0-9_]', '', email.split('@')[0].lower()) or 'foydalanuvchi'
    username = base_username
    suffix = 1
    while Profile.objects.filter(username=username).exists():
        suffix += 1
        username = f'{base_username}{suffix}'

    profile = Profile.objects.create(email=email, username=username, full_name=full_name, role='Uy egasi')
    _login_profile(request, profile)
    return Response({'ok': True, 'profile': ProfileSerializer(profile).data}, status=201)


def _normalize_login_code(value):
    return re.sub(r'[^A-Z0-9]', '', str(value).upper())


# Login codes were handed out at sign-up before users chose their own
# passwords; accounts made then still log in with them (login_with_password).
# The code is a random 40-bit secret (not a human-chosen password) and login
# attempts are rate-limited, so a lighter PBKDF2 than Django's default is
# plenty - the default takes seconds per hash on a small server.
_CODE_HASH_ITERATIONS = 100000


def _hash_login_code(code):
    import hashlib
    import secrets
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', code.encode(), salt.encode(), _CODE_HASH_ITERATIONS).hex()
    return f'pbkdf2_sha256${_CODE_HASH_ITERATIONS}${salt}${digest}'


def _check_login_code(code, stored):
    import hashlib
    import hmac
    try:
        _algo, iterations, salt, digest = stored.split('$')
        candidate = hashlib.pbkdf2_hmac('sha256', code.encode(), salt.encode(), int(iterations)).hex()
    except Exception:
        return False
    return hmac.compare_digest(candidate, digest)


MIN_PASSWORD_LENGTH = 6


def _password_hasher():
    """Django's PBKDF2 at 300k rounds instead of the default 1.5M: the
    default takes ~2s of the single server CPU per hash, which makes every
    sign-up/login slow and lets a few scripted requests tie the server up.
    Same algorithm name, so check_password() reads the rounds back from
    the stored hash and verifies it with no extra setup."""
    from django.contrib.auth.hashers import PBKDF2PasswordHasher

    class ProfilePasswordHasher(PBKDF2PasswordHasher):
        iterations = 300000
    return ProfilePasswordHasher()


class LoginThrottle(AnonRateThrottle):
    scope = 'login_code'


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([LoginThrottle])
def simple_register(request):
    """Sign-up with name + phone number + a password the user picks."""
    from django.contrib.auth.hashers import make_password

    full_name = ' '.join(_clean_text(request.data.get('full_name', '')).split())
    phone = normalize_phone(request.data.get('phone', ''))
    password = str(request.data.get('password', ''))
    if not full_name:
        return Response({'ok': False, 'error': "Ism familiyangizni kiriting."}, status=400)
    if len(phone) != 9:
        return Response({'ok': False, 'error': "To'g'ri telefon raqam kiriting."}, status=400)
    if len(password) < MIN_PASSWORD_LENGTH:
        return Response({'ok': False, 'error': f"Parol kamida {MIN_PASSWORD_LENGTH} ta belgidan iborat bo'lsin."}, status=400)

    profile = Profile.objects.filter(phone=phone).first()
    if profile and (profile.password_hash or profile.login_code_hash):
        return Response({'ok': False, 'error': "Bu raqam allaqachon ro'yxatdan o'tgan. «Kirish» bo'limidan telefon raqam va parol bilan kiring."}, status=409)
    if profile:
        # Profile from before passwords/login codes existed: its owner
        # claims it once by registering again with a password.
        profile.password_hash = make_password(password, hasher=_password_hasher())
        profile.full_name = full_name
        profile.save(update_fields=['password_hash', 'full_name'])
        _login_profile(request, profile)
        return Response({'ok': True, 'profile': ProfileSerializer(profile).data})

    base_username = re.sub(r'[^a-z0-9_]', '', full_name.lower().replace(' ', '_')) or 'foydalanuvchi'
    username = base_username
    suffix = 1
    while Profile.objects.filter(username=username).exists():
        suffix += 1
        username = f'{base_username}{suffix}'

    profile = Profile.objects.create(
        phone=phone, username=username, full_name=full_name, role='Uy egasi',
        password_hash=make_password(password, hasher=_password_hasher()))
    _login_profile(request, profile)
    return Response({'ok': True, 'profile': ProfileSerializer(profile).data}, status=201)


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([LoginThrottle])
def login_with_password(request):
    """Log in with phone number + password. Accounts created while sign-up
    still handed out a generated login code log in with that code."""
    from django.contrib.auth.hashers import check_password

    phone = normalize_phone(request.data.get('phone', ''))
    password = str(request.data.get('password', ''))
    if len(phone) != 9 or not password:
        return Response({'ok': False, 'error': "Telefon raqam va parolni kiriting."}, status=400)
    profile = Profile.objects.filter(phone=phone).first()
    if profile:
        if profile.password_hash:
            valid = check_password(password, profile.password_hash)
        else:
            valid = bool(profile.login_code_hash) and _check_login_code(
                _normalize_login_code(password), profile.login_code_hash)
        if valid:
            _login_profile(request, profile)
            return Response({'ok': True, 'profile': ProfileSerializer(profile).data})
    return Response({'ok': False, 'error': "Telefon raqam yoki parol noto'g'ri."}, status=400)


@api_view(['GET'])
@permission_classes([AllowAny])
def auth_me(request):
    """The logged-in user's own profile, or 401 when this browser has no
    login session (the page then shows the user as logged out)."""
    profile = _session_profile(request)
    if profile is None:
        return Response({'ok': False, 'error': "Tizimga kirilmagan."}, status=401)
    return Response({'ok': True, 'profile': ProfileSerializer(profile).data})


@api_view(['POST'])
@permission_classes([AllowAny])
def auth_logout(request):
    request.session.pop(SESSION_PROFILE_KEY, None)
    return Response({'ok': True})


@csrf_exempt
def telegram_webhook(request):
    # Plain Django view, not DRF - this is called by Telegram's servers
    # directly, no CSRF/session context applies.
    if request.method != 'POST':
        return JsonResponse({'error': 'method not allowed'}, status=405)
    try:
        update = json.loads(request.body.decode('utf-8'))
    except Exception:
        return JsonResponse({'ok': True})

    message = update.get('message') or {}
    text = str(message.get('text', ''))
    chat = message.get('chat') or {}
    chat_id = chat.get('id')
    contact = message.get('contact')
    from_user_id = (message.get('from') or {}).get('id')

    if chat_id and text.startswith('/start'):
        parts = text.split(maxsplit=1)
        token = parts[1].strip() if len(parts) == 2 else ''
        if token:
            try:
                v = TelegramVerification.objects.get(token=token)
            except TelegramVerification.DoesNotExist:
                v = None
            if v and not v.verified:
                if v.code:
                    # Phone was already confirmed for this token earlier -
                    # just resend the same code rather than making them
                    # share their contact again.
                    _telegram_api(
                        'sendMessage', chat_id=chat_id,
                        text=f"Jizzax-Joy tasdiqlash kodi: {v.code}\n\nBu kodni hech kimga bermang.",
                    )
                else:
                    # Don't trust "whoever clicked the link" - the code
                    # must only ever reach the Telegram account that
                    # actually owns the phone number typed on the site.
                    # request_contact makes Telegram itself hand us the
                    # account's real verified phone number (not a
                    # user-typable field) so it can be checked below.
                    v.chat_id = str(chat_id)
                    v.save(update_fields=['chat_id'])
                    _telegram_api(
                        'sendMessage', chat_id=chat_id,
                        text="Davom etish uchun telefon raqamingizni ulashing - kod faqat shu raqamga tegishli Telegram hisobiga yuboriladi.",
                        reply_markup={
                            'keyboard': [[{'text': '📱 Telefon raqamimni ulashish', 'request_contact': True}]],
                            'resize_keyboard': True, 'one_time_keyboard': True,
                        },
                    )
    elif chat_id and contact:
        v = TelegramVerification.objects.filter(chat_id=str(chat_id), verified=False, code='').order_by('-created_at').first()
        if v:
            shared_phone = normalize_phone(contact.get('phone_number', ''))
            shared_user_id = contact.get('user_id')
            # user_id check: must be THEIR OWN contact card, not one
            # forwarded/shared on behalf of someone else.
            if shared_user_id == from_user_id and shared_phone == v.phone:
                code = f"{random.randint(0, 999999):06d}"
                v.code = code
                v.save(update_fields=['code'])
                _telegram_api(
                    'sendMessage', chat_id=chat_id,
                    text=f"Jizzax-Joy tasdiqlash kodi: {code}\n\nBu kodni hech kimga bermang.",
                    reply_markup={'remove_keyboard': True},
                )
            else:
                _telegram_api(
                    'sendMessage', chat_id=chat_id,
                    text="Bu Telegram hisobining telefon raqami saytda kiritilgan raqam bilan mos kelmadi. Saytga to'g'ri raqamni kiriting yoki shu raqamga ro'yxatdan o'tgan Telegram hisobidan urining.",
                    reply_markup={'remove_keyboard': True},
                )

    return JsonResponse({'ok': True})


@api_view(['GET'])
@permission_classes([IsAdminUser])
def telegram_diagnostics(request):
    """Admin-only: ask Telegram directly what it thinks our webhook is,
    so we can tell 'never registered' apart from 'registered but not
    receiving updates' without ever exposing the bot token itself."""
    if not settings.TELEGRAM_BOT_TOKEN:
        return Response({'ok': False, 'error': 'TELEGRAM_BOT_TOKEN not set'}, status=503)
    info = _telegram_api('getWebhookInfo')
    raw_error = None
    if info is None:
        # _telegram_api swallows the exception - redo the call here just
        # to surface what actually went wrong (401 invalid token vs a
        # network failure look completely different).
        url = f'https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/getWebhookInfo'
        req = urllib.request.Request(url, data=b'{}', headers={'Content-Type': 'application/json'})
        try:
            urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as exc:
            raw_error = f'HTTP {exc.code}: {exc.read().decode("utf-8", "replace")}'
        except Exception as exc:
            raw_error = f'{type(exc).__name__}: {exc}'
    expected_url = settings.SITE_BASE_URL.rstrip('/') + '/api/telegram/webhook/'
    return Response({
        'ok': info is not None,
        'rawError': raw_error,
        'expectedWebhookUrl': expected_url,
        'siteBaseUrl': settings.SITE_BASE_URL,
        'telegramResponse': info,
    })
